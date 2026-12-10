"""The measures of an optimization session (``proxy_eval``): prepare a run, launch it,
wait for it within the call's budget, stop it. The runner is ``_proxy_runner``."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime, timezone

from ....shared.cluster.cpu_facts import execution_context, local_machine
from ....shared.launcher import launch_argv
from . import with_next, err, ok
from .._lib.procs import (
    run_log_path,
    run_state,
    new_run_dir,
    write_run_config,
    launch_detached,
    cancel_run,
    opt_active_run_dir,
    update_opt_active_link,
)
from .._lib.ratchet_store import bounded_references, reference_elsewhere
from ....shared.bench.ratchet import effective_repeat
from ....shared import run_channel
from .._lib import measurement, tree_snapshot
from ....shared.atomic import write_json
from . import eval_ceiling, requests_ops
from .eval_common import (
    NEXT_DETACHED,
    NEXT_RUN,
    NEXT_STATUS,
    eval_background_descriptor,
    said_of_reference_elsewhere,
)
from .eval_observe import results
from .._lib.store import Store


OPT_RUNNER = "mimir.servers.proxy._proxy_runner"


# A run that has reached one of these has nothing left to wait for.
_TERMINAL_STATES = ("done", "crashed")


# How often the wait re-reads the run dir. The run writes metrics.json once, at the
# end, so polling faster buys nothing and only spins the server.
_RUN_POLL_S = 2.0


# Which run channel a waiting op='run' publishes under. The channel is the blocking
# tool's own registered name, so the client can address it off the tool row it is
# diverting without either end spelling the other's name out.
_DIVERT_CHANNEL = "proxy_eval"


# How long op='run' waits before handing the run to the watcher: under the client's cap
# on tool calls (TOOL_CALL_TIMEOUT_MAX_SECS, 1200 s), with room to settle and read results.
RUN_WAIT_BUDGET_S = 1100.0


def prepare_run(
    st: Store,
    proxy_name: str,
    axis: str = "",
    profile: bool = False,
    beyond_ceiling: str = "",
) -> tuple[dict, dict | None, str]:
    """The shared preamble of local and Slurm eval runs: ``(cfg, err, run_dir)``.

    On failure only *err* is set. An edit whose ceiling is under the margin is refused unless
    *beyond_ceiling* says what it changes past the profile.
    """
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return {}, err("No optimization session found.",
                         hint="Call proxy_eval(op='init', ...) first."), ""

    name           = cfg.get("proxy_name", "")
    benchmark_name = cfg.get("benchmark_name", "")
    if not name or not benchmark_name:
        return {}, err("proxy_name and benchmark_name must be set.",
                         hint="Call proxy_eval(op='init', ...) first."), ""

    active = opt_active_run_dir(st, name)
    if active:
        rs = run_state(active)
        if rs["state"] in ("running", "pending"):
            pid = rs.get("pid")
            jid = rs.get("slurm_job_id")
            tag = f"slurm_job_id={jid}" if jid else f"pid={pid}"
            return {}, err(f"An optimization run is already active ({tag}).",
                             hint="Use proxy_eval(op='stop', confirm=True) first."), ""

    # The first run must measure the UNTOUCHED code. Checked here, before the run is
    # spent, rather than at settle time: a run that cannot be compared to anything is
    # not worth waiting for, and "restore and run" is an instruction the caller can act
    # on immediately. Without it the first *feasible* run became the best, so a session
    # whose first run was already an edit had no baseline at all and every later number
    # was an assertion rather than a comparison.
    paths = list(cfg.get("optimize_paths") or [])
    if paths and not cfg.get("baseline_run_id"):
        current = tree_snapshot.fingerprint(st.real_root(), paths)
        if current != cfg.get("baseline_fingerprint", current):
            return {}, err(
                "No baseline run on record, and the tracked files have already been "
                "edited — this run would have nothing to be compared against.",
                hint="Restore the original with proxy_eval(op='reset', confirm=True), "
                     "run once to measure it, then optimize from there. When the original "
                     "itself cannot run, fix it and proxy_eval(op='rebaseline', confirm=True)."), ""

    # The baseline pinned what measures the code; a run measured otherwise compares nothing.
    measured = measurement.fingerprint(st, cfg)
    if cfg.get("baseline_run_id"):
        if cfg.get("measurement") is None:  # a session from before the pin: pinned from here
            cfg["measurement"] = measured
            st.save_opt_config(cfg)
        elif moved := measurement.changed(cfg["measurement"], measured):
            return {}, err(
                f"Since the baseline, {', '.join(moved)} changed: a run now would measure "
                "differently, and its verdict would credit the code with what the measurement did.",
                hint="Put it back as it was, or, if the new one is right, "
                     "proxy_eval(op='rebaseline', confirm=True): the runs so far are archived and "
                     "the next run measures the baseline again."), ""

    # Freeze what is about to run. The accepted state must be the code that PRODUCED
    # the run, not whatever the files hold when it settles — the agent may edit while a
    # run is in flight, and an accepted "best" that never ran would poison every later
    # comparison. Recorded as a tree snapshot, so a multi-file edit is captured whole.
    launch_id = ""
    if paths:
        try:
            launch_id = tree_snapshot.snapshot(st.opt_git_dir(), st.real_root(), paths, f"launch: {name}")
        except tree_snapshot.SnapshotError as exc:
            return {}, err(f"Could not snapshot the files this run measures: {exc}",
                           hint="Without it the run could not be kept or restored. Check that "
                                "optimize_paths are readable and the proxy store is writable."), ""
    ceiling: dict = {}
    if launch_id and cfg.get("baseline_run_id"):
        ceiling = eval_ceiling.of_tree(st, cfg, launch_id)
        refused = None if beyond_ceiling.strip() else eval_ceiling.refusal(cfg, ceiling)
        if refused:
            return {}, refused, ""

    run_dir = new_run_dir(st.opt_session_runs_dir(name))
    write_run_config(run_dir, {
        "proxy_name":        name,
        "benchmark_name":    benchmark_name,
        "requirements":      cfg.get("requirements", []),
        "python_executable": cfg.get("python_executable", ""),
        "deadline_s":        (cfg.get("max_hours") or 24.0) * 3600,
        "convergence":       cfg.get("convergence") or {},
        "measurement":       measured,
        "primary_metric":    cfg.get("primary_metric", "time_s"),
        "repeat":            effective_repeat(cfg),
        # What this run is trying, in the caller's words. Recorded with the run rather
        # than derived at settle time: by then the edit is measured and nothing on disk
        # says what it was for. It is the only field of the ledger the machine cannot
        # supply, and without it a session's runs are a list of numbers with no account
        # of which ideas produced them.
        "axis":              (axis or "").strip()[:80],
        # Profiled after its verdict even if it is not kept (the baseline and kept runs
        # always are): where its time went, by workspace file.
        "profile":           bool(profile),
        "started_at":        datetime.now(timezone.utc).isoformat(),
        # The most its edit could gain by the best run's profile, and what it changes
        # past it when the caller said: the verdict says when the gain beat the ceiling.
        **({"ceiling": ceiling["ceiling"]} if ceiling.get("ceiling") is not None else {}),
        **({"beyond_ceiling": beyond_ceiling.strip()[:200]} if beyond_ceiling.strip() else {}),
    })
    if launch_id:
        write_json(os.path.join(run_dir, "tree_at_launch.json"), {
            "snapshot_id": launch_id,
            "paths":       paths,
            "fingerprint": tree_snapshot.fingerprint(st.real_root(), paths),
            "is_baseline": launch_id == cfg.get("baseline_id", ""),
        }, indent=2)
    return cfg, None, run_dir


def run(st: Store, proxy_name: str = "", background: bool = False, axis: str = "", profile: bool = False,
        on_login: bool = False, beyond_ceiling: str = "") -> dict:
    """Launch an optimization run without waiting; *axis* names the idea it tries (ledger).

    ``background=True`` attaches a ``background_job`` descriptor. On a cluster's login node
    it is refused unless *on_login*: what it would time is a shared machine.
    """
    if not on_login and execution_context().get("context") == "login":
        return err(
            "This is a cluster's login node: a run measured here times a machine other users "
            "share, and not the one the code will run on.",
            hint="Measure on a compute node: proxy_cluster(op='eval', ...) submits the run "
                 "there. proxy_eval(op='run', on_login=True) measures here anyway, for a "
                 "check that is not about speed.")
    # Here the run's machine is this one, so a reference sealed elsewhere is said before the
    # run is spent; a submitted run is held back when it settles.
    session = st.load_opt_config(proxy_name) or {}
    bounded = bounded_references(st, session)
    found = reference_elsewhere(st, session, local_machine(), bounded) if bounded else None
    if found is not None:
        meaning, step = said_of_reference_elsewhere({**found, "proxy": session.get("proxy_name")},
                                                    before_run=True)
        return err(meaning, hint=step)
    cfg, error, run_dir = prepare_run(st, proxy_name, axis, profile, beyond_ceiling)
    if error:
        return error
    name       = cfg["proxy_name"]
    log_file   = run_log_path(run_dir)
    python_exe = cfg.get("python_executable") or sys.executable

    pid = launch_detached(
        [python_exe, *launch_argv(OPT_RUNNER, "--run-dir", run_dir, *st.argv())], run_dir, log_file=log_file,
        cwd=st.root,
    )
    update_opt_active_link(st, name, run_dir)

    payload = {
        "run_dir":        run_dir,
        "pid":            pid,
        "log":            log_file,
        "proxy_name":     name,
        "benchmark_name": cfg["benchmark_name"],
        "note": "Optimization run started in background.",
    }
    if background:
        payload["background_job"] = eval_background_descriptor(st, name, run_dir)
        # States what was started; whether a watcher is on it is the client's to say.
        payload["note"] = "Optimization run detached; this call returns before it ends."
        return ok(with_next(payload, NEXT_DETACHED))
    return ok(with_next(payload, NEXT_STATUS))


async def await_terminal_state(
    run_dir: str, wait_s: float, channel: str = "", job_key: str = "",
    pid: int = 0, state_fn=None, label: str = "optimization run",
) -> tuple[str | None, str]:
    """Poll *run_dir* until it ends: ``(state, "")``, or ``(None, "budget" | "diverted")``.

    Async, so the server keeps answering; it owns the run channel meanwhile (phase out,
    divert requests in).
    """
    deadline = time.monotonic() + max(0.0, wait_s)
    if channel:
        # The launcher's pid, passed in rather than read back: the caller has just
        # started the process, and an extra state read here would be one more poll of
        # the run dir for a fact already in hand.
        run_channel.publish(channel, job_key, pid,
                            f"{label} {os.path.basename(run_dir)}",
                            run_dir, wait_s)
    try:
        while True:
            # One read serves both the terminal test and the phase: `run_state`
            # already folds in what the run says it is doing.
            st = (state_fn or run_state)(run_dir)
            state = st["state"]
            if state in _TERMINAL_STATES:
                return state, ""
            if channel:
                phase = st.get("phase") or ""
                if state == "pending" and st.get("slurm_job_id"):
                    # Queued, not started. Only this loop is in a position to say so:
                    # the runner that writes the phase file has not begun.
                    phase = f"queued (slurm {st['slurm_job_id']})"
                run_channel.update(channel, job_key, phase=phase,
                                   percent=st.get("percent"))
                if run_channel.requested(channel, job_key):
                    return None, "diverted"
            if time.monotonic() >= deadline:
                return None, "budget"
            await asyncio.sleep(_RUN_POLL_S)
    finally:
        if channel:
            run_channel.clear(channel, job_key)


async def run_awaited(
    st: Store,
    proxy_name: str = "", background: bool = False,
    wait_s: float = RUN_WAIT_BUDGET_S, axis: str = "", profile: bool = False,
    on_login: bool = False, beyond_ceiling: str = "",
) -> dict:
    """Launch a run and wait for its verdict (op='run'): the results inline.

    ``background=True``, or a run outlasting *wait_s*, detaches it to the client watcher.
    """
    launched = run(st, proxy_name, background=background, axis=axis, profile=profile,
                   on_login=on_login, beyond_ceiling=beyond_ceiling)
    if background or launched.get("status") != "ok":
        return launched

    run_dir = launched.get("run_dir", "")
    name    = launched.get("proxy_name", "")
    state, reason = await await_terminal_state(
        run_dir, wait_s, _DIVERT_CHANNEL, os.path.basename(run_dir),
        launched.get("pid") or 0)

    if state is None:
        # Still running. Detaching beats letting the tool call time out: a timeout
        # would abandon a run that is alive and doing the work asked of it. The user
        # asking for it and the budget running out reach the same place by design —
        # one detached run, one watcher, one resume — so only the note differs.
        detached = {k: v for k, v in launched.items() if k not in ("status", "next_step")}
        detached["note"] = (
            "The user moved this run to the background while it was still going. It "
            "was not killed and it did not fail: it continues, and you are resumed "
            "with its results when it ends."
            if reason == "diverted" else
            f"Still running after {int(wait_s)}s — handed to the background watcher."
        )
        detached["background_job"] = eval_background_descriptor(st, name, run_dir)
        return ok(with_next(detached, NEXT_DETACHED))

    settled = results(st, name)
    settled.update(requests_ops.untagged_hint(st, name, axis, os.path.basename(run_dir)))
    # Keep the launch identity on the answer: which run this was, and where its log
    # is, are what a crash diagnosis needs and `results` does not carry.
    for key in ("pid", "log", "benchmark_name"):
        settled.setdefault(key, launched.get(key))
    settled.setdefault("run_dir", run_dir)
    return settled


def stop(st: Store, proxy_name: str = "") -> dict:
    resolved = proxy_name
    if not resolved:
        return err("Name the proxy: proxy_name=<it>.")
    run_dir = opt_active_run_dir(st, resolved)
    if not run_dir:
        return err("No active optimization run found.")

    result = cancel_run(run_dir)
    if "error" in result:
        return err(result["error"])
    return ok(with_next({"run_dir": run_dir, **result}, NEXT_RUN + " to start a new run"))
