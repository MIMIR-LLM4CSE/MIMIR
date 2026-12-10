"""The life of an optimization session (``proxy_eval``): init, configure, the resets,
rebaseline and end. Its measures are ``eval_runs``, its profiles ``eval_profile``; every
response names the exact next call."""

from __future__ import annotations

import json
import os
import socket
import subprocess
from datetime import datetime, timezone

from . import with_next, err, ok
from .._lib.procs import (
    run_state,
    opt_active_run_dir,
)
from .._lib.measure_queue import MEASURE_MODES
from .._lib.ratchet_store import append_ledger, load_best, read_ledger, save_best
from ....shared.bench.ratchet import effective_repeat, incumbent_tree
from ._eval_validate import (
    check_optimize_paths,
    check_reference_requirements,
    check_requirements,
)
from .._lib import measurement, requests, tree_snapshot
from ....shared.bench import spec as spec_lib
from . import requests_ops
from ._eval_ratchet import retire_failing_best
from .code_map import session as code_map_session
from .eval_common import (
    NEXT_RUN,
)
from ....shared.atomic import read_json
from .._lib.store import Store


_METRICS_HINT = "proxy_eval_status(op='metrics') lists the metrics and what each needs."


def _workspace_branch(st: Store) -> str:
    """The workspace's git branch, or "": what tells parallel axes' ledgers apart."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=st.real_root(),
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    branch = (done.stdout or "").strip()
    return "" if done.returncode != 0 or branch == "HEAD" else branch


def _init_payload(*, proxy_name, benchmark_name, abs_src, abs_paths, baseline_id,
                  baseline_existed, requirements, primary_goal, primary_metric,
                  min_improvement, cfg) -> dict:
    """What init answers with: the session as recorded, and how to work in it.

    Separated from the persistence above because it is prose, and because it is the
    only place the loop's rules are stated to the caller — what to edit, what the
    first run has to be, and what an edit must beat.
    """
    repeat = effective_repeat(cfg)
    edited = ", ".join(os.path.basename(p) for p in abs_paths)
    payload = {
        "proxy_name":        proxy_name,
        "benchmark_name":    benchmark_name,
        "proxy_source_path": abs_src,
        "optimize_paths":    abs_paths,
        "baseline_id":       baseline_id,
        "baseline_existed":  baseline_existed,
        "requirements":      requirements,
        "objective":         f"{primary_goal}imize {primary_metric} subject to the requirements",
        # What a run costs and what it has to beat. Both were once silent, and the
        # threshold was a constant asserting a property of a machine nobody had measured.
        "repeat":            repeat,
        "min_improvement":   float(min_improvement),
        "margin_note": (
            f"Each case is measured {repeat}x and reduced to its median. A run must "
            f"beat the incumbent by {min_improvement:.1%} OR by the spread measured "
            f"across the baseline's own replicates, whichever is larger — so an edit "
            f"cannot be accepted on a difference this machine produces without it."
        ),
        # Names optimize_paths, never proxy_source_path: pointing a model at the
        # harness is what makes it optimise a copy of the thing instead of the thing.
        "note": ("Baseline already recorded — kept, not moved. " if baseline_existed
                 else "Baseline tree snapshotted. ")
            + f"Edit {edited} between runs — never the harness at "
            + os.path.basename(abs_src) + ", which only runs the code and prints "
            "metrics. The FIRST run must be launched with those files untouched: it is "
            "the baseline every later number is compared against, and until it exists "
            "no run can be accepted. Feasible runs that improve the objective are "
            "accepted; regressions are rejected — revert them with "
            "proxy_eval(op='reset_to_best', confirm=True).",
    }
    if baseline_existed:
        # Said on the reply rather than buried in a doc: this is the moment a model
        # discovers its harness was wrong, and the unsupported route out of it
        # (end + clean + init) moves the baseline by destroying the ledger.
        payload["baseline_note"] = (
            "This baseline was taken by an earlier init and has NOT been moved — "
            "comparisons still run against the original tree. If the harness itself "
            "was wrong and the baseline must be re-measured from the tree as it "
            "stands, use proxy_eval(op='rebaseline', confirm=True): it archives the "
            "ledger and best-so-far instead of discarding them.")
    return payload


def init(
    st: Store,
    proxy_name: str,
    benchmark_name: str,
    requirements: list[dict],
    proxy_source_path: str,
    optimize_paths: list[str] | None = None,
    python_executable: str = "",
    max_hours: float = 0.0,
    primary_metric: str = "time_s",
    primary_goal: str = "min",
    min_improvement: float = 0.02,
    max_stall: int = 5,
    convergence: dict | None = None,
    repeat: int = 0,
    spec: dict | None = None,
) -> dict:
    entry, error = st.entry_or_err(proxy_name)
    if error:
        return error

    suite = st.load_suite(benchmark_name)
    if suite is None:
        return err(f"Benchmark suite '{benchmark_name}' not found.",
                   hint="Create one with proxy_exec(op='benchmark_create', ...) "
                        "or proxy_manage(op='suite_define', ...) first.")

    if spec:
        spec_err = spec_lib.check(spec, st.load_opt_config(proxy_name) or {}, suite, entry)
        if spec_err:
            return err(spec_err, hint=_METRICS_HINT)
        held = spec_lib.apply({}, spec)
        requirements, primary_metric, primary_goal = held["requirements"], held["primary_metric"], held["primary_goal"]
    req_err = check_requirements(requirements)
    if req_err:
        return err(req_err)

    ref_err = check_reference_requirements(requirements, suite, entry)
    if ref_err:
        return err(ref_err)

    if primary_goal not in ("min", "max"):
        return err(f"primary_goal must be 'min' or 'max', got '{primary_goal}'.")
    if max_stall < 1:
        return err(f"max_stall must be >= 1, got {max_stall}.")
    if min_improvement < 0:
        return err(f"min_improvement must be >= 0, got {min_improvement}.")
    if repeat < 0:
        return err(f"repeat must be >= 0 (0 = decide from the metric), got {repeat}.")

    abs_src = os.path.abspath(proxy_source_path)
    if not os.path.isfile(abs_src):
        return err(f"proxy_source_path not found: {abs_src}")

    paths_err = check_optimize_paths(st, list(optimize_paths or []), abs_src)
    if paths_err:
        return err(paths_err)
    abs_paths = [os.path.abspath(p) for p in (optimize_paths or [])]
    if python_executable and not os.path.isfile(python_executable):
        return err(f"python_executable not found: {python_executable}")

    # The baseline snapshots the whole tracked tree, and a re-init never moves it: comparisons
    # stay against the original.
    os.makedirs(st.dir, exist_ok=True)
    prior = st.load_opt_config(proxy_name) or {}
    baseline_existed = bool(prior.get("baseline_id"))
    if baseline_existed:
        baseline_id  = prior["baseline_id"]
        baseline_fp  = prior.get("baseline_fingerprint", "")
        baseline_run = prior.get("baseline_run_id", "")
    else:
        try:
            baseline_id = tree_snapshot.snapshot(
                st.opt_git_dir(), st.real_root(), abs_paths,
                f"baseline: {proxy_name} before optimisation",
            )
        except tree_snapshot.SnapshotError as exc:
            return err(f"Could not snapshot the baseline tree: {exc}",
                       hint="Check that optimize_paths are readable and the proxy store "
                            "is writable.")
        baseline_fp  = tree_snapshot.fingerprint(st.real_root(), abs_paths)
        baseline_run = ""

    cfg = {
        "proxy_name":        proxy_name,
        "benchmark_name":    benchmark_name,
        "requirements":      requirements,
        "proxy_source_path": abs_src,
        "optimize_paths":    abs_paths,
        "baseline_id":       baseline_id,
        # Content hash of the untouched tree. prepare_run refuses the first run if the
        # files have already moved away from it, so the baseline is measured, not assumed.
        "baseline_fingerprint": baseline_fp,
        "baseline_run_id":   baseline_run,
        "python_executable": python_executable,
        "max_hours":         max_hours if max_hours > 0 else 24.0,
        "primary_metric":    primary_metric,
        "primary_goal":      primary_goal,
        "min_improvement":   float(min_improvement),
        "max_stall":         int(max_stall),
        "repeat":            int(repeat),
        "stall":             0,
        "convergence":       convergence or {},
        # Where this axis is being worked. Empty outside a git repository, and equal to
        # the main branch for an ordinary session — it earns its keep when several
        # sub-agents each optimise a copy of their own.
        "branch":            _workspace_branch(st),
        # The tree the snapshots' paths are relative to: a merge rewrites this session's
        # paths from here to its own copy.
        "root":              st.real_root(),
        "initialized_at":    datetime.now(timezone.utc).isoformat(),
    }
    if spec:
        spec_lib.apply(cfg, spec)
    st.save_opt_config(cfg)

    return ok(with_next(_init_payload(
        proxy_name=proxy_name, benchmark_name=benchmark_name, abs_src=abs_src,
        abs_paths=abs_paths, baseline_id=baseline_id,
        baseline_existed=baseline_existed, requirements=requirements,
        primary_goal=primary_goal, primary_metric=primary_metric,
        min_improvement=min_improvement, cfg=cfg), NEXT_RUN))


def configure(
    st: Store,
    proxy_name: str = "",
    requirements: list[dict] | None = None,
    benchmark_name: str = "",
    python_executable: str = "",
    max_hours: float = 0.0,
    spec: dict | None = None,
    *,
    repeat: int | None = None,
    min_improvement: float | None = None,
    measure: str = "",
) -> dict:
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.",
                   hint="Call proxy_eval(op='init', ...) first.")
    before = spec_lib.of(cfg)

    # Requirements given alone are the spec's constraints said the old way.
    if requirements is not None:
        spec = {**(spec or {}), "constraints": requirements}
    loosened: list[dict] = []
    if spec:
        # What is not said again is kept: a configure names only what changes.
        whole = spec_lib.merged(before, spec)
        spec_err = spec_lib.check(whole, cfg, st.load_suite(cfg.get("benchmark_name", "")) or {},
                                  st.entry_or_err(cfg.get("proxy_name", ""))[0] or {})
        if spec_err:
            return err(spec_err, hint=_METRICS_HINT)
        req_err = check_requirements(whole.get("constraints") or [])
        if req_err:
            return err(req_err)
        reason = str(spec.get("reason") or "").strip()
        if cfg.get("baseline_run_id") and not reason:
            return err("Changing a measured session's spec says why: give spec.reason.")
        spec_lib.apply(cfg, whole)
        loosened = spec_lib.loosened(before, spec_lib.of(cfg), cfg)

    if benchmark_name:
        if st.load_suite(benchmark_name) is None:
            return err(f"Benchmark suite '{benchmark_name}' not found.")
        cfg["benchmark_name"] = benchmark_name

    if python_executable:
        if not os.path.isfile(python_executable):
            return err(f"python_executable not found: {python_executable}")
        cfg["python_executable"] = python_executable

    if max_hours > 0:
        cfg["max_hours"] = max_hours

    if repeat is not None:
        if repeat < 0:
            return err(f"repeat must be >= 0 (0 = decide from the metric), got {repeat}.")
        cfg["repeat"] = int(repeat)
    if min_improvement is not None:
        if not 0 <= min_improvement < 1:
            return err(f"min_improvement is a fraction in [0, 1), got {min_improvement}.")
        cfg["min_improvement"] = float(min_improvement)
    if measure:
        if measure not in MEASURE_MODES:
            return err(f"measure is one of {', '.join(MEASURE_MODES)}, got {measure!r}.")
        cfg["measure"] = measure

    # Re-check reference-dependent requirements against the (possibly new)
    # suite and registration — same dead-end guard as init.
    final_suite = st.load_suite(cfg.get("benchmark_name", "")) or {}
    entry, error = st.entry_or_err(cfg.get("proxy_name", ""))
    if error:
        return error
    ref_err = check_reference_requirements(
        cfg.get("requirements") or [], final_suite, entry)
    if ref_err:
        return err(ref_err)

    cfg["updated_at"] = datetime.now(timezone.utc).isoformat()
    st.save_opt_config(cfg)
    answer: dict = {"config": cfg, **({"loosened": loosened} if loosened else {})}
    if spec and cfg.get("baseline_run_id"):
        _journal_spec(st, cfg, before, str(spec.get("reason")).strip(), loosened)
        # A best measured under looser constraints may not meet these: it is no value to beat.
        retired = retire_failing_best(st, cfg.get("proxy_name", ""), cfg, str(spec.get("reason")).strip())
        if retired:
            answer["retired"] = retired
            back = retired["best"]
            answer["note"] = (
                f"The best, {retired['retired']}, does not meet the constraints as they now stand, so it "
                "is no longer the value to beat: "
                + (f"{back['run_id']} is the best again." if back else
                   "no kept run meets them, and the next feasible run sets the best.")
                + " Gains from here are counted against code that meets them. Say so in your reply, "
                "and restore a tree that meets them before the next edit"
                + (" (reset_to_best)." if back else " (fix the code, or reset to the baseline)."))
    if any(item["correctness"] for item in loosened):
        answer["note"] = ((answer.get("note", "") + " ").lstrip()
                          + "This loosens what the solution must satisfy. Say so in your reply, with why; "
                          "it reads from the next verdict on, and runs already judged keep theirs.")
    return ok(with_next(answer, NEXT_RUN))


def _journal_spec(st: Store, cfg: dict, before: dict, reason: str, loosened: list[dict]) -> None:
    """A spec changed mid-session, in its history: when (after which run), why, from what to what."""
    name = cfg.get("proxy_name", "")
    rows = read_ledger(st, name)
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "after_run": rows[-1].get("run_id") if rows else "",
             "reason": reason, "before": before, "after": spec_lib.of(cfg),
             **({"loosened": loosened} if loosened else {})}
    try:
        with open(st.spec_history_file(name), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass



def _restored_payload(paths: list[str], rewritten: list[str]) -> dict:
    """What a restore rewrote (the files the next build sees as new), not what it covered."""
    names = [os.path.basename(p) for p in rewritten]
    return {"restored": names, "unchanged": max(0, len(paths) - len(names))}


def _rebuild_note(rewritten: list[str]) -> str:
    """The sentence that tells the caller what this costs to rebuild."""
    if not rewritten:
        return (" Nothing was written: the tree was already in that state, so the "
                "next run has nothing to rebuild.")
    return (f" {len(rewritten)} file(s) were rewritten; the build system will "
            "recompile those and what depends on them, not the whole set.")


def reset(st: Store, proxy_name: str = "") -> dict:
    """Restore every tracked file to the baseline tree taken at init."""
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.",
                   hint="Call proxy_eval(op='init', ...) first.")

    paths       = list(cfg.get("optimize_paths") or [])
    baseline_id = cfg.get("baseline_id", "")
    if not paths or not baseline_id:
        return err("No baseline tree recorded for this session.",
                   hint="Call proxy_eval(op='init', ...) again.")

    try:
        rewritten = tree_snapshot.restore(
            st.opt_git_dir(), st.real_root(), paths, baseline_id)
    except tree_snapshot.SnapshotError as exc:
        return err(f"Could not restore the baseline tree: {exc}",
                   hint="The snapshot store may be missing or unwritable.")

    return ok(with_next({
        **_restored_payload(paths, rewritten),
        "from":      "baseline",
        "note": "Every tracked file is back to the baseline taken at init. "
                "Try a different modification approach."
                + _rebuild_note(rewritten),
    }, NEXT_RUN + " to verify the baseline"))


def reset_to_best(st: Store, proxy_name: str = "") -> dict:
    """Restore the proxy source file from the best-so-far snapshot.

    Unlike ``reset`` (which restores the original canonical baseline), this reverts
    to the source of the best *accepted* run — the way to undo a regression without
    discarding the improvements found so far.
    """
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.",
                   hint="Call proxy_eval(op='init', ...) first.")
    name = cfg.get("proxy_name", "")
    best = load_best(st, name)
    if not best:
        return err("No best-so-far recorded yet — no feasible run has been accepted.",
                   hint="Run at least once until requirements pass, or use "
                        "proxy_eval(op='reset', confirm=True) to restore the baseline.")

    paths    = list(cfg.get("optimize_paths") or [])
    snapshot = best.get("tree_snapshot") or ""
    if not paths:
        return err("optimize_paths not set in config.",
                   hint="Call proxy_eval(op='init', ...) again.")
    if not snapshot:
        return err("The best run predates tree snapshots.",
                   hint="Use proxy_eval(op='reset', confirm=True) to restore the baseline.")

    # All of them or none: restoring a per-file best would assemble a combination that
    # was never measured together.
    try:
        rewritten = tree_snapshot.restore(
            st.opt_git_dir(), st.real_root(), paths, snapshot)
    except tree_snapshot.SnapshotError as exc:
        return err(f"Could not restore the best tree: {exc}",
                   hint="Use proxy_eval(op='reset', confirm=True) to restore the baseline.")

    return ok(with_next({
        **_restored_payload(paths, rewritten),
        "from_best":    best.get("run_id"),
        "primary_value": best.get("primary_value"),
        "note": "Every tracked file is back to the state of the best accepted run. "
                "Try a different modification approach from there."
                + _rebuild_note(rewritten),
    }, NEXT_RUN + " to verify, or summarize if converged"))


def reset_to_request(st: Store, request_id: str) -> dict:
    """Restore every tracked file to the tree a request started from, so each of its
    variants is measured from the same code and none carries another's edit. A request
    opened before any session pins its start at the first restore: the session as it
    stands then."""
    row = requests.get(st, request_id)
    if row is None:
        return err(f"No request {requests.normalise(request_id)}.",
                   hint="proxy_request(op='list') names them.")
    start = row.get("start") or {}
    if not start.get("tree"):
        start = requests_ops.start_of(st, start.get("proxy", ""))
        if not start.get("tree"):
            return err("No optimization session to start the request from.",
                       hint="Set one up with proxy_eval(op='init', ...) first.")
        requests.update(st, row["id"], {"start": start})
    cfg = st.load_opt_config(start.get("proxy", ""))
    paths = list(cfg.get("optimize_paths") or [])
    if not paths:
        return err("optimize_paths not set in config.",
                   hint="Call proxy_eval(op='init', ...) again.")
    try:
        rewritten = tree_snapshot.restore(st.opt_git_dir(), st.real_root(), paths, start["tree"])
    except tree_snapshot.SnapshotError as exc:
        return err(f"Could not restore the request's starting tree: {exc}",
                   hint="The snapshot store may be missing or unwritable.")
    return ok(with_next({
        **_restored_payload(paths, rewritten),
        "request": row["id"],
        "from_run": start.get("run_id"),
        "primary_value": start.get("value"),
        "note": f"Every tracked file is back to where {row['id']} started. Implement the next "
                "variant from here." + _rebuild_note(rewritten),
    }, f"implement the variant, then proxy_eval(op='run', axis='[{row['id']}.k] <variant>', confirm=True)"))


def apply_run(st: Store, run_id: str, proxy_name: str = "") -> dict:
    """Put a settled run's own edit onto the files as they stand: the change from the tree it
    was measured against to the tree it ran. Small gains on independent axes are combined
    this way, then measured together."""
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.", hint="Call proxy_eval(op='init', ...) first.")
    name = cfg.get("proxy_name", "")
    ledger = read_ledger(st, name)
    row = next((r for r in ledger if r.get("run_id") == run_id), None)
    if row is None or not row.get("launch_tree"):
        return err(f"No settled run {run_id} with a launch tree in {name}.",
                   hint="proxy_eval_status(op='runs') lists them; axes_tried.near_misses names the ones to combine.")
    base = incumbent_tree(cfg, ledger, row)
    if not base:
        return err(f"The tree {run_id} was measured against is not on record.")
    paths = list(cfg.get("optimize_paths") or [])
    changed, why = tree_snapshot.apply_patch(st.opt_git_dir(), st.real_root(), paths, base, row["launch_tree"])
    if not changed:
        return err(f"{run_id}'s edit does not apply to the files as they stand: {why}",
                   hint="Nothing was written. Apply it by hand from proxy_eval_status(op='diff'), "
                        "or start from another tree.")
    return ok(with_next({
        "applied": run_id, "axis": row.get("axis", ""), "files": changed,
        "note": f"{run_id}'s edit ({row.get('axis') or 'no axis'}) is on the files, beside what they held. "
                "Measure the combination as one run.",
    }, "proxy_eval(op='run', axis='combine: ...', confirm=True)"))


def rebaseline(st: Store, proxy_name: str = "") -> dict:
    """Take a new baseline from the current tree, archiving the ledger and best (never deleting)."""
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.",
                   hint="Call proxy_eval(op='init', ...) first.")

    name = cfg.get("proxy_name", "") or proxy_name
    paths = [os.path.abspath(p) for p in (cfg.get("optimize_paths") or [])]
    if not paths:
        return err("optimize_paths not set in config.",
                   hint="Call proxy_eval(op='init', ...) again.")

    active = opt_active_run_dir(st, name)
    if active and run_state(active).get("state") in ("running", "pending"):
        return err("A run is still active — stop it before re-baselining.",
                   hint="proxy_eval(op='stop', confirm=True), then retry.")

    current = tree_snapshot.fingerprint(st.real_root(), paths)
    measured = measurement.fingerprint(st, cfg)
    adopted = _run_of_this_tree(st, name, current, measured)
    # The map is drawn from the ledger, which moves aside: what it drew is kept first.
    try:
        frozen = code_map_session.freeze(st, name, "rebaselined")
    except Exception as exc:
        return err(f"Could not keep the optimisation graph, so nothing was re-baselined: {exc}",
                   hint="Check that proxy_bench/history is writable, then retry.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archived = _archive_session_history(st, name, stamp)

    try:
        baseline_id = tree_snapshot.snapshot(
            st.opt_git_dir(), st.real_root(), paths,
            f"rebaseline: {name} at {stamp}",
        )
    except tree_snapshot.SnapshotError as exc:
        return err(f"Could not snapshot the new baseline tree: {exc}",
                   hint="Check that optimize_paths are readable and the proxy store "
                        "is writable.")

    previous = cfg.get("baseline_id", "")
    cfg["baseline_id"] = baseline_id
    cfg["baseline_fingerprint"] = tree_snapshot.fingerprint(st.real_root(), paths)
    cfg["baseline_run_id"] = ""
    # The next baseline run pins the session to wherever it executes, and what measures it.
    cfg.pop("machine", None)
    cfg.pop("measurement", None)
    cfg["stall"] = 0
    cfg["stall_reviewed"] = False
    cfg["rebaselined_at"] = datetime.now(timezone.utc).isoformat()
    cfg["previous_baseline_id"] = previous
    if adopted is not None:
        row, machine = adopted
        cfg["baseline_run_id"] = row["run_id"]
        if machine.get("machine_signature"):
            cfg["machine"] = machine
        cfg["measurement"] = measured
        if isinstance(row.get("primary_spread"), (int, float)):
            cfg["noise_floor"] = float(row["primary_spread"])
        append_ledger(st, name, {**row, "verdict": "accept", "stall": 0, "adopted": True,
                             "best_run_id": row["run_id"]})
        save_best(st, name, row["run_id"], row.get("primary_value"), baseline_id,
                  wall_value=row.get("wall_value"), values=row.get("values"),
                  replicates=row.get("primary_replicates"))
    cfg.pop("ended_at", None)
    st.save_opt_config(cfg)

    if adopted is not None:
        return ok(with_next({
            "rebaselined": name, "baseline_id": baseline_id,
            "previous_baseline_id": previous, "archived": archived,
            "adopted_run": adopted[0]["run_id"],
            **({"graph_kept": frozen} if frozen else {}),
            "note": f"The tree as it stands is the new baseline, and run {adopted[0]['run_id']} "
                    "already measured exactly this tree, quietly and under this machine's "
                    "settings: it is the baseline's measure, so nothing needs running before "
                    "the next edit. The ledger and best that led here are archived.",
        }, "edit the optimize_paths files, then " + NEXT_RUN))

    return ok(with_next({
        "rebaselined":         name,
        "baseline_id":         baseline_id,
        "previous_baseline_id": previous,
        "archived":            archived,
        **({"graph_kept": frozen} if frozen else {}),
        "note": "The tree as it stands is the new baseline. Every later comparison is "
                "against THIS point, not against the original — the ledger and best-so-far "
                "that led here are archived, not deleted, so the earlier progression is "
                "still on record. Measure the new baseline before editing anything.",
    }, NEXT_RUN + " to measure the new baseline"))


def _run_of_this_tree(st: Store, name: str, fingerprint: str,
                      measured: dict) -> tuple[dict, dict] | None:
    """The latest judged run of exactly *fingerprint*, measured as *measured* (the harness,
    suite, registration and references as they stand), feasibly and quietly, and its
    machine. One taken here counts only under this machine's clock settings now; one taken
    elsewhere (a compute node, from the login node) counts, compared to there."""
    from ....shared.bench.ratchet import noise_limit
    from ....shared.cluster.cpu_facts import power_state
    cfg = st.load_opt_config(name) or {}
    for row in reversed(read_ledger(st, name)):
        if row.get("verdict") in ("noisy", "incomparable", None) or not row.get("feasible"):
            continue
        if row.get("primary_value") is None:
            continue
        spread = row.get("primary_spread")
        if isinstance(spread, (int, float)) and spread > noise_limit(cfg):
            continue
        run_dir = os.path.join(st.opt_session_runs_dir(name), row.get("run_id", ""))
        launch = read_json(os.path.join(run_dir, "tree_at_launch.json")) or {}
        if launch.get("fingerprint") != fingerprint:
            continue
        if (read_json(os.path.join(run_dir, "config.json")) or {}).get("measurement") != measured:
            continue
        machine = read_json(os.path.join(run_dir, "machine.json")) or {}
        if (machine.get("host") == socket.gethostname()
                and machine.get("power") and machine["power"] != power_state()):
            return None
        return row, machine
    return None


def _archive_session_history(st: Store, proxy_name: str, stamp: str) -> list[str]:
    """Move the ledger and best-so-far aside under *stamp*; return what moved.

    Renamed rather than removed. A ledger is the only record that a run happened at
    all, and the reason to re-baseline is never "that history was wrong".
    """
    moved: list[str] = []
    for path in (st.opt_ledger_file(proxy_name), st.opt_best_file(proxy_name)):
        if not os.path.isfile(path):
            continue
        base, ext = os.path.splitext(path)
        target = f"{base}.{stamp}{ext}"
        try:
            os.replace(path, target)
        except OSError:
            continue
        moved.append(os.path.basename(target))
    return moved


def end(st: Store, proxy_name: str = "") -> dict:
    """End the proxy's optimisation: its seal lifts (files stay); refused while a run is in flight."""
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.",
                   hint="Nothing to end. Call proxy_eval(op='init', ...) to start one.")
    name = cfg.get("proxy_name", "") or proxy_name

    active = opt_active_run_dir(st, name)
    if active and run_state(active).get("state") in ("running", "pending"):
        return err("A run is still active — stop it before ending the session.",
                   hint="proxy_eval(op='stop', confirm=True), then proxy_eval(op='end', confirm=True).")

    cfg["ended_at"] = datetime.now(timezone.utc).isoformat()
    st.save_opt_config(cfg, name)
    return ok(with_next({
        "ended":  name,
        "note": "Optimization session ended; source/snapshots/ledger kept for history. "
                "The proxy can be run directly again. Re-init to optimize further.",
    }, "proxy_eval(op='init', ...) to start a new session, or you are done."))
