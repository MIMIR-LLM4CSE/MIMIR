"""Proxy execution: ``run_benchmark_case`` (one synchronous case), ``seal_reference`` (a
blocking run kept as an immutable reference), ``_post_run_finalize`` (a detached run's
metrics.json). All share the reserved-metrics purge, the timing guard and the invariants.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone

from ....shared.responses import err
from ....shared.bench import build as build_mod, proc_run
from ....shared.bench.build_files import build_log_path
from ....shared.cluster.cpu_facts import local_machine

from . import command, procs, report
from ....shared.bench import metrics as metrics_mod
from ....shared.atomic import read_json, write_json
from .store import Store

DEFAULT_MAX_OUTPUT_MB = 512
REF_RUN_TIMEOUT       = 3600         # seconds


# ── shared metrics settling ───────────────────────────────────────────────────

def _settle_metrics(stdout: str, wall_s: float | None, returncode: int | None,
                    peak_rss_kb: int | None = None, peak_rss_total_kb: int | None = None,
                    processes: int | None = None, region: dict | None = None) -> dict:
    """Parse a run's metrics block and apply the purge + timing guard.

    Every launch path funnels through here so a forged reserved metric or an
    implausible self-reported time_s is caught identically everywhere.
    """
    run_metrics = metrics_mod.parse_metrics_block(stdout)
    forged = metrics_mod.strip_reserved_metrics(run_metrics)
    if forged:
        run_metrics["reserved_metrics_ignored"] = forged
    if wall_s is not None:
        metrics_mod.normalize_time_metrics(run_metrics, wall_s, region)
    if peak_rss_kb:
        run_metrics["peak_rss_mb"] = round(peak_rss_kb / 1024, 1)
    if peak_rss_total_kb:
        run_metrics["peak_rss_total_mb"] = round(peak_rss_total_kb / 1024, 1)
        run_metrics["processes"] = processes or 1
    if returncode is not None:
        run_metrics["returncode"] = returncode
    return run_metrics


def _memory(proc) -> tuple:
    """A measured run's memory: its largest process's peak, every process's summed, how
    many processes there were, and what its measured regions took."""
    return tuple(getattr(proc, k, None) for k in ("peak_rss_kb", "peak_rss_total_kb", "processes", "region"))


def keep_fingerprint(run_dir: str, proc) -> None:
    """Write what a measured run ran (``proc_run``'s ``fingerprint``) beside its output,
    for its profile to choose its tools by."""
    found = getattr(proc, "fingerprint", None)
    if found and found.get("programs"):
        try:
            write_json(os.path.join(run_dir, proc_run.PROCESSES_FILE), found)
        except OSError:
            pass


def _binary_fingerprint(path: str) -> dict:
    """Identify the executable a reference was sealed from, so a stale one can be named later."""
    try:
        st = os.stat(path)
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return {"path": path, "size": st.st_size,
                "mtime": round(st.st_mtime, 3), "sha256": h.hexdigest()}
    except OSError:
        return {}


def _apply_invariants(
    st: Store,
    run_metrics: dict,
    run_out: str,
    output_format: str,
    entry: dict,
    reference_name: str,
) -> dict:
    """Attach reference comparison + numerical invariants; return the comparison.

    Lifts the error norms to top-level metrics so requirements can gate on them,
    and adds ``finite`` / ``conservation_residual`` — the invariants the
    reserved-metrics design exists to compute server-side.
    """
    comparison: dict = {}
    if reference_name:
        comparison = compare_with_reference(st, run_out, reference_name, output_format)
        run_metrics["comparison_to_reference"] = {"reference": reference_name, **comparison}
        for k in ("l2_abs", "l2_rel", "linf_abs", "linf_rel"):
            if isinstance(comparison.get(k), (int, float)):
                run_metrics[k] = comparison[k]

    if reference_name:
        sealed = (read_json(os.path.join(st.reference_dir(reference_name),
                                                "config.json"), {}) or {}
                  ).get("executable_fingerprint") or {}
        current = _binary_fingerprint(entry.get("executable_path", ""))
        if sealed and current and sealed.get("sha256") != current.get("sha256"):
            run_metrics["reference_binary_changed"] = 1
            run_metrics.setdefault("comparison_to_reference", {})[
                "binary_changed"] = (
                "the executable differs from the one this reference was sealed "
                "from; the comparison holds only if the reference is still valid "
                "for this build")

    field = metrics_mod.load_field(run_out, output_format)
    if field is not None:
        run_metrics["finite"] = 1 if metrics_mod.finite_check(field) else 0
    conserved_key = entry.get("conserved_metric")
    if conserved_key and reference_name:
        residual = metrics_mod.conservation_discrepancy(
            run_metrics, st.load_ref_metrics(reference_name) or {}, conserved_key)
        if residual is not None:
            run_metrics["conservation_residual"] = residual
    return comparison


def compare_with_reference(
    st: Store,
    run_output_path: str | None,
    reference_name: str,
    output_format: str,
) -> dict:
    ref_output = st.ref_output_path(reference_name)
    if not ref_output:
        return {"error": f"Reference '{reference_name}' has no stored output field."}
    if not run_output_path or not os.path.isfile(run_output_path):
        return {"error": "Run did not produce an output_file — field comparison skipped."}
    a = metrics_mod.load_field(ref_output, output_format)
    b = metrics_mod.load_field(run_output_path, output_format)
    if a is None:
        return {"error": f"Could not load reference field from {ref_output}."}
    if b is None:
        return {"error": f"Could not load run output field from {run_output_path}."}
    return metrics_mod.field_norms(a, b)


# ── synchronous case run (shared by suite runs and the optimization runner) ───

def run_benchmark_case(
    st: Store,
    entry: dict,
    proxy_name: str,
    reference_name: str,
    extra_params: str,
    param_overrides: dict | None,
    extra_metrics: list[str],
    deadline: float,
    tag_suffix: str = "",
    per_case_timeout_s: float | None = None,
) -> tuple[str, dict]:
    """Run one case synchronously: ``(run_dir, row)``; the row has ``"error"`` on timeout or failure.

    Capped by *deadline* (monotonic) and *per_case_timeout_s*.
    """
    srd = st.proxy_runs_dir(proxy_name)
    os.makedirs(srd, exist_ok=True)
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + (f"_{tag_suffix}" if tag_suffix else "")
    run_dir = os.path.join(srd, tag)
    os.makedirs(run_dir, exist_ok=True)

    config = {
        "proxy_name":            proxy_name,
        "extra_params":         extra_params,
        "param_overrides":      param_overrides or {},
        "output_format":        entry.get("output_format", "npz"),
        "compare_to_reference": reference_name,
        "started_at":           datetime.now(timezone.utc).isoformat(),
    }
    procs.write_run_config(run_dir, config)

    _remaining = deadline - time.monotonic()
    if _remaining <= 0:
        return run_dir, {"error": "aggregate timeout"}

    try:
        argv = command.build_run_cmd(entry, run_dir, extra_params, param_overrides)
    except Exception as exc:
        return run_dir, {"error": f"cmd build failed: {exc}"}

    cap = _remaining if per_case_timeout_s is None else min(float(per_case_timeout_s), _remaining)
    log_file = procs.run_log_path(run_dir)
    t0 = time.time()
    try:
        with open(log_file, "w") as log_fh:
            # proc_run: the solver is code MIMIR did not write and may fork MPI
            # ranks or worker threads. Left running past a timeout they compete with
            # the very next timing this ratchet takes.
            proc = proc_run.run(
                argv, cwd=st.root, stdout=log_fh, stderr=subprocess.STDOUT,
                timeout=cap, rusage=True,
            )
    except subprocess.TimeoutExpired:
        return run_dir, {"error": f"timed out after {cap:.0f}s"}
    except (FileNotFoundError, OSError) as exc:
        return run_dir, {"error": str(exc)}

    elapsed = round(time.time() - t0, 2)
    # A solver that exits non-zero fails the case even if it printed a metrics
    # block first (same rule as seal_reference).  No metrics.json is written,
    # so the run dir reads as 'crashed' — which is what happened.
    if proc.returncode != 0:
        return run_dir, {"error": f"solver exited with code {proc.returncode}",
                         "returncode": proc.returncode}

    stdout = procs.read_log(run_dir)

    keep_fingerprint(run_dir, proc)
    run_metrics = _settle_metrics(stdout, elapsed, proc.returncode, *_memory(proc))

    proxy_out_key = run_metrics.pop("output_file", None)
    ext = command.output_ext(entry.get("output_format", "npz"))
    run_out = os.path.join(run_dir, f"output.{ext}")
    if proxy_out_key and os.path.isfile(str(proxy_out_key)):
        try:
            shutil.copy2(str(proxy_out_key), run_out)
        except OSError:
            pass

    output_format = entry.get("output_format", "npz")
    comparison = _apply_invariants(st,
        run_metrics, run_out, output_format, entry, reference_name)

    with open(os.path.join(run_dir, "metrics.json"), "w") as fh:
        json.dump(run_metrics, fh, indent=2)
    procs.update_active_link(st, proxy_name, run_dir)

    row = report.row_with_extra(run_metrics, comparison, extra_metrics, entry, run_dir)
    return run_dir, row


# ── reference sealing ─────────────────────────────────────────────────────────

def seal_reference(
    st: Store,
    entry: dict,
    reference_name: str,
    *,
    extra_params: str = "",
    param_overrides: dict | None = None,
    max_output_mb: int = DEFAULT_MAX_OUTPUT_MB,
    timeout_s: int = REF_RUN_TIMEOUT,
) -> tuple[dict, dict | None]:
    """Run a proxy and store its output as an immutable reference.

    ``(result, None)`` with ``{reference_name, ref_dir, metrics, output_stored, elapsed_s}``,
    or ``({}, err_response)``. Used by ``reference`` and ``benchmark_create``.
    """
    proxy_name = entry.get("name", "")
    timeout_s = max(10, min(timeout_s, REF_RUN_TIMEOUT))
    max_out_bytes = max_output_mb * 1024 * 1024

    os.makedirs(st.runs_dir(), exist_ok=True)
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tmp_run_dir = os.path.join(st.proxy_runs_dir(proxy_name), f"ref_{tag}")
    os.makedirs(tmp_run_dir, exist_ok=True)

    # A reference is immutable, so the binary it comes from is built here, on the machine
    # that seals it: sealed from a stale binary, or one built for another machine, it
    # would be wrong for good.
    built = build_mod.run_build(st.root, entry, tmp_run_dir, proxy=proxy_name)
    if built["status"] not in ("ok", "skipped"):
        return {}, err(f"Build failed before the reference: {built.get('error') or built['status']}.",
                       hint=f"Read {build_log_path(tmp_run_dir)}, fix the build, seal again.")

    rd = st.reference_dir(reference_name)
    os.makedirs(rd, exist_ok=True)
    config = {
        "proxy_name":     proxy_name,
        "extra_params":   extra_params,
        "output_format":  entry.get("output_format", "npz"),
        "reference_name": reference_name,
        "created_at":     datetime.now(timezone.utc).isoformat(),
        "executable_fingerprint": _binary_fingerprint(
            entry.get("executable_path", "")),
        # Where its numbers come from: an error to it measured elsewhere holds both machines.
        "machine": sealing_machine(),
    }
    procs.write_run_config(rd, config)

    try:
        argv = command.build_run_cmd(entry, tmp_run_dir, extra_params, param_overrides)
    except Exception as exc:
        return {}, err(f"Failed to expand run_cmd_template: {exc}")

    log_file = procs.run_log_path(tmp_run_dir)
    t0 = time.time()
    try:
        with open(log_file, "w") as log_fh:
            proc = proc_run.run(argv, cwd=st.root, stdout=log_fh, stderr=subprocess.STDOUT,
                                timeout=timeout_s, rusage=True)
    except subprocess.TimeoutExpired:
        return {}, err(f"Solver timed out after {timeout_s}s.",
                         hint="Increase timeout_s or use a smaller problem size "
                              "for the reference run.")
    except (FileNotFoundError, OSError) as exc:
        return {}, err(f"Failed to launch proxy: {exc}")

    elapsed = round(time.time() - t0, 2)
    stdout = procs.read_log(tmp_run_dir)

    if proc.returncode != 0:
        return {}, err(f"Solver exited with code {proc.returncode}.",
                         hint=f"Check stdout.log at {log_file}. Last output:\n"
                              + stdout[-500:])

    ref_metrics = _settle_metrics(stdout, elapsed, proc.returncode, *_memory(proc))
    ref_metrics["proxy_name"] = proxy_name

    output_stored: str | None = None
    output_format = entry.get("output_format", "npz")
    # Popped whatever the format: it names a path inside the temporary run directory,
    # which is gone by the time anyone reads these metrics.
    declared = str(ref_metrics.pop("output_file", "") or "")
    if output_format != "none":
        ext = command.output_ext(output_format)
        proxy_out = declared
        if not os.path.isfile(proxy_out):
            # The {output_file} path the solver was given: echoing it back in the
            # metrics block is optional, so the field is looked for where it was asked
            # for as well as where it was declared.
            proxy_out = os.path.join(tmp_run_dir, f"output.{ext}")
        size = os.path.getsize(proxy_out) if os.path.isfile(proxy_out) else None
        if size is None:
            ref_metrics["output_file_warning"] = (
                f"No field output found at {proxy_out} and none declared via "
                "output_file= in the metrics block. Field not stored, so field "
                "comparisons (l2_rel/linf_rel) against this reference are unavailable."
            )
        elif size > max_out_bytes:
            ref_metrics["output_file_warning"] = (
                f"output_file ({size / 1024 / 1024:.1f} MB) exceeds "
                f"max_output_mb={max_output_mb}. Field not stored."
            )
        else:
            dest = os.path.join(rd, f"output.{ext}")
            try:
                shutil.copy2(proxy_out, dest)
                output_stored = dest
                ref_metrics["output_size_mb"] = round(size / 1024 / 1024, 3)
                # The field's type sets how close a reordered sum can stay to it (precision_floor).
                try:
                    field = metrics_mod.load_field(dest, output_format)
                    if hasattr(field, "dtype"):
                        ref_metrics["dtype"] = str(field.dtype)
                except Exception:
                    pass
            except OSError as exc:
                ref_metrics["output_file_warning"] = f"Could not copy output file: {exc}"

    with open(os.path.join(rd, "metrics.json"), "w") as fh:
        json.dump(ref_metrics, fh, indent=2)

    return {
        "reference_name": reference_name,
        "ref_dir":        rd,
        "metrics":        ref_metrics,
        "output_stored":  output_stored,
        "elapsed_s":      elapsed,
        "machine":        config["machine"],
        **({"build_s": built["duration_s"]} if built["status"] == "ok" else {}),
        **({"note": LOGIN_SEAL_NOTE} if config["machine"].get("execution_context") == "login" else {}),
    }, None


# Said of a reference sealed on a login node, where nothing a session measures runs.
LOGIN_SEAL_NOTE = (
    "Sealed on a login node. A session measured on the compute nodes with an absolute bound on "
    "an error to this reference will not compare to it: seal it there instead, "
    "proxy_cluster(op='reference', partition=<the session's>), or bound the error by "
    "of_baseline.")


def sealing_machine() -> dict:
    """The machine sealing a reference, as a run records its own: what its numbers hold."""
    machine = local_machine()
    machine.pop("power", None)  # the clock moves a timing, not the numbers
    return machine


# ── detached-run finalize ─────────────────────────────────────────────────────

def _post_run_finalize(
    st: Store,
    run_dir: str,
    proxy_name: str,
    compare_to_reference: str,
    output_format: str,
    wall_s: float | None = None,
    returncode: int | None = None,
) -> None:
    """Parse stdout.log into metrics.json for a detached run; a non-zero exit writes none (crashed)."""
    if returncode is None:
        returncode = procs.read_int_file(os.path.join(run_dir, "returncode"))
    if returncode is not None and returncode != 0:
        return
    if wall_s is None:
        wall_ms = procs.read_int_file(os.path.join(run_dir, "wall_time_ms"))
        if wall_ms is not None:
            wall_s = round(wall_ms / 1000.0, 3)

    stdout = procs.read_log(run_dir)
    peak_rss_kb, peak_rss_total_kb, processes = (
        procs.read_int_file(os.path.join(run_dir, name))
        for name in ("peak_rss_kb", "peak_rss_total_kb", "processes"))
    run_metrics = _settle_metrics(stdout, wall_s, returncode, peak_rss_kb, peak_rss_total_kb,
                                  processes,
                                  region=read_json(os.path.join(run_dir, proc_run.REGION_FILE)))

    # The registry entry only carries conserved_metric here; a missing or
    # unreadable registry just means no conservation residual, not a failure.
    reg, _ = st.load_registry_or_err()
    entry  = (reg or {}).get(proxy_name) or {}
    run_out = os.path.join(run_dir, f"output.{command.output_ext(output_format)}")
    _apply_invariants(st, run_metrics, run_out, output_format, entry, compare_to_reference)

    mp = os.path.join(run_dir, "metrics.json")
    try:
        with open(mp, "w") as fh:
            json.dump(run_metrics, fh, indent=2)
    except OSError:
        pass
