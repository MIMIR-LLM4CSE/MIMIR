"""A bench's profile: where the time goes in the code on disk, its first case run once under
the profilers that fit (``profiling``), here or as a job on the nodes its trials run on, and
kept beside the bench with what it is of. It measures nothing and moves no verdict."""

from __future__ import annotations

import json
import os
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from .. import jobs
from ..atomic import read_json, write_json
from . import campaign, cluster, measure_queue, profiling, replies, runner, snapshots
from .campaign import Bench
from .errors import BenchError
from .profiling import lines, on_node
from .store import BenchStore
from .workspace import Workspace

# What a profile taken on a scheduler's nodes shows; the other levels take runs of this machine.
NODE_LEVELS = (*profiling.SAMPLED, "counters", "kernel")


def profile(store: BenchStore, name: str, level: str | list[str] = "file", focus: str = "", tool: str = "",
            job: str = "", cancel: bool = False) -> dict:
    """Profile the code as it stands, its first case run once under the profiler each
    *level* needs, never measured: the trial whose files are on disk names it. Where the
    trials run on a scheduler's nodes it is a job: submitted, then read by its key *job*,
    which launches nothing (or stops it, with *cancel*)."""
    b = Bench.open(store, name)
    if job:
        return _profile_job(b, job, cancel)
    levels = list(dict.fromkeys([level] if isinstance(level, str) else level))
    unknown = [lv for lv in levels if lv not in profiling.LEVELS]
    if unknown or not levels:
        raise BenchError(f"unknown profile level {unknown or levels!r}", hint=f"One or more of: {', '.join(profiling.LEVELS)}.")
    if tool and tool not in profiling.cpu.TOOLS:
        raise BenchError(f"unknown profiler {tool!r}", hint=f"One of: {', '.join(profiling.cpu.TOOLS)}.")
    if (b.campaign() or {}).get("pending") is not None:
        raise BenchError("a trial is running; a profile beside it would skew its timing",
                         hint="Wait for it to settle, then profile.")
    aim = _aim(b, levels, focus, tool)
    if not b.cfg.target.local:
        return _profile_on_nodes(b, aim)
    built = lines.build(b.ws, b.cfg, aim.out, b.lab(), aim.argv, aim.rels)
    if built["status"] not in ("ok", "skipped"):
        raise BenchError(f"the build failed: {built.get('error') or built['status']}", hint="bench_try reports the build's log.")
    for lv in levels:
        if take := profiling.lacks(profiling.kept(aim.out, aim.stamp), lv, tool):
            with measure_queue.measuring(f"bench {name}, profile ({lv})"):
                profiling.profile(aim.argv, aim.out, b.ws.root, _walk(b.ws), timeout=campaign.DRAW_TIMEOUT_S,
                                  case=aim.case, level=take, focus=focus, code=aim.code(b.ws),
                                  tool=tool, measured=aim.measured, stamp=aim.stamp,
                                  peak_gbytes_per_s=b.cfg.target.peak_bandwidth_gbytes_per_s or None)
    if aim.untouched:
        campaign.outside_left(b)        # a binary git tracks, built with line tables, is no edit
    answer = _views(b, aim)
    lacking = [lv for lv, v in (answer.get("views") or {levels[0]: answer["view"]}).items()
               if isinstance(v, dict) and v.get("unavailable")]
    admin = profiling.cpu.perf_admin() if lacking else ""
    return replies.success({**answer, **({"admin": {"command": admin, "levels": lacking}} if admin else {})},
                           next=_ask_admin(admin, lacking) if admin else None, why=_PROFILE_WHY)


_PROFILE_WHY = "a profile says where the time goes; it measures nothing, and moves no verdict"


@dataclass
class _Aim:
    """What a profile is asked of: the code on disk (*label* the trial it is, *stamp* its
    digest), its command, the views wanted, and whether the files outside it are as the last
    run left them."""
    label: str
    out: str
    case: str
    argv: list[str]
    rels: list[str]
    stamp: str
    levels: list[str]
    focus: str
    tool: str
    untouched: bool
    measured: profiling.Measured

    def code(self, ws: Workspace) -> list[str]:
        return [ws.path(f) for f in self.rels]


def _aim(b: Bench, levels: list[str], focus: str, tool: str) -> _Aim:
    label = _on_disk(b)
    out = b.lab("profiles", b.active() or "none", label)
    case = runner.cases_of(b.cfg)[0]
    os.makedirs(runner.outputs_dir(out, case.name), exist_ok=True)
    argv = runner.render(b.cfg.run.cmd, runner.case_values(b.ws, case, out))
    rels = b.ws.expand(list(b.cfg.code_paths))
    return _Aim(label, out, case.name, argv, rels, _stamp(b, rels, argv), levels, focus, tool,
                campaign.outside_untouched(b), _measured(b, label, case.name))


def _views(b: Bench, aim: _Aim, found: dict | None = None) -> dict:
    """The views asked of the profile on file (or of *found*), as the answer gives them."""
    found = profiling.kept(aim.out, aim.stamp) if found is None else found
    views = {lv: profiling.top(found, level=lv, focus=aim.focus) for lv in aim.levels}
    return {"bench": b.name, "of": aim.label, "dir": aim.out,
            **({"view": views[aim.levels[0]]} if len(aim.levels) == 1 else {"views": views})}


# ── a profile on a scheduler's nodes ─────────────────────────────────────────

def _profile_on_nodes(b: Bench, aim: _Aim) -> dict:
    """The views on file, else the job that takes those lacking."""
    here = [lv for lv in aim.levels if lv not in NODE_LEVELS]
    if here:
        raise BenchError(f"{', '.join(here)} take runs of this machine, and this bench's trials run on a scheduler's nodes",
                         hint=f"There: {', '.join(NODE_LEVELS)}. For the others, a bench of the same code with a "
                              "local target, set up in a session on a node.")
    campaign.no_profile_running(b)
    last = b.profiling() or {}
    if last.get("state") == "running":
        _profile_job(b, last["key"])       # ended and not read: what it saw may answer
    kept = profiling.kept(aim.out, aim.stamp)
    if "kernel" in aim.levels and not aim.focus:
        raise BenchError(profiling.unnamed(kept), hint="Profile at level 'file' first: it lists the kernels.")
    lacks = {profiling.lacks(kept, lv, aim.tool, here=False) for lv in aim.levels} - {""}
    if not lacks:
        return replies.success(_views(b, aim), why=_PROFILE_WHY)
    vendors = _node_gpus(b)
    views = [v for v, asked in ((on_node.CPU, lacks & set(profiling.SAMPLED)),
                                (on_node.GPU, vendors and lacks & {*profiling.SAMPLED, profiling.GPU}),
                                (on_node.COUNTERS, "counters" in lacks), (on_node.KERNEL, "kernel" in lacks)) if asked]
    if on_node.KERNEL in views and not vendors:
        raise BenchError("the bench's [target] asks no GPU, so the nodes run no kernel", hint="Set target.gpus.")
    target, _resolve = profiling.aimed(aim.argv, b.ws.root, _walk(b.ws), aim.code(b.ws), aim.measured)
    if on_node.COUNTERS in views and (why := profiling.cpu.uncounted(target)):
        raise BenchError(why)
    skip = profiling.gpu.middle_launch((kept or {}).get("gpu"), aim.focus)
    run_dir = os.path.join(aim.out, "node")
    steps = on_node.Steps(run_dir, b.ws.root, campaign.DRAW_TIMEOUT_S, target)
    on_node.plan(steps, views, aim.measured, vendors=vendors, sampler=aim.tool, kernel=aim.focus, skip=skip)
    env: dict[str, str] = {}
    relined = False
    if b.cfg.target.build_on == "login":
        built = lines.build(b.ws, b.cfg, aim.out, b.lab(), aim.argv, aim.rels)
        if built["status"] not in ("ok", "skipped"):
            raise BenchError(f"the build failed: {built.get('error') or built['status']}",
                             hint="bench_try reports the build's log.")
    elif b.cfg.build is not None:
        env = lines.node_env(b.lab())
        relined = lines.outdate(b.ws, b.cfg, b.lab(), aim.argv, aim.rels)
    key = f"profile-{b.name}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
    status = jobs.op("lab_profile", name=b.name, job=key)
    watcher = jobs.descriptor(server="lab", kind="bench-profile", job_key=key, run_dir=run_dir, status_op=status,
                              summary_op=status, cancel_op=jobs.op("lab_profile", name=b.name, job=key, cancel=True))
    submitted = cluster.start_profile(b.ws, b.cfg, run_dir, steps.script(), env, watcher)
    held = {"key": key, "state": "running", "jobs": submitted, "run_dir": run_dir, "views": views, "vendors": vendors,
            "skip": skip, "relined": relined, "aim": asdict(aim)}
    write_json(b.lab("profiling.json"), held, indent=2)
    return replies.success({**_running(b, held), jobs.LAUNCHED: watcher},
                           why="the profile's job is submitted; its answer comes when it ends")


def _running(b: Bench, held: dict) -> dict:
    return {"bench": b.name, "of": held["aim"]["label"], "job": held["key"], "state": "running",
            "jobs": [{k: j[k] for k in ("id", "plan", "log")} for j in held["jobs"]]}


def _node_gpus(b: Bench) -> tuple[str, ...]:
    """Whose GPUs the trials' nodes hold: NVIDIA's when the baseline's node listed them, either
    vendor's when nothing says, none when the bench asks for none."""
    if not b.cfg.target.gpus:
        return ()
    best = b.best().get("trial") if b.active() else None
    machine = (read_json(os.path.join(b.trial_dir(best), "machine.json")) or {}) if best is not None else {}
    return ("nvidia",) if machine.get("gpus") else ("nvidia", "amd")


def _profile_job(b: Bench, key: str, cancel: bool = False) -> dict:
    """The profile's job *key* as it stands: ``state`` running, or the views it was asked
    for once it ended, read back once."""
    path = b.lab("profiling.json")
    with b.store.lock(b.name):
        held = b.profiling() or {}
        if held.get("key") != key:
            raise BenchError(f"no profile job {key} of {b.name}", hint="lab_profile(name, level) takes a profile.")
        going = held["state"] == "running" and cluster.state(held["jobs"]) == "running"
        read = held["state"] == "running" and not going and not cancel
        if cancel and held["state"] == "running":
            errors = cluster.cancel(held["jobs"]) if going else []
            held = {**held, "state": "stopped", "cause": "; ".join(["the profile was cancelled", *errors])}
        elif read:
            held = {**held, "state": "collecting"}
        if cancel or read:
            write_json(path, held, indent=2)
    aim = _Aim(**{**held["aim"], "measured": profiling.Measured(**held["aim"]["measured"])})
    if read:
        found, cause, warnings = _collected(b, held, aim)
        held = {**held, "state": "crashed" if cause else "done", "cause": cause, "warnings": warnings, "found": found}
        write_json(path, held, indent=2)
    if held["state"] in ("running", "collecting"):
        return replies.success(_running(b, held))
    if held["state"] != "done":
        return replies.failure(BenchError(held["cause"]), fields={
            "bench": b.name, "of": aim.label, "job": key, "state": "done" if held["state"] == "stopped" else "crashed"})
    return replies.success({**_views(b, aim, held.get("found")), "job": key, "state": "done"},
                           warnings=held.get("warnings"), why=_PROFILE_WHY)


def _collected(b: Bench, held: dict, aim: _Aim) -> tuple[dict, str, list[str]]:
    """What the job *held* left: the profile, why there is none, and what to know of it."""
    record = cluster.ended(b.cfg, held["run_dir"], held["jobs"], bench_dir=b.dir())
    files = _walk(b.ws)
    target, resolve = profiling.aimed(aim.argv, b.ws.root, files, aim.code(b.ws), aim.measured)
    left = on_node.Left(held["run_dir"], b.ws.root, target)
    if record.get("outcome") and not any(left.chosen(v) for v in held["views"]):
        return {}, f"the profile's job gave nothing: {record['cause']}", []
    if held["relined"]:
        lines.learn(b.cfg, b.lab())
    if aim.untouched:
        campaign.outside_left(b)
    warnings = [f"the job stopped before its last tools: {record['cause']}"] if record.get("outcome") else []
    vendors = tuple(held["vendors"])
    sections: dict = {}
    kept = profiling.kept(aim.out, aim.stamp)
    read = {on_node.CPU: ("sampled", lambda: on_node.cpu_side(left, resolve, aim.measured, aim.tool)),
            on_node.GPU: ("gpu", lambda: on_node.gpu_side(left, files, vendors, aim.measured)),
            on_node.COUNTERS: ("counters", lambda: on_node.counted(
                left, b.cfg.target.peak_bandwidth_gbytes_per_s or None)),
            on_node.KERNEL: ("kernel_detail", lambda: {**on_node.kernel_counted(left, vendors, aim.focus, held["skip"]),
                                                       **profiling.defined_at((kept or {}).get("gpu"), aim.focus)})}
    for view in held["views"]:
        name, section = read[view]
        try:
            sections[name] = section()
        except (OSError, ValueError) as exc:
            sections[name] = {"unavailable": f"what the node left could not be read: {exc}"}
    with open(os.path.join(aim.out, "profile.log"), "w", encoding="utf-8") as fh:
        fh.write(left.log())
    stamp = aim.stamp
    if b.cfg.target.build_on != "login" and _stamp(b, b.ws.expand(list(b.cfg.code_paths)), aim.argv) != stamp:
        warnings.append("code.paths changed while the job ran: it built what was on disk when it started, "
                        "which this profile may be of")
        stamp = ""
    return profiling.file_sections(aim.out, stamp, aim.case, sections), "", warnings


def _stamp(b: Bench, rels: list[str], argv: list[str]) -> str:
    """What a profile is of: the code's files as they are, how they are built, the command."""
    said = {"files": snapshots.digests(b.ws, rels),
            "build": asdict(b.cfg.build) if b.cfg.build else None, "argv": argv}
    return snapshots.digest(json.dumps(said, sort_keys=True, default=str).encode())


def _measured(b: Bench, label: str, case: str) -> profiling.Measured:
    """What trial *label*'s run of *case* learnt; for code no trial ran, what the best's says
    of the command (what it runs, about how long it works, whether it marks a region)."""
    if not b.active():
        return profiling.Measured()
    own = label.startswith("trial-")
    trial = int(label.split("-")[1]) if own else b.best().get("trial")
    record = (read_json(os.path.join(b.trial_dir(trial), "trial.json")) or {}) if trial is not None else {}
    ran: dict = next((c for c in record.get("cases") or [] if c.get("case") == case), {})
    draws = ran.get("draws") or []

    def mid(values: list) -> float | None:
        known = [v for v in values if isinstance(v, (int, float))]
        return statistics.median(known) if known else None
    wall, region = mid([d.get("wall_s") for d in draws]), mid([d.get("region_time_s") for d in draws])
    busy = mid((ran.get("cores") or {}).get("run") or [])
    recorded = region if region is not None else wall
    return profiling.Measured(
        fingerprint=ran.get("fingerprint"), regions=region is not None,
        cpu_s=busy * recorded if busy and recorded else None,
        **({"wall_s": wall, "region_s": region, "peak_mb": mid([d.get("peak_rss_total_mb") or d.get("peak_rss_mb")
                                                                for d in draws])} if own else {}))


def _ask_admin(command: str, levels: list[str]) -> dict:
    """The question that asks the user for the admin *command* the *levels* lack: only the
    user can run it, so the agent neither runs it nor goes without saying it."""
    return replies.proposal("ask_user_question", questions=[{
        "header": "Profiler access",
        "question": f"The {', '.join(levels)} profile needs perf, which this machine blocks. "
                    f"Can an admin run `{command}`?",
        "options": [{"label": "Done", "description": "It ran: profile again."},
                    {"label": "Not now", "description": "Go on with the profiles available."}]}])


def _on_disk(b: Bench) -> str:
    """``trial-<n>`` when the files code.paths covers are trial *n*'s, else ``edited``."""
    if not b.active():
        return "edited"
    for row in reversed(b.ledger()):
        try:
            if not snapshots.differing(b.ws, b.files(row["trial"])):
                return f"trial-{row['trial']}"
        except BenchError:
            continue
    return "edited"


def _walk(ws: Workspace) -> list[str]:
    from .. import code_map
    return code_map.walk(ws.root)
