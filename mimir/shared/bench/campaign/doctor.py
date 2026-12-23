"""What a setup checks before it measures: the paths, the store, the nodes, the GPUs, the
budget, the machine and the commands."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess

from ...cluster import cpu_facts, shared_roots, site
from ...cluster.cpu_facts import execution_context, gpus_allocated
from .. import cluster, config as config_mod, runner
from ..config import BenchConfig
from ..errors import BenchError
from ..profiling.gpu import COUNTERS, TRACERS
from ..store import BenchStore
from ..workspace import Workspace
from .records import command_values


def _gpus_here() -> int | None:
    """The GPUs a local target may use: the allocation's when it states them, else the machine's."""
    stated = gpus_allocated(os.environ)
    if stated is not None:
        return stated
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return sum(1 for line in out.stdout.splitlines() if line.startswith("GPU "))


def _node_profilers(cfg: BenchConfig) -> dict | str:
    """What ``lab_profile`` will find on the target's nodes, as a probe saw them."""
    host = cluster.host_of(cfg)
    seen = shared_roots.profilers_of(site.name_of(host), cfg.target.partition)
    if not seen:
        return (f"no probe looked for profilers on {cfg.target.partition}'s nodes: "
                f"cluster_probe_node(partition={cfg.target.partition!r}) says which lab_profile will have")
    gpu = {name for names in [*TRACERS.values(), *COUNTERS.values()] for name in names}
    wanted = {name: row for name, row in seen.items() if cfg.target.gpus or name not in gpu}
    return {"work": [name for name, row in wanted.items() if "path" in row],
            "lack": {name: row["lacks"] for name, row in wanted.items() if "path" not in row}}


def _memory_unseen(ws: Workspace, cfg: BenchConfig) -> str:
    """Why a peak memory the bench judges on is not one its nodes measure; "" when they do."""
    asked = {cfg.goal.metric, *(o["metric"] for o in cfg.goal.also), *(cfg.check.metrics if cfg.check else {})}
    if "peak_rss_total_mb" in asked:
        return "peak_rss_total_mb is measured on this machine only: have the code print its memory, and name that metric"
    if "peak_rss_mb" in asked and cluster.launches_elsewhere(ws, cfg):
        return ("run.cmd starts the program through a launcher (srun, mpirun), and the peak memory seen would be the "
                "launcher's: have the code print its own, and name that metric")
    return ""


def doctor(store: BenchStore, ws: Workspace, cfg: BenchConfig) -> dict:
    """``{"ok", "checks": [{"check", "ok", "detail"}]}``, in order: the paths, the store,
    the nodes' view of both (else a login node refused), the GPUs, the budget, the machine,
    the commands found here."""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: object) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    problems = config_mod.check_workspace(cfg, ws)
    add("paths", not problems, problems or f"{len(ws.expand(list(cfg.code_paths)))} files under code.paths")
    try:
        os.makedirs(store.bench(cfg.name), exist_ok=True)
        probe = os.path.join(store.bench(cfg.name), ".doctor")
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
        where = store.bench(cfg.name)
        add("store", True, {"dir": where, "free_bytes": shutil.disk_usage(where).free})
    except OSError as exc:
        add("store", False, f"{store.bench(cfg.name)} is not writable: {exc}")
    if cfg.check is not None and cfg.check.references:
        source = runner.references_dir(ws, cfg)
        without = [c.name for c in runner.cases_of(cfg)
                   if not runner.field_files(os.path.join(source, c.name), cfg.check.raw)]
        add("references", not without, f"{source} holds no field file (.npy, .npz, or one check.raw types) under "
            f"{', '.join(n + '/' for n in without)}" if without else source)
    if cfg.target.local:
        add("nodes", True, "local target: the store and the workspace are this machine's")
        on_login = execution_context().get("context") == "login"
        add("login", not on_login or cfg.target.on_login,
            "this is a cluster's login node: a trial timed here times a machine other users share. Give [target] "
            "a scheduler to measure on the nodes, or on_login = true to time this machine anyway"
            if on_login and not cfg.target.on_login else "not a login node" if not on_login else "timed here, as asked")
        if cfg.target.gpus:
            found = _gpus_here()
            add("gpus", found is not None and found >= cfg.target.gpus,
                {"asked": cfg.target.gpus, "seen": found,
                 **({"cause": "no GPU is given to this process (CUDA_VISIBLE_DEVICES, the job's allocation) "
                              "or none is on this machine (nvidia-smi -L)"} if not found else {})})
    else:
        try:
            host = cluster.host_of(cfg)
            refused, hint, notice = shared_roots.submission_check(
                site.name_of(host), [cfg.target.partition], [ws.root, store.bench(cfg.name)])
            unchecked = [p for p in (ws.root, store.bench(cfg.name))
                         if shared_roots.node_view(site.name_of(host), cfg.target.partition, p) is None]
            if host and unchecked and not refused:
                notice = (f"no probe has checked {', '.join(unchecked)} from the nodes of {cfg.target.partition} "
                          f"on {host}: a job that cannot write there ends with no log after its wait in the "
                          f"queue. cluster_probe_node(partition={cfg.target.partition!r}, scheduler={host!r}, "
                          "log_dir=<a directory they write to>) checks them; store_dir moves the bench.")
            add("nodes", not refused, {"cause": refused, "hint": hint} if refused else
                notice or f"no probe found {cfg.target.partition}'s nodes lacking the workspace or the store")
        except BenchError as exc:
            add("nodes", False, {"cause": exc.cause, "hint": exc.hint} if exc.hint else exc.cause)
        if cfg.target.gpus:
            add("gpus", True, f"{cfg.target.gpus} GPU(s) checked at the start of every job, before any work")
        on = cfg.target.build_on
        builds_on = cfg.target.partition if on == "node" else on.split(":", 1)[1] if on.startswith("partition:") else ""
        if builds_on and cfg.build is not None:
            with contextlib.suppress(BenchError):
                seen = shared_roots.build_check(site.name_of(cluster.host_of(cfg)), builds_on)
                if seen.get("headers_missing"):
                    # The nodes were a minimal image with no glibc headers, and
                    # the build died there after its wait in the queue.
                    add("build", False, {
                        "cause": f"a probe found that {builds_on}'s nodes cannot compile: {seen.get('error', '')}",
                        "hint": "Build where the same architecture can: build_on = 'partition:<one that can>', "
                                "or build on the cluster's login host before the trial (over ssh, a step of "
                                "its own) and let the job only run."})
        if unseen := _memory_unseen(ws, cfg):
            add("memory", False, unseen)
        with contextlib.suppress(BenchError):
            add("profilers", True, _node_profilers(cfg))
        add("budget", cfg.budget.max_trials is not None or cfg.budget.max_node_hours is not None,
            {"max_trials": cfg.budget.max_trials, "max_node_hours": cfg.budget.max_node_hours}
            if cfg.budget.max_trials is not None or cfg.budget.max_node_hours is not None
            else "a scheduler target spends cluster hours: give [budget] max_trials or max_node_hours")
    machine = cpu_facts.local_machine()
    add("machine", True, {k: machine.get(k) for k in ("host", "arch", "cpu_model", "machine_signature")})
    missing = commands_missing(ws, cfg)
    add("commands", not missing, missing or "found")
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


# Programs whose first operand is the file they run: that file must be there as well.
_INTERPRETERS = re.compile(r"(python[0-9.]*|sh|bash|dash|zsh|ksh|perl|ruby|node|Rscript|julia)")
# Their options that run code given on the command line, or a module, instead of a file.
_INLINE = frozenset({"-c", "-m", "-e", "-E", "--eval", "-p"})


def commands_missing(ws: Workspace, cfg: BenchConfig) -> list[str]:
    """What the build and run commands name that is not here: the program (the run's only
    when nothing builds it first), and the file an interpreter is given to run, which no
    build makes."""
    missing = []
    built_there = cfg.build is not None or not cfg.target.local
    for label, cmd, program in (("build.cmd", cfg.build.cmd if cfg.build and cfg.target.build_on == "login" else "", True),
                                ("run.cmd", cfg.run.cmd, not built_there)):
        if not cmd:
            continue
        try:
            argv = runner.render(cmd, command_values(ws, cfg))
        except BenchError as exc:
            missing.append(f"{label}: {exc}")
            continue
        if program and not _found(ws, argv[0], on_path=True):
            missing.append(f"{label}: {argv[0]} is neither on the PATH nor in the workspace")
        if _INTERPRETERS.fullmatch(os.path.basename(argv[0])):
            script = next((a for a in argv[1:] if not a.startswith("-") or a in _INLINE), "")
            # An option's value ("-X dev") is no file: only a path or a name with an extension is.
            looks_like_file = "/" in script or "." in os.path.basename(script)
            if script not in _INLINE and looks_like_file and not _found(ws, script):
                missing.append(f"{label}: {script}, which {os.path.basename(argv[0])} runs, is not there")
    return missing


def _found(ws: Workspace, path: str, on_path: bool = False) -> bool:
    return bool(on_path and shutil.which(path)) or os.path.isfile(path if os.path.isabs(path) else ws.path(path))
