"""The best checked once more as its campaign ends, on what no trial ran: the cases kept for the
end, other thread counts, a build with memory checks, and the whole gain measured again when it
is modest. Each check says ok, failed or not run, and none keeps the campaign open.

Everything runs in the versions' own copies, by ``node/trial.sh``: here, or in one job that
``read_back`` judges once it ended."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import statistics
import subprocess
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace

from ...clock import utc_iso
from ... import jobs
from ...atomic import read_json, write_json
from .. import cluster, measure, measure_queue, proc_run, runner, versions
from ..config import Case
from ..errors import BenchError, tail
from ..ratchet import MIN_IMPROVEMENT, RANK_ALPHA, better_by_rank, effective_repeat, is_improvement, relative
from ..workspace import Workspace
from .confirm import MODEST
from .gain import campaign_gain
from .records import Bench
from .trial import DRAW_TIMEOUT_S, held_answer, held_to
from .turns import by_turns, copy_of

MEMORY_SCRIPT = os.path.join(os.path.dirname(cluster.NODE_SCRIPT), "memory.sh")
_NO_COMPILER = 97
_OPENMP = re.compile(r"#\s*pragma\s+omp\b|_Pragma\(\s*\"omp\b|^\s*[!c*]\$omp\b", re.IGNORECASE | re.MULTILINE)
_SETS_THREADS = re.compile(r"\bomp_set_num_threads\s*\(|\bnum_threads\s*\(")
_THREADS = "OMP_NUM_THREADS="
# What a memory check prints of a fault, and of itself when it cannot run.
_FAULT = re.compile(r"ERROR: AddressSanitizer: .+|Fortran runtime error: .+|forrtl: severe \(408\).*|"
                    r"Subscript out of range.*")
_NO_CHECK = re.compile(r"ASan runtime does not come first.*|Shadow memory range interleaves.*|"
                       r"ReserveShadowMemoryRange.*|AddressSanitizer failed to allocate.*")


@dataclass
class _Plan:
    """What the checks run: the lines of the memory build and of the runs, the ``probes`` to read
    back, and the ``rows`` settled already."""

    built: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    probes: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)


def _row(check: str, status: str, why: str, **more: object) -> dict:
    return {"check": check, "status": status, "why": why, **more}


def directory(b: Bench, cid: str) -> str:
    return os.path.join(b.campaign_dir(cid), "final")


def record(b: Bench, cid: str) -> dict:
    """The checks of campaign *cid*'s end, {} when it made none."""
    return (read_json(os.path.join(directory(b, cid), "final.json"), {}) or {}) if cid else {}


# ── what to run ──────────────────────────────────────────────────────────────

class _Planner:
    """Lays the checks out for the best against the start of an open campaign."""

    def __init__(self, b: Bench, rec: dict, best: dict) -> None:
        self.b, self.rec, self.best = b, rec, best
        self.dir = directory(b, rec["id"])
        self.sides = {"best": Workspace(copy_of(b, best["trial"]), b.ws.files),
                      "start": Workspace(copy_of(b, 0), b.ws.files)}
        self.why_not = {side: versions.unusable(b.ws, there.root) for side, there in self.sides.items()}
        self.plan = _Plan()

    def not_run(self, check: str, why: str) -> None:
        self.plan.rows.append(_row(check, "not run", why))

    def _runs(self, label: str, side: str, case: Case, threads: int = 0) -> None:
        there, at = self.sides[side], os.path.join(self.dir, f"{label}.{side}")
        argv = runner.render(self.b.cfg.run.cmd, runner.case_values(there, case, at))
        os.makedirs(runner.outputs_dir(at, case.name), exist_ok=True)
        if threads:
            argv = (["env", f"{_THREADS}{threads}", *argv] if not any(a.startswith(_THREADS) for a in argv)
                    else [f"{_THREADS}{threads}" if a.startswith(_THREADS) else a for a in argv])
        self._line(f"{label}.{side}", there.root, argv)

    def _line(self, label: str, cwd: str, argv: list[str], limit: float = DRAW_TIMEOUT_S, built: bool = False) -> None:
        lines = self.plan.built if built else self.plan.runs
        lines.append(cluster.line("check", label, 0, cwd, int(limit), shlex.join(argv)))

    def _checked(self, label: str, case: Case, reference_dir: str) -> None:
        cfg, at = self.b.cfg, os.path.join(self.dir, f"{label}.best")
        if cfg.check is not None and cfg.check.cmd:
            self._line(f"{label}.check", self.sides["best"].root,
                       runner.check_argv(self.sides["best"], cfg, case, at, reference_dir))

    def cases(self) -> None:
        """Each case kept for the end, run by the start and by the best."""
        for i, case in enumerate(runner.final_cases(self.b.cfg)):
            if self.why_not["start"]:
                self.not_run(f"case {case.name}", f"the start cannot run again: {self.why_not['start']}")
                continue
            label = f"case{i}"
            self._runs(label, "start", case)
            self._runs(label, "best", case)
            self._checked(label, case, os.path.join(self.dir, f"{label}.start"))
            self.plan.probes.append({"kind": "case", "check": f"case {case.name}", "label": label, "case": asdict(case)})

    def threads(self) -> None:
        """Every case under two thread counts the trials did not use, for a code with OpenMP."""
        there, cfg = self.sides["best"], self.b.cfg
        code = "\n".join(runner.read_text(there.path(rel)) for rel, sha in self.b.files(self.best["trial"]).items() if sha)
        if not _OPENMP.search(code):
            return
        words = [w for case in runner.cases_of(cfg) for w in runner.render(cfg.run.cmd, runner.case_values(there, case, ""))]
        scripts = "\n".join(runner.read_text(p) for p in versions.scripts(there, words))
        if _SETS_THREADS.search(code) or _THREADS in scripts:
            self.not_run("threads", "the code, or a script that starts it, sets its thread count itself")
            return
        for n in _other_counts(_count_now(self.b, words)):
            for i, case in enumerate(runner.cases_of(cfg)):
                label = f"threads{n}.{i}"
                self._runs(label, "best", case, threads=n)
                self._checked(label, case, self.b.reference_dir())
                self.plan.probes.append({"kind": "threads", "check": f"{n} threads", "label": label, "case": asdict(case)})

    def memory(self) -> None:
        """The first case under a build that stops at an access out of bounds."""
        cfg, to = self.b.cfg, os.path.join(self.dir, "rebuilt")
        if why := versions.to_build(self.b.ws, cfg, self.b.files(self.best["trial"]), self.sides["best"].root, to):
            self.not_run("memory", f"the code cannot be built aside with memory checks: {why}")
            return
        there, case = Workspace(to, self.b.ws.files), runner.cases_of(cfg)[0]
        assert cfg.build is not None
        script = shutil.copyfile(MEMORY_SCRIPT, os.path.join(self.dir, "memory.sh"))
        self._line("memory.build", there.path(cfg.build.cwd),
                   ["env", *(f"{k}={v}" for k, v in cfg.build.env.items()), "bash", script,
                    os.path.join(self.dir, "compilers"), *runner.render(cfg.build.cmd, runner.build_values(there))],
                   cfg.build.timeout_s, built=True)
        at = os.path.join(self.dir, "memory.best")
        os.makedirs(runner.outputs_dir(at, case.name), exist_ok=True)
        self._line("memory.best", to, ["env", "ASAN_OPTIONS=detect_leaks=0:protect_shadow_gap=0",
                                       *runner.render(cfg.run.cmd, runner.case_values(there, case, at))])
        self.plan.probes.append({"kind": "memory", "check": "memory", "label": "memory", "case": asdict(case)})

    def gain(self) -> bool:
        """Whether the whole gain is to be measured again, the best and the start by turns."""
        held = campaign_gain(self.b, self.rec, self.best)["gain_pct"]
        if held is None or held >= MODEST * 100:
            self.not_run("gain", f"past {MODEST:.0%}, it is in no doubt" if held is not None else "no gain to measure again")
        elif any(row.get("configured") for row in self.b.ledger()):
            self.not_run("gain", "the start was built or run under another configuration")
        elif self.why_not["start"]:
            self.not_run("gain", f"the start cannot run again: {self.why_not['start']}")
        else:
            self.plan.probes.append({"kind": "gain", "check": "gain", "label": "gain", "start": 0})
            return True
        return False


def _count_now(b: Bench, words: list[str]) -> int:
    """The threads a trial runs with, as far as the bench or the machine tells."""
    said = next((w[len(_THREADS):] for w in words if w.startswith(_THREADS)), "")
    if not said and b.cfg.target.local:
        said = os.environ.get("OMP_NUM_THREADS", "") or str(len(os.sched_getaffinity(0)))
    return int(said) if said.isdigit() else max(1, b.cfg.target.cpus_per_task)


def _other_counts(now: int) -> list[int]:
    """Two counts near half of *now*, one odd at least where it can be: a split of the work that
    holds for one count only shows under them, at a cost near the trials'."""
    return [n for n in dict.fromkeys([now // 2, now // 2 - 1, 2, 3, 1]) if n >= 1 and n != now][:2]


# ── running, and judging what ran ────────────────────────────────────────────

def begin(b: Bench, rec: dict, best: dict, watcher: dict) -> dict:
    """Check *best* against the start of the open campaign *rec*: the record of ``final.json``,
    ``state`` done with its ``rows``, or running with the job that ``read_back`` settles."""
    cid = rec["id"]
    out: dict = {"state": "done", "best": best["trial"], "started": utc_iso(), "rows": [], "probes": []}
    if b.files(best["trial"]) == b.files(0):
        return {**out, "why": "the best is the start's code: nothing to check"}
    shutil.rmtree(directory(b, cid), ignore_errors=True)
    os.makedirs(directory(b, cid))
    todo = _Planner(b, rec, best)
    if why := todo.why_not["best"]:
        return _saved(b, cid, {**out, "rows": [_row("best", "not run", f"the best cannot run again: {why}")]})
    todo.cases()
    todo.threads()
    timed = todo.gain()
    todo.memory()
    out.update(rows=todo.plan.rows, probes=todo.plan.probes)
    draws = effective_repeat(b.cfg.run.repeat, b.cfg.goal.metric)
    if b.cfg.target.local:
        _run_here(b, cid, [*todo.plan.built, *todo.plan.runs])
        if timed:
            series, cause = by_turns(b, {"best": best["trial"], "start": 0}, os.path.join(directory(b, cid), "turns"), draws)
            out["series"] = {**series, "cause": cause}
        return _judged(b, cid, out)
    on = b.cfg.target.build_on
    if on == "login" and todo.plan.built:
        _run_here(b, cid, todo.plan.built)
    built = [] if on == "login" else todo.plan.built
    turns = cluster.plan(todo.sides["best"], replace(b.cfg, check=None), directory(b, cid), "", draws, DRAW_TIMEOUT_S,
                         build=False, run=True, beside=todo.sides["start"]) if timed else []
    runs = [*todo.plan.runs, *turns]
    if not runs:
        return _judged(b, cid, out)
    cfg = b.cfg if built else replace(b.cfg, target=replace(b.cfg.target, build_on="login"))
    submitted = cluster.send(cfg, b.ws, directory(b, cid), built, runs, watcher)
    return _saved(b, cid, {**out, "state": "running", "jobs": submitted, "draws_asked": draws})


def _run_here(b: Bench, cid: str, lines: list[str]) -> None:
    """Run plan *lines* on this machine as a node would."""
    if not lines:
        return
    where = directory(b, cid)
    plan = os.path.join(where, "here.plan")
    with open(plan, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    limit = sum(float(row.split("\t")[4]) for row in lines) + 60
    with measure_queue.measuring(f"bench {b.name}, the last checks"), open(f"{plan}.log", "w", encoding="utf-8") as log:
        proc_run.run(["bash", cluster.NODE_SCRIPT, where, plan], cwd=b.ws.root, stdout=log, stderr=subprocess.STDOUT,
                     timeout=limit)


def read_back(b: Bench, cid: str) -> dict:
    """The checks of campaign *cid* as they stand, judged once their job ended."""
    with b.store.lock(b.name):
        held = record(b, cid)
        if held.get("state") != "running" or cluster.state(held["jobs"]) == "running":
            return held
        got = cluster.ended(b.cfg, directory(b, cid), held["jobs"], b.dir())
        cluster.settled(held["jobs"], "done" if got.get("outcome") is None else "crashed")
        held["node_hours"] = got.get("node_hours")
        if got.get("outcome"):
            held["lost"] = got.get("cause") or got["outcome"]
        return _judged(b, cid, held)


def cancel(b: Bench, cid: str) -> list[str]:
    """Cancel the job of campaign *cid*'s checks still running: its ids."""
    held = record(b, cid)
    if held.get("state") != "running":
        return []
    if errors := cluster.cancel(held["jobs"]):
        raise BenchError(f"could not cancel the last checks: {'; '.join(errors)}")
    _saved(b, cid, {**held, "state": "done", "why": "stopped",
                    "rows": [*held["rows"], *(_row(p["check"], "not run", "stopped") for p in held["probes"])]})
    return [j["id"] for j in held["jobs"]]


def _saved(b: Bench, cid: str, held: dict) -> dict:
    """*held* written; once done, what the checks ran on is dropped, their logs kept."""
    where = directory(b, cid)
    os.makedirs(where, exist_ok=True)
    write_json(os.path.join(where, "final.json"), held, indent=2)
    if held["state"] == "done":
        for name in os.listdir(where):
            if os.path.isdir(os.path.join(where, name)) and name not in ("logs", "results"):
                shutil.rmtree(os.path.join(where, name), ignore_errors=True)
    return held


def _judged(b: Bench, cid: str, held: dict) -> dict:
    judge = {"case": _case, "threads": _threads, "memory": _memory, "gain": _gain}
    rows: dict[str, dict] = {row["check"]: row for row in held["rows"]}
    for probe in held["probes"]:
        row = (_row(probe["check"], "not run", held["lost"]) if held.get("lost")
               else judge[probe["kind"]](b, cid, held, probe))
        # A thread count checks every case: the worst of them is its answer.
        rank = ("ok", "not run", "failed")
        if rank.index(row["status"]) >= rank.index(rows.get(row["check"], {"status": "ok"})["status"]):
            rows[row["check"]] = row
    gain = rows.get("gain", {}).get("gain_pct")
    return _saved(b, cid, {**held, "state": "done", "rows": list(rows.values()),
                           **({"gain_pct": gain} if gain is not None else {})})


def _ran(b: Bench, cid: str, label: str) -> tuple[int | None, str]:
    """The exit code a line left, None when it never ran, and its log."""
    where = directory(b, cid)
    rc = cluster.result(os.path.join(where, "results", f"check.{label}.0")).get("rc")
    return None if rc is None else int(rc), os.path.join(where, "logs", f"{label}.0.check.log")


def _not_finished(rc: int | None) -> str:
    """Why a run said nothing of the code, "" when it did."""
    if rc is None:
        return "it never ran: the job ended before"
    return f"it ran past {DRAW_TIMEOUT_S:.0f} s" if rc == 124 else ""


def _answer(b: Bench, cid: str, probe: dict, reference_dir: str, held: dict) -> dict:
    """The best's answer of *probe* held against *reference_dir*'s."""
    case, name = Case(**probe["case"]), probe["check"]
    rc, log = _ran(b, cid, f"{probe['label']}.best")
    if why := _not_finished(rc):
        return _row(name, "not run", f"on {case.name}, {why}")
    text = runner.read_text(log)
    if rc:
        return _row(name, "failed", f"on {case.name}, the best exited {rc}", stderr_tail=tail(text))
    checked, check_log = _ran(b, cid, f"{probe['label']}.check")
    got, wrong = held_answer(b, cid, case, os.path.join(directory(b, cid), f"{probe['label']}.best"), reference_dir,
                             None if checked is None else runner.check_row(case.name, checked, check_log), held,
                             runner.printed_metrics(text))
    norms = {k: v for k, v in got.items() if k in runner.NORMS or k.startswith(runner.KNOWN)}
    if wrong:
        return _row(name, "failed", f"on {case.name}: {'; '.join(wrong)}", **({"norms": norms} if norms else {}))
    if checked is None and not norms and "finite" not in got and not (b.cfg.check and b.cfg.check.metrics):
        return _row(name, "not run", "the bench compares no answer")
    return _row(name, "ok", "the same answer, within the bench's bounds", **({"norms": norms} if norms else {}))


def _case(b: Bench, cid: str, held: dict, probe: dict) -> dict:
    case, start = Case(**probe["case"]), os.path.join(directory(b, cid), f"{probe['label']}.start")
    rc, _log = _ran(b, cid, f"{probe['label']}.start")
    if rc != 0:
        return _row(probe["check"], "not run", f"the start: {_not_finished(rc) or f'it exited {rc}'}")
    known = runner.compare_known(start, b.reference_dir(cid), case.name, b.cfg.check.raw if b.cfg.check else {})
    known.pop("fields_missing", None)
    return _answer(b, cid, probe, start, {**held_to(b, b.campaign(cid)), **known})


def _threads(b: Bench, cid: str, held: dict, probe: dict) -> dict:
    return _answer(b, cid, probe, b.reference_dir(cid), held_to(b, b.campaign(cid)))


def _memory(b: Bench, cid: str, held: dict, probe: dict) -> dict:
    rc, log = _ran(b, cid, "memory.build")
    if rc != 0:
        why = ("its build calls no compiler MIMIR adds memory checks to" if rc == _NO_COMPILER else
               _not_finished(rc) or f"its build with memory checks exited {rc}")
        return _row("memory", "not run", why, **({"stderr_tail": tail(runner.read_text(log))} if rc else {}))
    rc, log = _ran(b, cid, "memory.best")
    text = runner.read_text(log)
    if blocked := _NO_CHECK.search(text):
        return _row("memory", "not run", f"the memory check cannot run here: {blocked.group(0)[:200]}")
    if fault := _FAULT.search(text):
        return _row("memory", "failed", fault.group(0)[:300], stderr_tail=text[fault.start():fault.start() + 1500])
    if rc != 0:
        return _row("memory", "not run", _not_finished(rc) or f"under memory checks it exited {rc}, no fault named",
                    stderr_tail=tail(text))
    return _row("memory", "ok", "no access out of bounds on the first case")


def _gain(b: Bench, cid: str, held: dict, probe: dict) -> dict:
    """The best and the start, drawn by turns."""
    metric, goal = b.cfg.goal.metric, b.cfg.goal.direction
    series = held.get("series") or {}
    if not b.cfg.target.local:
        for side, phase in (("best", "run"), ("start", "beside")):
            ran = [cluster.drawn(b.cfg, directory(b, cid), phase, case.name, held["draws_asked"],
                                 not cluster.launches_elsewhere(b.ws, b.cfg)) for case in runner.cases_of(b.cfg)]
            if bad := next((r for r in ran if r["status"] != "ok"), None):
                return _row("gain", "not run", f"the {side} did not run ({bad['case']}: {bad['cause']})")
            series[side] = measure.reduce(ran)[1].get(metric) or []
    if series.get("cause") or not series.get("best") or not series.get("start"):
        return _row("gain", "not run", series.get("cause") or f"the runs give no {metric}")
    new, old = statistics.median(series["best"]), statistics.median(series["start"])
    p, share = better_by_rank(series["best"], series["start"], goal), relative(new, old, goal)
    if share is None:
        return _row("gain", "not run", f"the start's {metric} is {old}")
    said = f"by turns, {new:.4g} against the start's {old:.4g}"
    more = {"gain_pct": round((1 - share) * 100, 2), "draws": {k: series[k] for k in ("best", "start")}}
    if is_improvement(new, old, goal, MIN_IMPROVEMENT) and (p is None or p <= RANK_ALPHA):
        return _row("gain", "ok", said, **more)
    return _row("gain", "failed", f"{said}: no gain to tell from noise", **more)


def said(held: dict) -> dict:
    """The checks as an answer gives them."""
    rows = [{k: v for k, v in row.items() if k != "draws"} for row in held.get("rows") or []]
    return {"state": held.get("state"), "checks": rows, **{k: held[k] for k in ("gain_pct", "why") if k in held}}


def warnings(held: dict) -> Iterator[str]:
    for row in held.get("rows") or []:
        if row["status"] == "failed":
            yield (f"the best fails its last check, {row['check']}: {row['why']}. Say so with the gain; mending it takes "
                   "another campaign")


def watcher(b: Bench, cid: str) -> dict:
    """The handle the client polls for the checks' job."""
    status = jobs.op("bench_status", name=b.name, what="final", campaign=cid)
    return jobs.descriptor(server="bench", kind="bench-final", job_key=f"bench-{b.name}-{cid}-final",
                           run_dir=directory(b, cid), status_op=status, summary_op=status,
                           cancel_op=jobs.op("bench_decide", name=b.name, action="stop"))
