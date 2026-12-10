"""Proxy registration ops: list/inspect (read-only) and register/update/unregister."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone

from . import check_name, with_next, err, ok
from .._lib.procs import validate_batch_args, validate_batch_token
from ....shared.bench import build
from .._lib.command import PARAM_EXT
from .._lib.procs import run_state
from ....shared.atomic import read_json
from .code_map import session as code_map_session
from .._lib.store import Store
from ....shared.cluster.script import check_module_names, check_setup_lines

# Registration fields carried by the ``metadata`` dict parameter. Descriptive,
# except the build triple: ``build_cmd`` is executed by the server before every
# evaluation run (see shared/bench/build.py), and ``build_cwd``/``build_timeout_s``
# parameterise it.
# On-disk registry entries keep these flat, so existing registries stay valid.
_METADATA_DEFAULTS: dict = {
    "arch": "",
    "backend": "",
    "parallelism": "",
    "peak_gflops_per_s": 0.0,
    "peak_bandwidth_gbytes_per_s": 0.0,
    "tags": [],
    "version": "",
    "build_cmd": "",
    # Where build_cmd runs (default: the workspace root) and how long it may take
    # (default: 30 min). See shared/bench/build.py for why the server runs the build itself.
    "build_cwd": "",
    "build_timeout_s": 0.0,
    # Where the build is submitted on a cluster: a build_partition splits
    # proxy_cluster(op='eval') into a build job and a run job. Zero/empty values mean "as the
    # run phase". build_env: variables pinned for the build over the server's environment.
    "build_env": {},
    "build_partition": "",
    "build_constraint": "",
    "build_cpus_per_task": 0,
    "build_mem": "",
    "build_wall_time": "",
    "source_url": "",
    "notes": "",
    "input_description": "",
    "output_description": "",
    "usage_examples": [],
    # Name of a conserved scalar the proxy emits in its metrics block; when set,
    # runs compared to a reference also report `conservation_residual`.
    "conserved_metric": "",
    # What a job on a compute node runs MIMIR's side with (``_lib/node_python``): shell
    # lines run before the interpreter is looked for (a module load), an interpreter on
    # the node, and modules it must import beyond those the proxy's output needs.
    "node_setup": [],
    "python_executable": "",
    "python_requires": [],
}


# Top-level fields a caller may also pass inside ``metadata``: they are moved to their field.
_LIFTED = ("description",)

_KINDS = {str: "a string", list: "a list", dict: "a mapping"}


def _lift(metadata: dict | None) -> tuple[dict, dict]:
    """*metadata* without the top-level fields it carries, and those fields."""
    meta = dict(metadata or {})
    return meta, {k: meta.pop(k) for k in _LIFTED if k in meta}


def _check_metadata(metadata: dict | None) -> str | None:
    if not metadata:
        return None
    unknown = sorted(set(metadata) - set(_METADATA_DEFAULTS) - set(_LIFTED))
    if unknown:
        return (f"Unknown metadata key(s): {', '.join(unknown)}. "
                f"Valid keys: {', '.join(sorted([*_METADATA_DEFAULTS, *_LIFTED]))}.")
    for key, value in metadata.items():
        kind: type = str if key in _LIFTED else type(_METADATA_DEFAULTS[key])
        if kind in _KINDS and value is not None and not isinstance(value, kind):
            return f"metadata {key} is {_KINDS[kind]}, not {type(value).__name__}: {value!r}."
    # Caught here rather than at build time: a shell operator in build_cmd fails
    # half an hour into the first run, with a message about a missing target.
    bad = build.check_cmd(str(metadata.get("build_cmd") or ""))
    if bad:
        return bad
    # Same reason as above: a malformed variable name surfaces as a build that fails
    # to launch, half an hour in, with a message about something else.
    bad_env = build.check_env(metadata.get("build_env"))
    if bad_env:
        return bad_env
    bad = (check_setup_lines(metadata.get("node_setup") or [])
           or check_module_names(metadata.get("python_requires") or []))
    if bad:
        return bad
    python = metadata.get("python_executable") or ""
    if not isinstance(python, str) or any(c in python for c in "\n\r\0"):
        return "python_executable is one path or command name, on one line."
    # The build's placement lands in #SBATCH or #BSUB lines: a newline would forge more.
    for field in ("build_partition", "build_constraint"):
        bad = validate_batch_token(str(metadata.get(field) or ""), field)
        if bad:
            return bad
    if any(metadata.get(k) for k in ("build_cpus_per_task", "build_mem", "build_wall_time")):
        try:
            cpus = int(metadata.get("build_cpus_per_task") or 1)
        except (TypeError, ValueError):
            return "build_cpus_per_task is a whole number of cores."
        bad = validate_batch_args("build", 0, cpus, str(metadata.get("build_mem") or "1G"),
                                  str(metadata.get("build_wall_time") or "01:00:00"))
        if bad:
            return f"{bad} (in the build's placement)"
    return None


def _proxy_readme(entry: dict) -> str:
    """Generate a structured human-readable documentation string for a proxy entry."""
    lines = []
    name = entry.get("name", "?")
    lines.append(f"# Proxy: {name}")
    lines.append("")

    if entry.get("description"):
        lines.append(f"**Description:** {entry['description']}")
        lines.append("")

    lines.append("## Identity")
    for key in ("version", "arch", "backend", "parallelism", "tags"):
        val = entry.get(key)
        if val:
            lines.append(f"- **{key}:** {val!r}" if isinstance(val, list) else f"- **{key}:** {val}")
    lines.append(f"- **registered_at:** {entry.get('registered_at', '?')}")
    if entry.get("updated_at"):
        lines.append(f"- **updated_at:** {entry['updated_at']}")
    lines.append("")

    lines.append("## Executable")
    lines.append(f"- **executable_path:** `{entry.get('executable_path', '?')}`")
    lines.append(f"- **output_format:** {entry.get('output_format', 'npz')}")
    if entry.get("source_url"):
        lines.append(f"- **source_url:** {entry['source_url']}")
    lines.append("")

    if entry.get("build_cmd"):
        lines.append("## Build")
        lines.append(f"- **build_cmd:** `{entry['build_cmd']}`")
        if entry.get("build_cwd"):
            lines.append(f"- **build_cwd:** `{entry['build_cwd']}`")
        if entry.get("build_timeout_s"):
            lines.append(f"- **build_timeout_s:** {entry['build_timeout_s']}")
        for key in ("build_partition", "build_constraint", "build_cpus_per_task",
                    "build_mem", "build_wall_time"):
            if entry.get(key):
                lines.append(f"- **{key}:** {entry[key]}")
        if entry.get("build_env"):
            pinned = " ".join(f"{k}={v}"
                              for k, v in sorted(entry["build_env"].items()))
            lines.append(f"- **build_env:** {pinned}")
        lines.append("")
        lines.append("Run by the server once per evaluation run, before any case is "
                     "measured, as argv (no shell). A build that fails ends the run "
                     "with no verdict. Build time is outside the measurement budget, "
                     "and is paid once per run whatever `repeat` is set to.")
        if entry.get("build_partition"):
            lines.append("")
            lines.append("On Slurm, the build is a job of its own on "
                         f"`{entry['build_partition']}`, and the measurement job runs "
                         "only after it succeeds.")
        lines.append("")

    if entry.get("input_description"):
        lines.append("## Input")
        lines.append(entry["input_description"])
        lines.append("")
    if entry.get("output_description"):
        lines.append("## Output")
        lines.append(entry["output_description"])
        lines.append("")

    lines.append("## Run Command Template")
    lines.append(f"```\n{entry.get('run_cmd_template', '(none)')}\n```")
    lines.append("")

    pft = entry.get("param_file_template", "") or ""
    if pft.strip():
        fmt = entry.get("param_file_format", "text")
        pfp = entry.get("param_file_path", "") or "(per-run)"
        lines.append(f"## Parameter File ({fmt}, path: {pfp})")
        excerpt = pft[:400] + ("..." if len(pft) > 400 else "")
        lines.append(f"```\n{excerpt}\n```")
        lines.append("")

    # Roofline ceilings
    peak_gf = entry.get("peak_gflops_per_s", 0)
    peak_bw = entry.get("peak_bandwidth_gbytes_per_s", 0)
    if peak_gf or peak_bw:
        lines.append("## Performance Ceilings")
        if peak_gf:
            lines.append(f"- **peak_gflops_per_s:** {peak_gf}")
        if peak_bw:
            lines.append(f"- **peak_bandwidth_gbytes_per_s:** {peak_bw}")
        lines.append("")

    if entry.get("notes"):
        lines.append("## Notes")
        lines.append(entry["notes"])
        lines.append("")

    examples = entry.get("usage_examples") or []
    if examples:
        lines.append("## Usage Examples")
        for ex in examples:
            label = ex.get("label", "Example")
            desc  = ex.get("description", "")
            ep    = ex.get("extra_params", "")
            po    = ex.get("param_overrides", {})
            lines.append(f"### {label}")
            if desc:
                lines.append(desc)
            if ep:
                lines.append(f"- extra_params: `{ep}`")
            if po:
                lines.append(f"- param_overrides: `{po}`")
            lines.append("")

    return "\n".join(lines)


# ── read-only ─────────────────────────────────────────────────────────────────

def list_proxies(st: Store) -> dict:
    reg, _reg_err = st.load_registry_or_err()
    if _reg_err:
        return err(_reg_err)
    hint = (f"proxy_get(op='proxy', name='{next(iter(reg))}') to inspect one."
            if reg else "proxy_manage(op='register', ...) to register a proxy.")
    return ok(with_next({"proxies": list(reg.values()), "count": len(reg)}, hint))


def inspect_proxy(st: Store, name: str) -> dict:
    """Full registration details + readme + last-5-runs summary."""
    reg, _reg_err = st.load_registry_or_err()
    if _reg_err:
        return err(_reg_err)
    if name not in reg:
        return err(f"Proxy '{name}' not found.",
                   hint="Call proxy_get(op='proxies') to see registered proxies.")
    entry = dict(reg[name])
    entry["available_placeholders"] = [
        "{executable}", "{output_file}", "{param_file}", "{extra_params}",
    ]
    entry["param_overrides_note"] = (
        "Additional placeholders in templates (e.g. {n}, {size}) are filled "
        "from param_overrides at run time."
    )
    readme_text = _proxy_readme(reg[name])

    recent_runs: list[dict] = []
    srd = st.proxy_runs_dir(name)
    if os.path.isdir(srd):
        tags = sorted(
            [d for d in os.listdir(srd) if d != "active" and os.path.isdir(os.path.join(srd, d))],
            reverse=True,
        )
        for tag in tags[:5]:
            run_dir = os.path.join(srd, tag)
            rs = run_state(run_dir)
            row: dict = {"run_id": f"{name}/{tag}", "state": rs["state"],
                         "elapsed_s": rs["elapsed_s"]}
            m = read_json(os.path.join(run_dir, "metrics.json"))
            if isinstance(m, dict):
                row["time_s"] = m.get("time_s")
                row["misfit"] = m.get("misfit")
                row["l2_rel"] = m.get("comparison_to_reference", {}).get("l2_rel")
            recent_runs.append(row)

    return ok(with_next(
        {"proxy": entry, "readme": readme_text, "recent_runs": recent_runs},
        f"proxy_exec(op='run', proxy_name='{name}', confirm=True) to run it."))


# ── mutations (confirm already checked by the dispatch tool) ──────────────────

def register(
    st: Store,
    name: str,
    executable_path: str,
    run_cmd_template: str,
    description: str = "",
    output_format: str = "npz",
    param_file_template: str = "",
    param_file_path: str = "",
    param_file_format: str = "text",
    metadata: dict | None = None,
) -> dict:
    if bad := check_name("name", name):
        return bad
    if output_format not in ("npz", "raw_float64", "none"):
        return err(f"Invalid output_format '{output_format}'.",
                   hint="Use: npz, raw_float64, or none.")
    if not run_cmd_template.strip():
        return err("run_cmd_template is required.")
    if param_file_format.lower() not in PARAM_EXT:
        return err(f"Invalid param_file_format '{param_file_format}'.",
                   hint="Use one of: " + ", ".join(PARAM_EXT) + ".")
    meta_err = _check_metadata(metadata)
    if meta_err:
        return err(meta_err)
    metadata, lifted = _lift(metadata)
    description = description or lifted.get("description", "")

    abs_exe = os.path.abspath(executable_path)
    # A compiled proxy that has never been built has no executable yet, and refusing
    # the registration would refuse the very build_cmd that would produce it. The
    # runner checks again after building, where the absence means something.
    declares_build = bool(metadata.get("build_cmd", "").strip())
    if not os.path.isfile(abs_exe) and not declares_build:
        return err(f"executable_path not found: {abs_exe}",
                   hint="Provide an absolute path to an existing file, or declare "
                        "metadata={'build_cmd': ...} if a build produces it.")

    # The one op that may bring the store into existence: registering a proxy is what
    # creates <workspace>/proxy_bench/. Reads (proxy_get) and the other mutations take
    # the lock without create, so none of them leaves a directory behind on a project
    # that has no proxy registered.
    with st.registry_lock(create=True):
        reg, _reg_err = st.load_registry_or_err()
        if _reg_err:
            return err(_reg_err)
        entry = {
            "name":                name,
            "executable_path":     abs_exe,
            "run_cmd_template":    run_cmd_template,
            "output_format":       output_format,
            "description":         description,
            "param_file_template": param_file_template,
            "param_file_path":     param_file_path,
            "param_file_format":   param_file_format,
            **{k: (list(v) if isinstance(v, list) else v) for k, v in _METADATA_DEFAULTS.items()},
            **metadata,
            "registered_at":       datetime.now(timezone.utc).isoformat(),
        }
        reg[name] = entry
        st.save_registry(reg)
    payload: dict = {"registered": entry}
    if not os.path.isfile(abs_exe):
        payload["executable_not_yet_built"] = abs_exe
        payload["note"] = (
            "The executable does not exist yet; the declared build_cmd is expected to "
            "produce it. Seal the reference after a build, not before: a reference is "
            "immutable, so one sealed from a stale or missing binary is wrong for good.")
    return ok(with_next(
        payload,
        f"proxy_exec(op='reference', proxy_name='{name}', reference_name='"
        f"{name}_ref', confirm=True) to seal a reference for comparisons."))


def update(
    st: Store,
    name: str,
    executable_path: str = "",
    run_cmd_template: str = "",
    description: str = "",
    output_format: str = "",
    param_file_template: str = "",
    param_file_path: str = "",
    param_file_format: str = "",
    metadata: dict | None = None,
) -> dict:
    meta_err = _check_metadata(metadata)
    if meta_err:
        return err(meta_err)
    metadata, lifted = _lift(metadata)
    description = description or lifted.get("description", "")
    with st.registry_lock():
        reg, _reg_err = st.load_registry_or_err()
        if _reg_err:
            return err(_reg_err)
        if name not in reg:
            return err(f"Proxy '{name}' not found.",
                       hint="Call proxy_get(op='proxies') to see registered proxies.")
        entry = reg[name]
        if executable_path:
            abs_exe = os.path.abspath(executable_path)
            declares_build = bool(
                str(metadata.get("build_cmd",
                                         entry.get("build_cmd", "")) or "").strip())
            if not os.path.isfile(abs_exe) and not declares_build:
                return err(f"executable_path not found: {abs_exe}")
            entry["executable_path"] = abs_exe
        if run_cmd_template:
            entry["run_cmd_template"] = run_cmd_template
        if description:
            entry["description"] = description
        if output_format:
            if output_format not in ("npz", "raw_float64", "none"):
                return err(f"Invalid output_format '{output_format}'.")
            entry["output_format"] = output_format
        if param_file_template:
            entry["param_file_template"] = param_file_template
        if param_file_path != "":
            entry["param_file_path"] = param_file_path
        if param_file_format:
            if param_file_format.lower() not in PARAM_EXT:
                return err(f"Invalid param_file_format '{param_file_format}'.")
            entry["param_file_format"] = param_file_format
        for key, value in metadata.items():
            entry[key] = value
        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        reg[name] = entry
        st.save_registry(reg)
    return ok(with_next({"updated": entry},
                         f"proxy_get(op='proxy', name='{name}') to review the entry."))


def unregister(st: Store, name: str) -> dict:
    with st.registry_lock():
        reg, _reg_err = st.load_registry_or_err()
        if _reg_err:
            return err(_reg_err)
        if name not in reg:
            return err(f"Proxy '{name}' not found in registry.")
        removed = reg.pop(name)
        st.save_registry(reg)
    return ok(with_next(
        {"unregistered": removed,
         "note": "Run history, optimisation state and snapshots for this proxy are "
                 "PRESERVED. proxy_manage(op='clean', name=..., confirm=True) removes "
                 "them."},
        "proxy_get(op='proxies') to see what remains registered."))


def _other_proxies_with_state(st: Store, name: str) -> list[str]:
    """Other proxies that still have runs or a session on disk (after this one's removal)."""
    found: set[str] = set()
    for directory in (st.runs_dir(), st.opt_runs_dir()):
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        for entry in entries:
            if entry != name and os.path.isdir(os.path.join(directory, entry)):
                found.add(entry)
    return sorted(found)


def clean(st: Store, name: str) -> dict:
    """Delete a proxy's runs, optimization state and snapshots; return what survived.

    References and suites are shared, so they stay, and the reply names them.
    """
    removed: list[str] = []
    kept_refs: list[str] = []
    kept_suites: list[str] = []
    kept_snapshots = ""
    # A merge's suite and its per-source entries are its own: they go with it.
    merge_state = read_json(st.merge_file(name), {}) or {}
    # The optimisation graph outlives the state it was drawn from: frozen first, or nothing goes.
    try:
        frozen = code_map_session.freeze(st, name, "cleaned")
    except Exception as exc:
        return err(f"Could not keep {name}'s optimisation graph, so nothing was removed: {exc}",
                   hint=f"Check that {st.history_dir()} is writable, then clean again.")
    for path, label in (
        (os.path.join(st.runs_dir(), name), "runs"),
        (os.path.join(st.opt_runs_dir(), name), "optimisation state"),
    ):
        if os.path.isdir(path):
            try:
                shutil.rmtree(path)
                removed.append(label)
            except OSError as exc:
                return err(f"Could not remove {label}: {exc}")

    # The snapshot repository is shared by every proxy, so it is never removed for one.
    snapshot_paths = [os.path.join(st.dir, "opt.git"),
                      os.path.join(st.dir, "tree_snapshots")]
    others = _other_proxies_with_state(st, name)
    if others:
        if any(os.path.isdir(p) for p in snapshot_paths):
            kept_snapshots = ", ".join(others)
    else:
        for path in snapshot_paths:
            if os.path.isdir(path):
                try:
                    shutil.rmtree(path)
                    if "tree snapshots" not in removed:
                        removed.append("tree snapshots")
                except OSError:
                    pass


    owned = [e for e in merge_state.get("entries") or [] if e]
    if owned:
        with st.registry_lock(create=True):
            reg = st.load_registry() or {}
            for e in owned:
                reg.pop(e, None)
            st.save_registry(reg)
        removed.append("its per-source entries " + ", ".join(owned))
    if merge_state.get("suite"):
        try:
            os.remove(st.suite_path(merge_state["suite"]))
            removed.append(f"its suite {merge_state['suite']}")
        except OSError:
            pass

    for d, sink in ((st.refs_dir(), kept_refs), (st.suites_dir(), kept_suites)):
        try:
            sink.extend(sorted(os.listdir(d)))
        except OSError:
            pass

    still_registered = False
    reg, _e = st.load_registry_or_err()
    if not _e:
        still_registered = name in (reg or {})

    kept: list[str] = []
    if frozen:
        kept.append(f"its optimisation graph, as the code map draws it ({frozen}) — "
                    f"{st.history_dir()}, still shown on the map")
    if still_registered:
        kept.append(f"the registry entry — proxy_manage(op='unregister', name='{name}', "
                    "confirm=True)")
    if kept_refs:
        kept.append("sealed references " + ", ".join(kept_refs)
                    + " — shared with suites; remove by hand from " + st.refs_dir())
    if kept_suites:
        kept.append("benchmark suites " + ", ".join(kept_suites)
                    + " — proxy_manage(op='suite_delete', name=..., confirm=True)")
    if kept_snapshots:
        kept.append(f"tree snapshots — one store shared with {kept_snapshots}, whose "
                    f"reset_to_best still needs it; removing it here would break their "
                    f"rollback. It goes when the last proxy with state is cleaned, or by "
                    f"hand from {st.dir}")

    st.publish_seal(name)
    return ok(with_next({
        "cleaned":  name,
        "removed":  removed or ["nothing — no state was found"],
        "kept":     kept or ["nothing"],
        "note": ("Everything else about this proxy is gone. " if not kept else
                 "What is listed under 'kept' still exists and will be found again by a "
                 "new session. "),
    }, "proxy_get(op='proxies') to see what remains registered."))
