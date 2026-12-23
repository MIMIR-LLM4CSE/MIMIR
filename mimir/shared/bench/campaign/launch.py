"""Where a trial runs: measured here, or submitted to a scheduler and read back once it ended."""

from __future__ import annotations

from ... import jobs
from .. import cluster, measure, replies, runner
from ..errors import BenchError
from ..ratchet import effective_repeat
from .records import Bench, now_utc
from .trial import DRAW_TIMEOUT_S, run_trial


def _watcher(b: Bench, number: int) -> dict:
    """The handle the client polls for a trial on a scheduler: ``bench_status(what='trial')``
    until it settles, ``bench_decide(action='stop')`` to cancel it."""
    status = jobs.op("bench_status", name=b.name, what="trial", trial=number, campaign=b.active())
    return jobs.descriptor(server="bench", kind="bench-trial", job_key=f"bench-{b.name}-{b.active()}-{number}",
                           run_dir=b.trial_dir(number), status_op=status, summary_op=status,
                           cancel_op=jobs.op("bench_decide", name=b.name, action="stop"))


def no_profile_running(b: Bench) -> None:
    """Refuse what would build beside a profile's job: both build the same tree."""
    held = b.profiling() or {}
    if held.get("state") == "running" and cluster.state(held["jobs"]) == "running":
        raise BenchError(f"a profile of {b.name} is running on the nodes, and builds the same files",
                         hint=f"lab_profile(name={b.name!r}, job={held['key']!r}) reads it once its job ends; "
                              "with cancel=true it is cancelled.")


def start_trial(b: Bench, number: int, reference_dir: str) -> dict:
    """Trial *number* measured here (its record), or submitted (``outcome`` pending, its jobs)."""
    if b.cfg.target.local:
        return run_trial(b, number)
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": now_utc()}
    if b.cfg.build is not None and b.cfg.target.build_on == "login":
        built = runner.build(b.ws, b.cfg, tdir)
        record["build"] = {k: built.get(k) for k in ("status", "duration_s", "returncode", "error", "log") if k in built}
        if built["status"] not in ("ok", "skipped"):
            return {**record, "outcome": "build_failed", "cause": built.get("error") or built["status"]}
    draws = effective_repeat(b.cfg.run.repeat, b.cfg.goal.metric)
    if number == 0 and draws > 1:
        reference_dir = runner.first_draw_dir(tdir)
    submitted = cluster.start(b.ws, b.cfg, tdir, reference_dir, draws, DRAW_TIMEOUT_S, _watcher(b, number),
                              keep_first=number == 0)
    return {**record, "outcome": "pending", "jobs": submitted, "draws_asked": draws}


def collected(b: Bench, pending: dict) -> dict:
    """A submitted trial's record once its jobs ended, shaped as one measured here."""
    got = cluster.collect(b.ws, b.cfg, b.trial_dir(pending["trial"]), pending["jobs"], pending["draws_asked"],
                          bench_dir=b.dir())
    record = {**pending, **got, **({"build": pending["build"]} if pending.get("build") else {})}
    if got["outcome"] == "ran":
        values, series = measure.reduce(got["cases"])
        record.update(values=values, draws=series, outcome="measured")
    return record


def pending_answer(b: Bench, record: dict, *, why: str) -> dict:
    job = record["jobs"][-1]
    return replies.success({"bench": b.name, "trial": record["trial"], "state": "running",
                            "jobs": [{k: j[k] for k in ("id", "plan", "log")} for j in record["jobs"]],
                            jobs.LAUNCHED: _watcher(b, record["trial"]),
                            **({"node_view": job["node_view"]} if job.get("node_view") else {})},
                           warnings=["leave code.paths as it is until the trial settles: the job builds or "
                                     "runs the files as they are when it starts"],
                           why=why)


def machine_said(machine: dict, same: bool) -> dict:
    gpus = machine.get("gpus_allocated")
    return {"host": machine.get("host"), **({"gpus_allocated": gpus} if gpus is not None else {}),
            **({"clock": machine["power"]} if machine.get("power") else {}), "same_as_baseline": same}


def gpus_said(machine: dict) -> str:
    gpus = machine.get("gpus_allocated")
    return f"{gpus} GPU" if gpus is not None else "GPUs not stated"


def gpu_warning(b: Bench, machine: dict) -> str:
    """Said when [target] asks GPUs and nothing on the node stated the job held them."""
    if b.cfg.target.local or not b.cfg.target.gpus or machine.get("gpus_allocated") is not None:
        return ""
    return (f"the job's GPUs are not verified: {b.cfg.target.gpus} asked, the node shows {len(machine.get('gpus') or [])}, "
            "and the scheduler states none for the job. Check in the run's log that the code ran on a GPU")
