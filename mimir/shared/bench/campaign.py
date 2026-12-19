"""A bench's campaigns, the ratchet over trials. ``setup`` writes and checks bench.toml, runs
the doctor and measures the baseline as trial 0, its outputs kept as the reference; ``trial``
snapshots ``code.paths``, builds, runs, checks and judges against the best; ``decide`` keeps,
reverts, judges, applies, re-baselines or ends; ``status`` reads it back. Records are files
of the bench's directory, and every answer is a ``replies`` one."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from functools import partial

from .. import exec_seals, jobs
from ..atomic import read_json, write_json
from ..cluster import shared_roots, site
from ..cluster.cpu_facts import execution_context, gpus_allocated, local_machine
from ..paths.protected import GIT_INERT
from ..paths.state import workspace_id
from ..paths.work_root import PROXY_STORE_DIRNAME, workspace_root
from . import (build_trace, ceiling, cluster, config as config_mod, measure, measure_queue, migrate, replies, runner,
               snapshots, uncompared)
from .config import BenchConfig, Case
from .errors import BenchError
from .metric_catalog import NOISY_METRICS
from .metrics import evaluate_requirements
from .profiling import PROFILE_FILE
from .profiling.gpu import COUNTERS, TRACERS
from .ratchet import NOISE_CEILING, RANK_MIN_DRAWS, better_by_rank, effective_repeat, objectives_verdict
from .store import BenchStore, name_problem, tree_bytes
from .workspace import Workspace

STEPS = ("config", "doctor", "build", "run", "check", "reference", "baseline", "campaign")
SEAL_OWNER = "bench"
# The least a trial must gain to be kept, unless the best's own draws move more.
MIN_IMPROVEMENT = 0.02
# Above this a bench's directory is worth a word in every answer.
WARN_BYTES = int(float(os.environ.get("MIMIR_BENCH_WARN_GB", "5")) * 1024**3)
# Above this the reference's outputs are worth a word: every trial reads as much again here.
REFERENCE_WARN_BYTES = 2 * 1024**3
# How long one draw of a case, or a check, may run here.
DRAW_TIMEOUT_S = float(os.environ.get("MIMIR_BENCH_DRAW_TIMEOUT_S", "1800"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Bench:
    """One bench: its store, its workspace, its name and its configuration."""

    store: BenchStore
    ws: Workspace
    name: str
    cfg: BenchConfig

    @classmethod
    def open(cls, store: BenchStore, name: str, root: str = "") -> "Bench":
        path = store.config_path(name)
        if not os.path.isfile(path):
            raise BenchError(f"no bench named {name!r} in {store.dir}",
                             hint="bench_status() lists the benches; bench_setup(name=..., fields=...) makes one.")
        held = (store.index().get(name) or {}).get("workspace")
        ws = Workspace.at(root or held or os.getcwd()).of_files(store.files(name))
        return cls(store, ws, name, config_mod.load(path))

    # ── paths and records ──────────────────────────────────────────────────

    def dir(self) -> str:
        return self.store.bench(self.name)

    def active(self) -> str:
        return str((read_json(os.path.join(self.dir(), "active.json"), {}) or {}).get("campaign") or "")

    def last(self) -> str:
        """The campaign closed last, "" before any."""
        return str((read_json(os.path.join(self.dir(), "last.json"), {}) or {}).get("campaign") or "")

    def campaign_dir(self, cid: str = "") -> str:
        return self.store.campaign(self.name, cid or self.active())

    def campaign(self, cid: str = "") -> dict:
        cid = cid or self.active()
        return (read_json(os.path.join(self.campaign_dir(cid), "campaign.json"), {}) or {}) if cid else {}

    def save_campaign(self, record: dict) -> None:
        write_json(os.path.join(self.campaign_dir(record["id"]), "campaign.json"), record, indent=2)

    def best(self, cid: str = "") -> dict:
        return read_json(os.path.join(self.campaign_dir(cid), "best.json"), {}) or {}

    def ledger(self, cid: str = "") -> list[dict]:
        rows = []
        with contextlib.suppress(OSError):
            with open(os.path.join(self.campaign_dir(cid), "ledger.jsonl"), encoding="utf-8") as fh:
                for line in fh:
                    with contextlib.suppress(ValueError):
                        rows.append(json.loads(line))
        return rows

    def write_ledger(self, rows: list[dict], cid: str = "") -> None:
        path = os.path.join(self.campaign_dir(cid), "ledger.jsonl")
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)
        os.replace(tmp, path)

    def trial_dir(self, number: int, cid: str = "") -> str:
        return self.store.trial(self.name, cid or self.active(), number)

    def reference_dir(self, cid: str = "") -> str:
        return self.store.reference(self.name, cid or self.active())

    def files(self, trial: int, cid: str = "") -> dict:
        return snapshots.load(os.path.join(self.trial_dir(trial, cid), "manifest.json"))

    def lab(self, *parts: str) -> str:
        """A path among the records kept around the ratchet: profiles, requests, merges."""
        return os.path.join(self.store.lab(self.name), *parts)

    def profiling(self) -> dict | None:
        """The last profile asked of the scheduler's nodes: its jobs and its ``state``."""
        return read_json(self.lab("profiling.json"))

    def profile(self, trial: int, cid: str = "") -> dict | None:
        """Trial *trial*'s profile (``lab_profile`` with its files on disk), or None. A
        rebaseline holds the files of the best it measured again: without a profile of
        its own, it has that one's, unless the way they are built or run changed."""
        cid = cid or self.active()
        found = read_json(self.lab("profiles", cid, f"trial-{trial}", PROFILE_FILE))
        if found is not None or not trial:
            return found
        row = next((r for r in self.ledger(cid) if r.get("trial") == trial), {})
        if row.get("kind") == "rebaseline" and row.get("incumbent") is not None and not row.get("configured"):
            return self.profile(row["incumbent"], cid)
        return None

    def tracked(self, also: dict | None = None) -> list[str]:
        """The files code.paths covers now, and those a manifest names (gone since, maybe)."""
        return sorted(set(self.ws.expand(list(self.cfg.code_paths))) | set(also or {}))


# ── the doctor ───────────────────────────────────────────────────────────────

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
        with contextlib.suppress(BenchError):
            add("profilers", True, _node_profilers(cfg))
        add("budget", cfg.budget.max_trials is not None or cfg.budget.max_node_hours is not None,
            {"max_trials": cfg.budget.max_trials, "max_node_hours": cfg.budget.max_node_hours}
            if cfg.budget.max_trials is not None or cfg.budget.max_node_hours is not None
            else "a scheduler target spends cluster hours: give [budget] max_trials or max_node_hours")
    machine = local_machine()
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
            argv = runner.render(cmd, _command_values(ws, cfg))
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


def _command_values(ws: Workspace, cfg: BenchConfig) -> dict[str, str]:
    """What the commands may name, for a check that renders them without running a trial."""
    return runner.case_values(ws, runner.cases_of(cfg)[0], ".", ".")


# ── what lies outside code.paths ─────────────────────────────────────────────

def outside_state(ws: Workspace, entries: list[str]) -> dict | None:
    """The workspace's tracked files edited outside *entries* (git's view, each with its
    content's hash) and its HEAD; None outside a git work tree."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *GIT_INERT, "-C", ws.root, *args], capture_output=True, text=True, timeout=60)
    try:
        top = git("rev-parse", "--show-toplevel")
        if top.returncode:
            return None
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=no")
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = git("rev-parse", "-q", "--verify", "HEAD").stdout.strip()
    changed: dict[str, str] = {}
    for record in status.stdout.split("\0"):
        if len(record) < 4:
            continue
        rel = os.path.relpath(os.path.join(top.stdout.strip(), record[3:]), ws.root).replace(os.sep, "/")
        if rel.startswith("../") or ws.covers(entries, rel):
            continue
        try:
            with open(ws.path(rel), "rb") as fh:
                changed[rel] = hashlib.sha256(fh.read()).hexdigest()[:16]
        except OSError:
            changed[rel] = "deleted"
    return {"head": head, "changed": changed}


def outside_left(b: Bench) -> None:
    """Record the files outside code.paths as the last run left them: what the bench's own
    build or run writes there (objects or a binary git tracks) is no edit of the next trial."""
    b.save_campaign({**b.campaign(), "outside": outside_state(b.ws, list(b.cfg.code_paths))})


def outside_untouched(b: Bench) -> bool:
    """Whether the files outside code.paths are as the last run left them."""
    return bool(b.active()) and not _outside_moved(b.campaign().get("outside"), outside_state(b.ws, list(b.cfg.code_paths)))


def _outside_moved(before: dict | None, now: dict | None) -> list[str]:
    if not before or not now:
        return []
    moved = sorted(f for f in set(before["changed"]) | set(now["changed"])
                   if before["changed"].get(f) != now["changed"].get(f))
    return (["HEAD"] if before.get("head") != now.get("head") else []) + moved


# ── one trial's measurement ──────────────────────────────────────────────────

# What a trial's fields are held to when they are compared and no rule bounds a norm: as close
# to the reference as the float type keeps, or as the baseline's own draws are to each other.
DEFAULT_ACCURACY = {"l2_rel": {"lte": 1e-10, "of_baseline": 10.0, "precision_floor": True}}


def _rules(cfg: BenchConfig, compared: bool) -> dict[str, dict]:
    """check.metrics, with DEFAULT_ACCURACY when fields are *compared* and no rule bounds a norm."""
    rules = dict(cfg.check.metrics if cfg.check else {})
    if compared and not any(n in rules for n in runner.NORMS):
        rules.update(DEFAULT_ACCURACY)
    return rules


def _bounds(rules: dict[str, dict], baseline: dict, precision: float) -> list[dict]:
    """*rules* as requirements. ``of_baseline`` (times the baseline's own value: for a norm,
    its run-to-run spread) and ``precision_floor`` (what the reference's float type keeps,
    *precision*) loosen a metric's upper bound to the looser of them; with no upper bound,
    ``of_baseline`` is one."""
    out = []
    for metric, rule in rules.items():
        looser = {}
        if "of_baseline" in rule and isinstance(baseline.get(metric), (int, float)):
            looser["of_baseline"] = baseline[metric] * rule["of_baseline"]
        if rule.get("precision_floor") and precision:
            looser["precision_floor"] = precision
        upper = False
        for op, value in rule.items():
            if op not in ("lt", "lte", "gt", "gte", "eq"):
                continue
            bound = {"metric": metric, "operator": op, "threshold": value}
            if op in ("lt", "lte"):
                upper = True
                by, widest = max(looser.items(), key=lambda kv: kv[1], default=("", value))
                if widest > value:
                    bound.update(threshold=widest, loosened_by=by)
            out.append(bound)
        if not upper and "of_baseline" in looser:
            out.append({"metric": metric, "operator": "lte", "threshold": looser["of_baseline"],
                        "of_baseline": rule["of_baseline"]})
    return out


def run_trial(b: Bench, number: int) -> dict:
    """Build and run trial *number*: its record, ``outcome`` measured, build_failed, crashed,
    timeout, no_time, or check_failed for an answer wrong at its first draw
    (``_FirstDraw``), with its values and draws. The baseline (trial 0) keeps its first
    draw's outputs (``_baseline_reference``)."""
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": _now()}
    built = runner.build(b.ws, b.cfg, tdir)
    record["build"] = {k: built.get(k) for k in ("status", "duration_s", "returncode", "error", "log") if k in built}
    if built["status"] not in ("ok", "skipped"):
        return {**record, "outcome": "build_failed", "cause": built.get("error") or built["status"]}
    draws = effective_repeat(b.cfg.run.repeat, b.cfg.goal.metric)
    uncompared.mark(tdir)
    cases: list[dict] = []
    asked = runner.cases_of(b.cfg)
    first = _FirstDraw(b, tdir) if number else None
    with measure_queue.measuring(f"bench {b.name}, trial {number}") as queued:
        record["measure"] = queued
        for case in asked:
            # With nothing left to run after it, the check at the end sees the same draw.
            wrong = partial(first.wrong, case) if first and (draws > 1 or case is not asked[-1]) else None
            ran = runner.run_case(b.ws, b.cfg, case, tdir, draws, DRAW_TIMEOUT_S, keep_first=number == 0, wrong=wrong)
            cases.append(ran)
            if ran["status"] != "ok":
                # A wrong answer's time is still worth reading, once every case gave one.
                timed = measure.reduce(cases)[0] if ran["status"] == "check_failed" and case is asked[-1] else {}
                return {**record, "cases": cases, "outcome": ran["status"], **(first.seen(timed) if first else {}),
                        "cause": f"{case.name}: {ran.get('cause')}", "stderr_tail": ran.get("stderr_tail", "")}
    values, series = measure.reduce(cases)
    return {**record, "cases": cases, "values": values, "draws": series, "outcome": "measured",
            **(first.seen(values) if first else {})}


class _FirstDraw:
    """A trial's answer looked at once its first draw is in, so that a wrong one does not pay
    for the others: what no later draw nor case can mend. Its check commands are not run
    again at the end (``checks``); the fields, compared here, are, on the last draw."""

    def __init__(self, b: Bench, trial_dir: str) -> None:
        self.b, self.dir, self.reference = b, trial_dir, b.reference_dir()
        self.held = _held_to(b, b.campaign())
        self.raw = b.cfg.check.raw if b.cfg.check else {}
        self.checks: list[dict] = []
        self.bounds: list[dict] = []

    def wrong(self, case: Case) -> str:
        """Why *case*'s answer is wrong already, "" when nothing says it is."""
        checked, failed = _checked_case(self.b, self.dir, case, self.reference, None)
        self.checks.append(checked)
        got = checked["metrics"]
        rules = _rules(self.b.cfg, any(n in got for n in runner.NORMS))
        # Over the cases a metric is its worst, the largest: only an upper bound is settled.
        upper = [r for r in _bounds(rules, self.held, runner.field_precision(self.reference, self.raw))
                 if r["operator"] in ("lt", "lte") and r["metric"] in got and r["metric"] != "finite"]
        self.bounds = evaluate_requirements(got, upper)["results"]
        failed += _unmet(self.bounds)
        return "; ".join(failed) + ", at the first draw: the others were not run" if failed else ""


    def seen(self, values: dict) -> dict:
        """What a trial's record holds of the checks run so far, *values* with what they measured."""
        return {"values": _with_checks(values, self.checks), "checks": self.checks, "bounds": self.bounds}


def _unmet(results: list[dict]) -> list[str]:
    return [f"{r['metric']} {r['operator']} {r['threshold']} (got {r['actual']})" for r in results if not r["met"]]


def _baseline_reference(b: Bench) -> str:
    """What the baseline is checked against: its first draw's outputs when it kept them, so
    that its norms are its run-to-run spread; else its own, against which they are 0."""
    first = runner.first_draw_dir(b.trial_dir(0))
    return first if os.path.isdir(first) else b.trial_dir(0)


def _checked_case(b: Bench, trial_dir: str, case: Case, reference_dir: str, ran: dict | None) -> tuple[dict, list[str]]:
    """*case*'s check (*ran*, when its command has run already) with its fields held to the
    reference's, and why its answer is wrong whatever the bounds."""
    raw = b.cfg.check.raw if b.cfg.check else {}
    checked = ran or runner.check_case(b.ws, b.cfg, case, trial_dir, reference_dir, DRAW_TIMEOUT_S)
    compared = runner.compare_outputs(trial_dir, reference_dir, case.name, raw)
    missing = compared.pop("fields_missing", [])
    checked = {**checked, "metrics": {**checked["metrics"], **compared}, **({"fields_missing": missing} if missing else {})}
    failed = []
    if checked["status"] in ("failed", "timeout"):
        failed.append(f"the check failed on {case.name}")
    if missing:
        failed.append(f"{case.name} lacks the reference's {', '.join(missing[:5])}")
    if compared.get("finite") == 0:
        failed.append(f"{case.name}'s outputs hold NaN or Inf")
    return checked, failed


def _with_checks(values: dict[str, float], checks: list[dict]) -> dict[str, float]:
    """*values* with what the *checks* measured, each metric at its worst over the cases."""
    out = dict(values)
    for checked in checks:
        for metric, value in checked["metrics"].items():
            out[metric] = (min if metric == "finite" else max)(out.get(metric, value), value)
    return out


def check_trial(b: Bench, record: dict, reference_dir: str, baseline: dict | None) -> dict:
    """*record* checked: every case's check command (run here, or already: ``checks``), its
    fields against the reference's, and the bounds (``_rules``), ``of_baseline`` read on
    *baseline*'s values, or on the record's own when it is the baseline (None); ``outcome``
    check_failed when one fails."""
    tdir = b.trial_dir(record["trial"])
    checks, failed = [], []
    ran = {c["case"]: c for c in record.get("checks") or []}
    for case in runner.cases_of(b.cfg):
        checked, wrong = _checked_case(b, tdir, case, reference_dir, ran.get(case.name))
        checks.append(checked)
        failed += wrong
    values = _with_checks(record["values"], checks)
    rules = _rules(b.cfg, any(n in values for n in runner.NORMS))
    asked = _bounds(rules, values if baseline is None else baseline, runner.field_precision(reference_dir, b.cfg.check.raw if b.cfg.check else {}))
    bounds = evaluate_requirements(values, asked)
    out = {**record, "checks": checks, "values": values, "bounds": bounds["results"]}
    if failed := [*failed, *_unmet(bounds["results"])]:
        return {**out, "outcome": "check_failed", "cause": "; ".join(failed)}
    return out


# ── setup ────────────────────────────────────────────────────────────────────

def _config_text(ws: Workspace, name: str, fields: dict | None, from_file: str, current: str) -> str:
    """bench.toml's text: the file *from_file*'s, *fields*' (named *name* when they name no
    bench), else the bench's *current* one."""
    if from_file:
        try:
            with open(os.path.join(ws.root, os.path.expanduser(from_file)), encoding="utf-8") as fh:
                return fh.read()
        except OSError as exc:
            raise BenchError(f"cannot read {from_file}: {exc}") from exc
    if fields:
        return config_mod.dumps(fields if "name" in fields else {"name": name, **fields})
    if current:
        return current
    raise BenchError("a new bench needs its configuration",
                     hint="Pass fields={...} (bench.toml's tables as a mapping) or from_file=<a bench.toml>; "
                          "bench_status(what='help') shows the schema.")


def setup(store: BenchStore, root: str, name: str, *, fields: dict | None = None, from_file: str = "",
          from_step: str = "config", from_proxy: str = "", store_dir: str = "", slower: bool = False) -> dict:
    """Write and check bench.toml (from *fields*, a file, or the proxy *name* of the store
    *from_proxy*), run the doctor, measure the baseline and open a campaign: one answer
    per step, stopping at the first that fails. With *store_dir*, the bench (and so its
    trials' jobs, their logs and outputs) lives in *store_dir*/<name> from then on. In an
    open campaign, *slower* keeps a configuration the best measures worse under."""
    if from_step not in STEPS:
        raise BenchError(f"from_step is one of {', '.join(STEPS)}")
    moved_to = _relocate(store, name, store_dir) if store_dir else ""
    if from_proxy and not fields:
        drafted, notes = migrate.fields_of(os.path.dirname(migrate.proxy_store(from_proxy)),
                                           migrate.proxy_store(from_proxy), name)
        try:
            config_mod.parse(config_mod.dumps(drafted), f"{name} drafted from the proxy")
        except BenchError as exc:
            return replies.failure(exc, next=replies.proposal("bench_setup", name=name, fields=drafted),
                                   fields={"bench": name, "stopped_at": "config", "draft": drafted,
                                           "untranslated": notes})
        result = setup(store, root or os.path.dirname(migrate.proxy_store(from_proxy)), name, fields=drafted,
                       from_step=from_step)
        if os.path.isfile(store.config_path(name)):
            copied = migrate.import_history(store, name, from_proxy, name)
            result = {**result, "imported": {"proxy": name, "history": copied, "untranslated": notes}}
        return result
    steps: list[dict] = []
    path = store.config_path(name)
    current = ""
    with contextlib.suppress(OSError):
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
    ws = Workspace.at(root or (store.index().get(name) or {}).get("workspace") or os.getcwd())
    held = Bench.open(store, name, ws.root) if current else None
    open_now = held is not None and held.active() and held.campaign().get("status") in ("active", "measuring")
    if STEPS.index(from_step) <= STEPS.index("config"):
        text = _config_text(ws, name, fields, from_file, current)
        cfg = config_mod.parse(text, path)
        if cfg.name != name:
            raise BenchError(f"bench.toml names {cfg.name!r}, the call {name!r}", hint="Make them the same.")
        problems = config_mod.check_workspace(cfg, ws)
        if problems:
            raise BenchError("; ".join(problems), hint="Fix code.paths, then bench_setup again.")
        if open_now:
            return _reconfigure(store, held, path, current, text, cfg, slower)
        os.makedirs(store.files(name), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        store.remember(name, ws.root)
        migrate.forget_exclude(ws.root)
        steps.append({"step": "config", "ok": True, "path": path, "files": len(ws.expand(list(cfg.code_paths))),
                      "bench_dir": store.files(name), **({"moved_to": moved_to} if moved_to else {})})
    b = Bench.open(store, name, ws.root)
    if open_now:
        raise BenchError(f"{name} has a campaign open ({b.active()})",
                         hint="bench_setup(fields=...) changes how it builds or runs within it; "
                              "bench_try(rebaseline=true) measures the best again; bench_decide(action='end') "
                              "closes it.")
    if STEPS.index(from_step) <= STEPS.index("doctor"):
        found = doctor(store, b.ws, b.cfg)
        steps.append({"step": "doctor", **found})
        if not found["ok"]:
            failed = "; ".join(f"{c['check']}: {c['detail']}" for c in found["checks"] if not c["ok"])
            return replies.failure(BenchError(f"the setup stopped at the doctor: {failed}",
                                              hint="Fix what it names, then set up again from the doctor."),
                                   next=replies.proposal("bench_setup", name=name, from_step="doctor"),
                                   fields={"bench": name, "stopped_at": "doctor", "steps": steps})
    return _baseline(b, steps)


def _relocate(store: BenchStore, name: str, where: str) -> str:
    """Move the bench *name* to *where*/<name> before it is set up there: where its jobs
    write, for a scheduler whose nodes do not see MIMIR's state. Refused while a campaign
    is open, whose records name the trials where they are."""
    where = os.path.expanduser(where.strip())
    if not os.path.isabs(where):
        raise BenchError(f"store_dir must be an absolute path: {where!r}",
                         hint="Name a directory the compute nodes see and write to (cluster_node_profile's "
                              "paths_seen, or a job's own check).")
    if os.path.isfile(store.config_path(name)):
        held = Bench.open(store, name)
        if held.active() and held.campaign().get("status") in ("active", "measuring"):
            raise BenchError(f"{name} has a campaign open ({held.active()}): it stays where it is",
                             hint="bench_decide(action='end') closes it; then bench_setup(store_dir=...) moves "
                                  "the bench and opens a campaign there.")
    try:
        os.makedirs(where, exist_ok=True)
        probe = os.path.join(where, f".mimir-write-{os.getpid()}")
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
    except OSError as exc:
        raise BenchError(f"store_dir {where} is not writable here: {exc}") from exc
    return store.relocate(name, where)


# What bench.toml may change while a campaign is open: how the bench builds, runs and where,
# which a rebaseline then measures the best under; its budget and what it keeps, which ask
# for nothing. What is measured and how it is judged (code, cases, check, goal) may not: the
# reference and the trials so far would mean something else.
REBASELINED_BY = ("build", "run", "target")
FREE_IN_A_CAMPAIGN = ("budget", "keep_outputs")
_TABLE_OF = {"code_paths": "code"}


def _changes(old: BenchConfig, new: BenchConfig, tables: list[str]) -> dict[str, object]:
    """``{"run.cmd": its new value}`` for each key of *tables* that differs, None for one gone."""
    out: dict[str, object] = {}
    for table in tables:
        before, after = ({} if t is None else asdict(t) for t in (getattr(old, table), getattr(new, table)))
        out.update({f"{table}.{k}": after.get(k) for k in {**before, **after} if before.get(k) != after.get(k)})
    return out


def _counts(changes: dict[str, object]) -> bool:
    """Whether what *changes* gives or costs belongs to the campaign's gain: another build or
    another command is an improvement like an edit, as long as the same machine is timed in
    the same way. Another target or time source moves the scale; draws and phases, nothing."""
    moved = set(changes) - {"run.repeat", "run.phases"}
    return bool(moved) and all(k.startswith("build.") or k == "run.cmd" for k in moved)


def _reconfigure(store: BenchStore, b: Bench, path: str, current: str, text: str, cfg: BenchConfig,
                 slower: bool) -> dict:
    """bench.toml changed while bench *b*'s campaign is open: written, and when how it builds
    or runs changed, checked by the doctor and the best measured again under it (``_rebase``,
    which reads the campaign's ``reconfiguring``, so that a job settled later finds it); the
    text as it was comes back when either fails, or when the best is worse under it and not
    *slower* (``_settle``)."""
    changed = [_TABLE_OF.get(f, f) for f in BenchConfig.__dataclass_fields__ if getattr(b.cfg, f) != getattr(cfg, f)]
    fixed = [t for t in changed if t not in REBASELINED_BY + FREE_IN_A_CAMPAIGN]
    if fixed:
        raise BenchError(f"{b.name} has a campaign open, and {', '.join(fixed)} cannot change in it",
                         hint="Only build, run, target, budget and keep_outputs change within a campaign; "
                              "bench_decide(action='end') closes it to measure something else.")
    if b.campaign().get("status") == "measuring" or b.campaign().get("pending") is not None:
        raise BenchError(f"{b.name} is measuring", hint="bench_status(what='trial') settles it first.")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    steps: list[dict] = [{"step": "config", "ok": True, "path": path, "changed": changed}]
    changes = _changes(b.cfg, cfg, [t for t in changed if t in REBASELINED_BY])
    if not changes:
        return replies.success({"bench": b.name, "steps": steps}, why="written: nothing to measure again")
    b = Bench.open(store, b.name, b.ws.root)
    found = doctor(store, b.ws, b.cfg)
    steps.append({"step": "doctor", **found})
    if not found["ok"]:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(current)
        failed = "; ".join(f"{c['check']}: {c['detail']}" for c in found["checks"] if not c["ok"])
        return replies.failure(BenchError(f"the doctor refused the change: {failed}",
                                          hint="bench.toml is as it was; fix what it names and call again."),
                               fields={"bench": b.name, "stopped_at": "doctor", "steps": steps})
    b.save_campaign({**b.campaign(), "reconfiguring": {
        "before": current, "configured": sorted({k.split(".")[0] for k in changes}), "counted": _counts(changes),
        "slower": slower}})
    said = ", ".join(f"{k} {'removed' if v is None else f'= {_clipped(v)}'}" for k, v in changes.items())
    try:
        answer = try_trial(store, b.name, f"rebaseline: {said}", rebaseline=True)
    except BenchError:
        _config_settled(b, kept=False)
        raise
    return {**answer, "steps": steps}


def _clipped(value: object, limit: int = 160) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _config_settled(b: Bench, kept: bool) -> bool:
    """The rebaseline a change of bench.toml asked for has settled: the text as it was is
    dropped when it was *kept*, written back otherwise; whether it was written back."""
    rec = b.campaign()
    if "reconfiguring" not in rec:
        return False
    if not kept:
        with open(b.store.config_path(b.name), "w", encoding="utf-8") as fh:
            fh.write(rec["reconfiguring"]["before"])
    b.save_campaign({k: v for k, v in rec.items() if k != "reconfiguring"})
    return not kept


def _baseline(b: Bench, steps: list[dict]) -> dict:
    """Trial 0 of a new campaign, started: measured at once here, or submitted and
    finished when its job has ended (``settle``)."""
    no_profile_running(b)
    # The stamp resolves to the second, and a setup retried within it would reopen the
    # campaign that just failed: a suffix keeps each one its own, and the order.
    stamp = cid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    n = 2
    while os.path.exists(b.store.campaign(b.name, cid)):
        cid, n = f"{stamp}-{n}", n + 1
    os.makedirs(b.store.campaign(b.name, cid))
    write_json(os.path.join(b.dir(), "active.json"), {"campaign": cid})
    files = snapshots.take(b.ws, b.store.blobs(b.name), b.tracked())
    snapshots.save(os.path.join(b.trial_dir(0), "manifest.json"), files, trial=0)
    b.save_campaign({"id": cid, "status": "measuring", "started": _now(), "workspace": b.ws.root,
                     "outside": outside_state(b.ws, list(b.cfg.code_paths))})
    try:
        record = _start(b, 0, b.trial_dir(0))
    except BenchError:
        _close(b, cid, "failed")
        raise
    if record["outcome"] == "pending":
        _write_record(b, 0, {**record, "steps": steps})
        return _pending(b, record, why="the baseline's job is submitted; its answer comes when it ends")
    return _finish_baseline(b, record, steps)


def _finish_baseline(b: Bench, record: dict, steps: list[dict]) -> dict:
    """The baseline measured: checked against its own outputs, which become the reference,
    its draws' spread the noise, and the campaign open with it as the best."""
    cid = b.active()

    def stop(step: str, hint: str, cause: str, **fields: object) -> dict:
        _write_record(b, 0, {**record, "verdict": "failed", "stopped_at": step})
        _close(b, cid, "failed")
        return replies.failure(BenchError(f"the setup stopped at the {step}: {cause}", hint=hint),
                               next=replies.proposal("bench_setup", name=b.name, from_step="build"),
                               fields={"bench": b.name, "stopped_at": step,
                                       "steps": [*steps, {"step": step, "ok": False, "cause": cause, **fields}]})

    if record["outcome"] == "build_failed":
        return stop("build", "Fix the build, then set up again from the build.", record["cause"],
                    **record.get("build", {}), stderr_tail=record.get("stderr_tail", ""))
    steps.append({"step": "build", "ok": True, **record.get("build", {})})
    if record["outcome"] == "gpu_preflight":
        return stop("run", "The job held fewer GPUs than [target] gpus asks: check the partition and its "
                           "GPU request (gres, or the queue's own) before the code.", record["cause"])
    if record["outcome"] != "measured":
        return stop("run", "Fix the run, then set up again from the build.", record.get("cause") or record["outcome"],
                    outcome=record["outcome"], stderr_tail=record.get("stderr_tail", ""))
    primary = b.cfg.goal.metric
    if primary not in record["values"]:
        return stop("run", f"[goal] names a metric the run measures, or the run prints {primary}=<value>.",
                    f"the baseline measured no {primary}: it has {', '.join(sorted(record['values']))}")
    steps.append({"step": "run", "ok": True, "values": record["values"]})
    record = check_trial(b, record, _baseline_reference(b), None)
    if record["outcome"] != "measured":
        return stop("check", "The baseline fails its own check, its last draw against its first: the code does "
                             "not give the same answer twice (bound the error with of_baseline, which reads "
                             "that spread) or the check is wrong.",
                    record["cause"], checks=record["checks"])
    steps.append({"step": "check", "ok": True, "cases": len(record["checks"])})
    ref = b.reference_dir()
    outputs = os.path.join(b.trial_dir(0), "outputs")
    if os.path.isdir(outputs):
        shutil.copytree(outputs, os.path.join(ref, "outputs"), dirs_exist_ok=True)
    machine = record.get("machine") or local_machine()
    snapshots.save(os.path.join(ref, "manifest.json"), b.files(0), campaign=cid)
    write_json(os.path.join(ref, "machine.json"), machine, indent=2)
    steps.append({"step": "reference", "ok": True, "dir": ref})
    noise = measure.noise(record["draws"].get(primary, []))
    margin = _margins(b, record)[primary]
    warnings = ([f"the baseline's draws spread {noise:.0%}: a gain smaller than that cannot be told from noise"]
                if noise > NOISE_CEILING else [])
    code = [b.ws.path(f) for f in b.ws.expand(list(b.cfg.code_paths))]
    if rebuild := build_trace.rebuild_note(b.ws.root, code, float(record.get("build", {}).get("duration_s") or 0)):
        warnings.append(rebuild)
    if unverified := _gpu_warning(b, record.get("machine") or {}):
        warnings.append(unverified)
    if clock := measure.clock_warning(record.get("cases") or [], primary):
        warnings.append(clock)
    if load := measure.load_warning(record.get("cases") or []):
        warnings.append(load)
    measured_s = sum(sum(d.get("wall_s", 0.0) for d in c.get("draws") or []) for c in record.get("cases") or [])
    if unread := uncompared.warning(b.ws, b.cfg, b.trial_dir(0)):
        warnings.append(unread)
    if cost := measure.build_warning(float(record.get("build", {}).get("duration_s") or 0), measured_s):
        warnings.append(cost)
    if (held := tree_bytes(os.path.join(ref, "outputs"))) > REFERENCE_WARN_BYTES:
        warnings.append(f"the reference's outputs take {held / 1024**3:.1f} GB: every trial writes as much and its "
                        "fields are compared with them on this machine. Smaller cases, or fewer fields written, "
                        "make each trial cheaper")
    phases = measure.phases(record.get("cases") or [])
    if b.cfg.run.phases and not phases:
        warnings.append("run.phases.regex found no phase in the run's output: no trial will say where its time moved")
    steps.append({"step": "baseline", "ok": True, "value": record["values"][primary],
                  **({"phases": phases} if phases else {}), "noise_pct": round(noise * 100, 2),
                  "margin_pct": round(margin * 100, 2), "draws": record["draws"].get(primary)})
    b.save_campaign({**b.campaign(), "status": "active", "machine": machine, "noise": noise, "margin": margin,
                     "baseline": record["values"]})
    _write_record(b, 0, {**record, "verdict": "baseline", "kind": "baseline"})
    write_json(os.path.join(b.campaign_dir(), "best.json"),
               {"trial": 0, "values": record["values"], "draws": record["draws"]}, indent=2)
    b.write_ledger([_row(record, "baseline", "baseline", None, "the baseline")])
    outside_left(b)
    _seal(b)
    steps.append({"step": "campaign", "ok": True, "campaign": cid})
    return replies.success({"bench": b.name, "campaign": cid, "trial": 0, "steps": steps,
                            "baseline": {"value": record["values"][primary], "unit": _unit(primary)},
                            "machine": _machine_said(machine, True)},
                           next=replies.proposal("bench_try", name=b.name, note="<what this trial changes>"),
                           warnings=warnings, why="the baseline is measured; edit code.paths, then try")


# ── where a trial runs ───────────────────────────────────────────────────────

def _watcher(b: Bench, number: int) -> dict:
    """The handle the client polls for a trial on a scheduler: ``bench_status(what='trial')``
    until it settles, ``bench_decide(action='stop')`` to cancel it."""
    status = jobs.op("bench_status", name=b.name, what="trial", trial=number, campaign=b.active())
    return jobs.descriptor(server="bench", kind="bench-trial", job_key=f"bench-{b.name}-{b.active()}-{number}",
                           run_dir=b.trial_dir(number), status_op=status, summary_op=status,
                           cancel_op=jobs.op("bench_decide", name=b.name, action="stop"))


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


def no_profile_running(b: Bench) -> None:
    """Refuse what would build beside a profile's job: both build the same tree."""
    held = b.profiling() or {}
    if held.get("state") == "running" and cluster.state(held["jobs"]) == "running":
        raise BenchError(f"a profile of {b.name} is running on the nodes, and builds the same files",
                         hint=f"lab_profile(name={b.name!r}, job={held['key']!r}) reads it once its job ends; "
                              "with cancel=true it is cancelled.")


def _start(b: Bench, number: int, reference_dir: str) -> dict:
    """Trial *number* measured here (its record), or submitted (``outcome`` pending, its jobs)."""
    if b.cfg.target.local:
        return run_trial(b, number)
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": _now()}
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


def _collected(b: Bench, pending: dict) -> dict:
    """A submitted trial's record once its jobs ended, shaped as one measured here."""
    got = cluster.collect(b.ws, b.cfg, b.trial_dir(pending["trial"]), pending["jobs"], pending["draws_asked"],
                          bench_dir=b.dir())
    record = {**pending, **got, **({"build": pending["build"]} if pending.get("build") else {})}
    if got["outcome"] == "ran":
        values, series = measure.reduce(got["cases"])
        record.update(values=values, draws=series, outcome="measured")
    return record


def _pending(b: Bench, record: dict, *, why: str) -> dict:
    job = record["jobs"][-1]
    return replies.success({"bench": b.name, "trial": record["trial"], "state": "running",
                            "jobs": [{k: j[k] for k in ("id", "plan", "log")} for j in record["jobs"]],
                            jobs.LAUNCHED: _watcher(b, record["trial"]),
                            **({"node_view": job["node_view"]} if job.get("node_view") else {})},
                           warnings=["leave code.paths as it is until the trial settles: the job builds or "
                                     "runs the files as they are when it starts"],
                           why=why)


def _machine_said(machine: dict, same: bool) -> dict:
    gpus = machine.get("gpus_allocated")
    return {"host": machine.get("host"), **({"gpus_allocated": gpus} if gpus is not None else {}),
            **({"clock": machine["power"]} if machine.get("power") else {}), "same_as_baseline": same}


def _gpus_said(machine: dict) -> str:
    gpus = machine.get("gpus_allocated")
    return f"{gpus} GPU" if gpus is not None else "GPUs not stated"


def _gpu_warning(b: Bench, machine: dict) -> str:
    """Said when [target] asks GPUs and nothing on the node stated the job held them."""
    if b.cfg.target.local or not b.cfg.target.gpus or machine.get("gpus_allocated") is not None:
        return ""
    return (f"the job's GPUs are not verified: {b.cfg.target.gpus} asked, the node shows {len(machine.get('gpus') or [])}, "
            "and the scheduler states none for the job. Check in the run's log that the code ran on a GPU")


def _unit(metric: str) -> str:
    return "s" if metric.endswith("_s") else ""


def _row(record: dict, verdict: str, kind: str, incumbent: int | None, why: str, note: str = "") -> dict:
    return {"trial": record["trial"], "at": _now(), "note": note, "verdict": verdict, "kind": kind,
            "incumbent": incumbent, "values": record.get("values", {}), "why": why,
            "feasible": record.get("outcome") == "measured",
            **{k: record[k] for k in ("node_hours", "configured", "counted") if k in record}}


def _write_record(b: Bench, number: int, record: dict) -> None:
    write_json(os.path.join(b.trial_dir(number), "trial.json"), record, indent=2)


def _close(b: Bench, cid: str, status: str) -> None:
    rec = b.campaign(cid) or {"id": cid}
    b.save_campaign({**rec, "status": status, "ended": _now()})
    write_json(os.path.join(b.dir(), "last.json"), {"campaign": cid})
    with contextlib.suppress(OSError):
        os.remove(os.path.join(b.dir(), "active.json"))
    exec_seals.unseal(_seal_key(b))


def _seal_key(b: Bench) -> str:
    return f"bench-{workspace_id(b.ws.root)}-{b.name}"


def _seal(b: Bench) -> None:
    """Refuse running the program the run command names, while the campaign is open."""
    try:
        argv = runner.render(b.cfg.run.cmd, _command_values(b.ws, b.cfg))
    except BenchError:
        return
    program = ""
    for arg in argv:
        with contextlib.suppress(BenchError):
            if not arg.startswith("-") and os.path.isfile(candidate := b.ws.path(b.ws.rel(arg))):
                program = candidate
                break
    if not program:
        return
    exec_seals.seal(SEAL_OWNER, _seal_key(b), [program],
                    refusal="Running the program under a bench campaign directly is a measurement outside the ratchet.",
                    hint=f"bench_try(name={b.name!r}) runs it, builds it and judges it. bench_decide(name={b.name!r}, "
                         "action='end') closes the campaign and lifts this.",
                    measured=[b.ws.path(f) for f in b.ws.expand(list(b.cfg.code_paths))])


# ── a trial ──────────────────────────────────────────────────────────────────

def _open_campaign(b: Bench) -> dict:
    rec = b.campaign()
    if rec.get("status") == "measuring":
        raise BenchError(f"{b.name}'s baseline is still running",
                         hint=f"bench_status(name={b.name!r}, what='trial') settles it once its job ends.")
    if rec.get("status") != "active":
        raise BenchError(f"{b.name} has no campaign open",
                         hint=f"bench_setup(name={b.name!r}, from_step='build') measures a baseline and opens one.")
    return rec


def _objectives(cfg: BenchConfig) -> list[dict]:
    return [{"metric": cfg.goal.metric, "goal": cfg.goal.direction}, *cfg.goal.also]


def _margins(b: Bench, best: dict) -> dict[str, float]:
    """Each objective's margin, read on the draws of *best* (a trial's record or best.json):
    it follows the best as trials are kept, and each objective moves by its own noise."""
    return measure.margins(best.get("draws") or {}, [o["metric"] for o in _objectives(b.cfg)], MIN_IMPROVEMENT)


def _ceiling_said(b: Bench, best: dict, files: dict) -> str | None:
    """Amdahl's bound on an edit, from the best's profile, for a single time to minimise."""
    objectives = _objectives(b.cfg)
    if len(objectives) != 1 or objectives[0]["goal"] != "min" or objectives[0]["metric"] not in NOISY_METRICS:
        return None
    before = b.files(best["trial"])
    changed = snapshots.changed(before, files)
    return ceiling.warning(b.profile(best["trial"]), changed, [f for f, sha in before.items() if sha], b.ws.root,
                           _margins(b, best)[objectives[0]["metric"]])


# The ledger's kinds of a row that measured the best as the base of what follows, not a
# change: the campaign's start and each rebaseline.
BASE_KINDS = ("baseline", "rebaseline")


def _is_base(row: dict) -> bool:
    """Whether *row* measured the best's files rather than a change: the start, or a
    rebaseline, settled or not."""
    return row.get("kind") in BASE_KINDS or bool(row.get("rebaseline"))


def try_trial(store: BenchStore, name: str, note: str, rebaseline: bool = False) -> dict:
    """Snapshot code.paths, build, run, check and judge against the best; on a scheduler,
    submit and judge when ``settle`` finds the job ended. With *rebaseline*, measure the
    best's files again as the base the next trials are judged on (``_rebase``): on another
    machine, with the clock or the files outside code.paths as they are now."""
    b = Bench.open(store, name)
    rec = _open_campaign(b)
    if rec.get("pending") is not None:
        raise BenchError(f"trial {rec['pending']} is still running",
                         hint=f"bench_status(name={name!r}, what='trial') settles it once its job ends; "
                              "bench_decide(action='stop') cancels it.")
    no_profile_running(b)
    with store.lock(name):
        rows = b.ledger()
        used = sum(1 for r in rows if not _is_base(r))
        if not rebaseline and b.cfg.budget.max_trials is not None and used >= b.cfg.budget.max_trials:
            raise BenchError(f"the budget of {b.cfg.budget.max_trials} trials is spent",
                             hint="bench_decide(action='end') closes the campaign; a larger [budget] needs a new setup.")
        hours = sum(r.get("node_hours") or 0.0 for r in rows)
        if b.cfg.budget.max_node_hours is not None and hours >= b.cfg.budget.max_node_hours:
            raise BenchError(f"the budget of {b.cfg.budget.max_node_hours} node-hours is spent ({hours:.3g} used)",
                             hint="bench_decide(action='end') closes the campaign; a larger [budget] needs a new setup.")
        number = max(r["trial"] for r in rows) + 1
        best = b.best()
        files = snapshots.take(b.ws, store.blobs(name), b.tracked(b.files(best["trial"])))
        if rebaseline and files != b.files(best["trial"]):
            raise BenchError("a rebaseline measures the best again, and code.paths holds other files",
                             hint=f"bench_decide(name={name!r}, action='revert') puts the best back; "
                                  "bench_try without rebaseline judges the edit.")
        note = note or ("rebaseline" if rebaseline else "")
        snapshots.save(os.path.join(b.trial_dir(number), "manifest.json"), files, trial=number, note=note)
    warnings = []
    if not rebaseline and files == b.files(best["trial"]):
        warnings.append("code.paths holds exactly the best's files: this trial measures the noise")
    elif not rebaseline and (said := _ceiling_said(b, best, files)):
        warnings.append(said)
    incumbent = best["trial"]
    not_run = {"trial": number, "outcome": "not_run", "values": {}}
    if b.cfg.target.local:
        machine = local_machine()
        write_json(os.path.join(b.trial_dir(number), "machine.json"), machine, indent=2)
        if not rebaseline and (why := _not_comparable_here(b, rec, machine)):
            return _settle(b, rec, not_run, "incomparable", "machine", incumbent, note, warnings, why)
    if not rebaseline and (moved := _outside_moved(rec.get("outside"), outside_state(b.ws, list(b.cfg.code_paths)))):
        return _settle(b, rec, not_run, "incomparable", "outside", incumbent, note, warnings,
                       f"files outside code.paths changed since the last run ({', '.join(moved[:10])}): "
                       "put them back, or rebaseline to measure against them")
    record = _start(b, number, b.reference_dir())
    if record["outcome"] == "pending":
        b.save_campaign({**b.campaign(), "pending": number})
        _write_record(b, number, {**record, "note": note, "incumbent": incumbent, "warnings": warnings,
                                  **({"rebaseline": True} if rebaseline else {})})
        return _pending(b, record, why=f"the {'rebaseline' if rebaseline else 'trial'}'s job is submitted; "
                                       "its answer comes when it ends")
    if rebaseline:
        return _rebase(b, rec, record, incumbent, note, warnings)
    return _judge(b, rec, record, incumbent, note, warnings)


def _not_comparable_here(b: Bench, rec: dict, machine: dict) -> str:
    """Why a trial timed on *machine* cannot be held against the base; "" when it can."""
    base = rec.get("machine") or {}
    if machine.get("machine_signature") != base.get("machine_signature"):
        return (f"this machine ({machine.get('host')}) is not the base's ({base.get('host')}): run where the base "
                "ran, or rebaseline here (bench_try(rebaseline=true))")
    pinned = base.get("power")
    if b.cfg.goal.metric in NOISY_METRICS and pinned and machine.get("power") and machine["power"] != pinned:
        return (f"the clock is set otherwise than for the base (now {machine['power']}, then {pinned}): a governor "
                "or turbo switched moves the time as much as an edit; set it back, or rebaseline "
                "(bench_try(rebaseline=true))")
    return ""


def _held_to(b: Bench, rec: dict) -> dict:
    """The values ``of_baseline`` reads: the base's (the baseline, or the last rebaseline),
    with the norms' run-to-run spread measured when the campaign started."""
    start = rec.get("baseline") or {}
    if not rec.get("base"):
        return start
    values = (read_json(os.path.join(b.trial_dir(rec["base"]), "trial.json"), {}) or {}).get("values") or {}
    return {**values, **{n: start[n] for n in runner.NORMS if n in start}}


def _rebase(b: Bench, rec: dict, record: dict, incumbent: int, note: str, warnings: list[str]) -> dict:
    """A rebaseline measured: checked against the campaign's reference as a trial is, so the
    answer cannot drift from where the campaign started, then the best and the base the
    next trials are judged on, with the machine it ran on. One that fails leaves the base
    as it was, and so does a configuration the best is worse under, on the base's own
    machine, unless it was asked to stay (``_reconfigure``)."""
    change = rec.get("reconfiguring") or {}
    if change:
        record = {**record, "configured": change["configured"]}
    if record["outcome"] == "measured":
        record = check_trial(b, record, b.reference_dir(), _held_to(b, rec))
    if record["outcome"] != "measured":
        return _settle(b, rec, record, "reject", record["outcome"], incumbent, note, warnings,
                       "the rebaseline did not measure the best's answer: " + (record.get("cause") or record["outcome"])
                       + "; the base is unchanged", rebaseline=True)
    machine = record.get("machine") or read_json(os.path.join(b.trial_dir(record["trial"]), "machine.json"), {}) or {}
    counted = bool(change.get("counted")) and not (machine and _not_comparable_here(b, rec, machine))
    if counted:
        record["counted"] = True
    if counted and not change["slower"] and (worse := _against(b, b.best(), record).worse):
        return _settle(b, rec, record, "reject", "regressed", incumbent, note, warnings,
                       f"the best is worse on {', '.join(worse)} under this configuration, beyond the margin; "
                       "bench_setup(..., slower=true) keeps it anyway", rebaseline=True)
    b.save_campaign({**b.campaign(), "base": record["trial"], **({"machine": machine} if machine else {})})
    for said in (_gpu_warning(b, machine), measure.clock_warning(record.get("cases") or [], b.cfg.goal.metric),
                 measure.load_warning(record.get("cases") or [])):
        if said:
            warnings.append(said)
    return _settle(b, rec, record, "baseline", "rebaseline", incumbent, note, warnings,
                   "the best measured again: the next trials are judged against it"
                   + (", and what the configuration changed counts in the gain" if counted else ""), rebaseline=True)


@dataclass(frozen=True)
class _Judged:
    """Values held against the best's: the ratchet's verdict, the objectives bettered and
    worsened, the primary's margin, and whether its median moved past that margin."""

    verdict: str | None
    better: list[str]
    worse: list[str]
    margin: float
    moved: bool


def _against(b: Bench, best: dict, record: dict) -> _Judged:
    """*record*, measured and checked, against *best*, by the margins and the rank test."""
    primary, direction = b.cfg.goal.metric, b.cfg.goal.direction
    margins = _margins(b, best)
    new, old = record["draws"].get(primary, []), best.get("draws", {}).get(primary, [])
    ranks = ((better_by_rank(new, old, direction), better_by_rank(old, new, direction))
             if min(len(new), len(old)) >= RANK_MIN_DRAWS else (None, None))
    verdict, better, worse = objectives_verdict(True, record["values"], best.get("values"), _objectives(b.cfg),
                                                margins, ranks=ranks)
    value, held = record["values"].get(primary), best.get("values", {}).get(primary)
    moved = value is not None and held is not None and abs(value - held) > abs(held) * margins[primary]
    return _Judged(verdict, better, worse, margins[primary], moved)


def _judge(b: Bench, rec: dict, record: dict, incumbent: int, note: str, warnings: list[str]) -> dict:
    """A measured trial checked and judged against the best."""
    best = b.best()
    primary = b.cfg.goal.metric
    there = record.get("machine")
    if there and there.get("machine_signature") != (rec.get("machine") or {}).get("machine_signature"):
        return _settle(b, rec, record, "incomparable", "machine", incumbent, note, warnings,
                       f"the node ({there.get('host')}, {there.get('cpu_model')}, {_gpus_said(there)}) "
                       f"is not the base's kind ({(rec.get('machine') or {}).get('cpu_model')}, "
                       f"{_gpus_said(rec.get('machine') or {})}): pin [target] constraint, or rebaseline "
                       "(bench_try(rebaseline=true))")
    if record["outcome"] == "measured":
        record = check_trial(b, record, b.reference_dir(), _held_to(b, rec))
    if record["outcome"] != "measured":
        return _settle(b, rec, record, "reject", record["outcome"], incumbent, note, warnings, record.get("cause", ""))
    if unverified := _gpu_warning(b, record.get("machine") or {}):
        warnings.append(unverified)
    if clock := measure.clock_warning(record.get("cases") or [], primary):
        warnings.append(clock)
    if load := measure.load_warning(record.get("cases") or []):
        warnings.append(load)
    held = _against(b, best, record)
    kind = {"accept": "improved", "tradeoff": "tradeoff"}.get(
        held.verdict or "", "regressed" if held.worse else "overlapping" if held.moved else "within_margin")
    why = {"improved": f"better than the best by more than the {held.margin:.1%} margin",
           "tradeoff": f"better on {', '.join(held.better)}, worse on {', '.join(held.worse)}",
           "regressed": f"worse than the best beyond the margin on {', '.join(held.worse)}",
           "overlapping": f"the median moved past the {held.margin:.1%} margin, but the draws overlap the best's too "
                          f"much to tell it from noise ({len(record['draws'].get(primary, []))} draws): a larger "
                          "run.repeat (bench_setup) would settle it",
           "within_margin": f"within the {held.margin:.1%} margin of the best"}[kind]
    if held.verdict == "accept" and (grew := measure.memory_warning(record["values"], best.get("values") or {}, primary)):
        warnings.append(grew)
    return _settle(b, rec, record, held.verdict or "reject", kind, incumbent, note, warnings, why)


# What a submitted trial's job ending without a measurement is called.
_DID_NOT_RUN = ("build_failed", "crashed", "timeout", "no_time", "gpu_preflight", "lost")


def _jobs_ended(held: dict) -> None:
    """Write a settled trial's ending beside each of its submissions, for the client's scan.

    A trial settled before its jobs' directories said so would read as running there."""
    word = (held.get("answer") or {}).get("state")
    cluster.settled(held.get("jobs") or [], word if jobs.is_terminal(word) else "unknown")


def settle(store: BenchStore, name: str, number: int | None = None, campaign_id: str = "") -> dict:
    """Trial *number* (default: the one running) of *campaign_id* (default: the open one, else
    the last) as it stands: ``state`` running while its job is queued or running; once it
    ended, read back and judged, once (a later call answers the same). A closed campaign's
    trial is only read back: closing it stopped what was running."""
    b = Bench.open(store, name)
    rec = b.campaign()
    if not rec or (campaign_id and campaign_id != b.active()):
        cid = campaign_id or b.last()
        held = read_json(os.path.join(b.trial_dir(number, cid), "trial.json"), {}) if cid and number is not None else {}
        if held:
            _jobs_ended(held)
            return held.get("answer") or replies.success({"bench": name, "trial": number, "state": "done",
                                                          "outcome": held.get("outcome")})
        if campaign_id:
            raise BenchError(f"no trial {number} in campaign {campaign_id}")
        raise BenchError(f"{name} has no campaign open, so no trial to settle")
    if number is None:
        number = 0 if rec.get("status") == "measuring" else rec.get("pending")
    if number is None:
        raise BenchError(f"{name} has no trial running", hint="bench_status(what='trials') lists the settled ones.")
    path = os.path.join(b.trial_dir(number), "trial.json")
    with store.lock(name):
        held = read_json(path, {}) or {}
        if not held:
            raise BenchError(f"no trial {number} in campaign {b.active()}")
        if held.get("outcome") == "pending" and cluster.state(held["jobs"]) != "running":
            write_json(path, {**held, "outcome": "collecting"}, indent=2)
            go = True
        else:
            go = False
    if not go:
        if held.get("outcome") in ("pending", "collecting") and not held.get("answer"):
            return replies.success({"bench": name, "trial": number, "state": "running",
                                    "jobs": [{k: j[k] for k in ("id", "plan", "log")} for j in held["jobs"]]})
        _jobs_ended(held)
        if held.get("answer"):
            return held["answer"]
        return replies.success({"bench": name, "trial": number, "state": "done", "verdict": held.get("verdict"),
                                "kind": held.get("kind"), "values": held.get("values")}, why=held.get("why", ""))
    record = _collected(b, held)
    if record.get("machine"):
        write_json(os.path.join(b.trial_dir(number), "machine.json"), record["machine"], indent=2)
    if number == 0:
        answer = _finish_baseline(b, record, list(held.get("steps") or []))
    else:
        rec = {k: v for k, v in b.campaign().items() if k != "pending"}
        b.save_campaign(rec)
        warnings = list(held.get("warnings") or [])
        if b.cfg.target.build_on != "login" and snapshots.differing(b.ws, b.files(number)):
            warnings.append("code.paths changed while the job ran: it built what was on disk when it started, "
                            "which may not be the trial's snapshot")
        settle_with = _rebase if held.get("rebaseline") else _judge
        answer = settle_with(b, rec, record, held.get("incumbent", 0), held.get("note", ""), warnings)
    answer = {**answer, "state": "crashed" if record["outcome"] in _DID_NOT_RUN else "done"}
    settled = read_json(path, {}) or {}
    write_json(path, {**settled, "answer": answer}, indent=2)
    return answer


def _settle(b: Bench, rec: dict, record: dict, verdict: str, kind: str, incumbent: int, note: str,
            warnings: list[str], why: str, rebaseline: bool = False) -> dict:
    primary = b.cfg.goal.metric
    best = b.best()
    _write_record(b, record["trial"], {**record, "verdict": verdict, "kind": kind, "why": why, "note": note})
    with b.store.lock(b.name):
        rows = b.ledger()
        rows.append({**_row(record, verdict, kind, incumbent, why, note), **({"rebaseline": True} if rebaseline else {})})
        b.write_ledger(rows)
        if verdict in ("accept", "baseline"):
            write_json(os.path.join(b.campaign_dir(), "best.json"),
                       {"trial": record["trial"], "values": record["values"], "draws": record["draws"]}, indent=2)
        if record.get("outcome") != "not_run":
            outside_left(b)
        if _config_settled(b, kept=verdict == "baseline"):
            why += "; bench.toml is as it was before the change"
    _prune(b)
    value, base = record.get("values", {}).get(primary), best.get("values", {}).get(primary)
    out = {"bench": b.name, "trial": record["trial"], "verdict": verdict, "kind": kind,
           "feasible": record.get("outcome") == "measured", "value": value, "unit": _unit(primary),
           "delta_pct": round((value - base) / base * 100, 2) if isinstance(value, (int, float)) and base else None,
           "noise_pct": round(measure.noise(best.get("draws", {}).get(primary, [])) * 100, 2),
           "best": campaign_gain(b, rec, b.best() or best)["best"],
           "machine": _machine_said(read_json(os.path.join(b.trial_dir(record["trial"]), "machine.json"), {}) or {},
                                    kind != "machine")}
    if phases := measure.phases(record.get("cases") or []):
        out["phases"] = measure.phases_moved(phases, _phases_of(b, best.get("trial")))
    if record.get("stderr_tail"):
        out["stderr_tail"] = record["stderr_tail"]
    if (used := b.store.usage(b.name)["bytes"]) > WARN_BYTES:
        warnings.append(f"the bench takes {used / 1024**3:.1f} GB under {b.store.dir}: MIMIR_BENCH_DIR or "
                        "MIMIR_STATE_HOME moves it, bench_status(what='usage') details it, "
                        "bench_decide(action='clean') drops the closed campaigns")
    nxt = {"accept": replies.proposal("bench_try", name=b.name, note="<the next change>"),
           "reject": replies.proposal("bench_decide", name=b.name, action="revert"),
           "tradeoff": replies.proposal("bench_decide", name=b.name, action="keep", trial=record["trial"],
                                        reason="<why the trade is worth it>"),
           "baseline": replies.proposal("bench_try", name=b.name, note="<the next change>"),
           }.get(verdict) if kind != "outside" else replies.proposal("bench_try", name=b.name, rebaseline=True)
    if rebaseline and verdict != "baseline":
        nxt = None
    return replies.success(out, next=nxt, warnings=warnings, why=why)


def _phases_of(b: Bench, trial: int | None) -> dict[str, float]:
    """The time of each phase *trial* printed, as ``run.phases`` reads them."""
    held = read_json(os.path.join(b.trial_dir(trial), "trial.json"), {}) if b.cfg.run.phases and trial is not None else {}
    return measure.phases((held or {}).get("cases") or [])


def _prune(b: Bench) -> None:
    """Drop the outputs ``keep_outputs`` does not keep: every trial's but the best's and the
    baseline's (``best``), every trial's (``none``), none (``all``)."""
    if b.cfg.keep_outputs == "all":
        return
    keep = {0, b.best().get("trial", 0), b.campaign().get("base", 0)} if b.cfg.keep_outputs == "best" else set()
    tdir = os.path.join(b.campaign_dir(), "trials")
    for n in os.listdir(tdir) if os.path.isdir(tdir) else []:
        if n.isdigit() and int(n) not in keep:
            shutil.rmtree(os.path.join(tdir, n, "outputs"), ignore_errors=True)


# ── decisions ────────────────────────────────────────────────────────────────

DECISIONS = ("keep", "revert", "judge", "apply", "stop", "end", "clean", "delete")


def restore_files(b: Bench, files: dict) -> list[str]:
    """code.paths back to *files*, a file it covers now and *files* lacks removed."""
    target = {**{f: None for f in b.ws.expand(list(b.cfg.code_paths))}, **files}
    return snapshots.restore(b.ws, b.store.blobs(b.name), target)


def _stop(b: Bench, number: int) -> list[str]:
    """Cancel trial *number*'s jobs: the ids cancelled. A failure to cancel raises."""
    held = read_json(os.path.join(b.trial_dir(number), "trial.json"), {}) or {}
    submitted = held.get("jobs") or []
    errors = cluster.cancel(submitted)
    if errors:
        raise BenchError(f"could not cancel trial {number}: {'; '.join(errors)}")
    _write_record(b, number, {**held, "outcome": "stopped"})
    return [j["id"] for j in submitted]


def _clean(b: Bench) -> dict:
    """Drop the closed campaigns but the open one and the last (their trials, reference and
    profiles), then the blobs no manifest left names."""
    keep = {b.active(), b.last()} - {""}
    cdir = os.path.join(b.dir(), "campaigns")
    removed: list[str] = []
    with b.store.lock(b.name):
        for cid in sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []:
            if cid in keep:
                continue
            for d in (b.campaign_dir(cid), b.store.reference(b.name, cid), b.lab("profiles", cid)):
                shutil.rmtree(d, ignore_errors=True)
            removed.append(cid)
    collected = b.store.gc(b.name)
    return replies.success({"bench": b.name, "removed": removed, "kept": sorted(keep),
                            "blobs_removed": collected["removed"], "freed_bytes": collected["freed_bytes"]},
                           why=f"{len(removed)} closed campaign(s) and {collected['removed']} unused blob(s) removed")


def _delete(store: BenchStore, name: str) -> dict:
    """Remove the bench *name* whole, refused while a campaign is open."""
    held = read_json(os.path.join(store.bench(name), "active.json"), {}) or {}
    if held.get("campaign"):
        raise BenchError(f"{name} has a campaign open",
                         hint=f"bench_decide(name={name!r}, action='end') closes it first.")
    if not os.path.isdir(store.bench(name)):
        raise BenchError(f"no bench named {name!r}", hint="bench_status() lists them.")
    return replies.success({"bench": name, "freed_bytes": store.remove(name)},
                           why="the bench and everything it kept are gone; the workspace's files are untouched")


def decide(store: BenchStore, name: str, action: str, trial: int | None = None, reason: str = "") -> dict:
    if action not in DECISIONS:
        raise BenchError(f"action is one of {', '.join(DECISIONS)}")
    if action == "delete":
        return _delete(store, name)
    b = Bench.open(store, name)
    if action == "clean":
        return _clean(b)
    rec = b.campaign()
    if action in ("stop", "end") and rec.get("status") == "measuring":
        stopped = _stop(b, 0)
        _close(b, rec["id"], "stopped")
        return replies.success({"bench": name, "stopped": 0, "jobs": stopped},
                               why="the baseline's jobs are cancelled and the campaign closed")
    rec = _open_campaign(b)
    if action == "stop":
        if rec.get("pending") is None:
            return replies.success({"bench": name, "running": None}, why="no trial is running")
        number = rec["pending"]
        held = read_json(os.path.join(b.trial_dir(number), "trial.json"), {}) or {}
        stopped = _stop(b, number)
        b.save_campaign({k: v for k, v in rec.items() if k != "pending"})
        return _settle(b, rec, {"trial": number, "outcome": "stopped", "values": {}}, "reject", "stopped",
                       held.get("incumbent", 0), held.get("note", ""), [f"cancelled: {', '.join(stopped) or 'nothing'}"],
                       "the trial was stopped before it ended", rebaseline=bool(held.get("rebaseline")))
    if rec.get("pending") is not None and action != "end":
        raise BenchError(f"trial {rec['pending']} is still running",
                         hint="bench_status(what='trial') settles it once its job ends; action='stop' cancels it.")
    rows = b.ledger()
    best = b.best()
    if action == "end":
        if rec.get("pending") is not None:
            _stop(b, rec["pending"])
            _config_settled(b, kept=False)
        gained = campaign_gain(b, rec, best)
        _close(b, rec["id"], "ended")
        return replies.success({"bench": name, "campaign": rec["id"], "trials": sum(1 for r in rows if not _is_base(r)),
                                "baseline": (rec.get("baseline") or {}).get(b.cfg.goal.metric), **gained},
                               why="the campaign is closed and the run command is free to run again")
    if action == "revert":
        changed = restore_files(b, b.files(best["trial"]))
        return replies.success({"bench": name, "restored_to": best["trial"], "files": changed},
                               next=replies.proposal("bench_try", name=name, note="<another change>"),
                               why="code.paths holds the best's files again")
    row = next((r for r in rows if r["trial"] == trial), None)
    if trial is None or row is None or _is_base(row):
        raise BenchError(f"{action} names a settled trial: trial={trial!r}",
                         hint="bench_status(name=..., what='trials') lists them.")
    if action == "apply":
        base = b.files(row["incumbent"] if row.get("incumbent") is not None else 0)
        current = snapshots.take(b.ws, store.blobs(name), b.tracked(b.files(trial)))
        merged, conflicts = snapshots.merge(store.blobs(name), base, current, b.files(trial),
                                            labels=("on disk", f"trial {trial}"))
        if conflicts:
            raise BenchError(f"trial {trial}'s edit overlaps what is on disk in {', '.join(conflicts)}",
                             hint="Nothing was written. bench_status(what='diff', trial=...) shows the edit to apply by hand.")
        changed = restore_files(b, merged)
        return replies.success({"bench": name, "applied": trial, "files": changed},
                               next=replies.proposal("bench_try", name=name, note=f"combine: trial {trial} + ..."),
                               why="the trial's edit is on the files beside what they held; measure the combination")
    if not reason.strip():
        raise BenchError(f"{action} records a judgement: give its reason")
    with store.lock(name):
        for r in rows:
            if r["trial"] == trial:
                r["judged"] = {"action": action, "reason": reason, "at": _now()}
        if action == "keep":
            held = read_json(os.path.join(b.trial_dir(trial), "trial.json"), {}) or {}
            if held.get("outcome") != "measured":
                raise BenchError(f"trial {trial} measured nothing to keep ({held.get('outcome')})")
            write_json(os.path.join(b.campaign_dir(), "best.json"),
                       {"trial": trial, "values": held["values"], "draws": held["draws"], "judged": reason}, indent=2)
        else:  # judge: the ratchet kept it, the judgement does not
            if best.get("trial") == trial:
                back = row.get("incumbent") or 0
                held = read_json(os.path.join(b.trial_dir(back), "trial.json"), {}) or {}
                write_json(os.path.join(b.campaign_dir(), "best.json"),
                           {"trial": back, "values": held.get("values", {}), "draws": held.get("draws", {})}, indent=2)
        b.write_ledger(rows)
    now_best = b.best()["trial"]
    changed = restore_files(b, b.files(now_best))
    return replies.success({"bench": name, "best": now_best, "files": changed}, why=f"recorded: {reason}")


# ── reading it back ──────────────────────────────────────────────────────────

VIEWS = ("overview", "trial", "trials", "diff", "log", "metrics", "config", "usage", "doctor", "import", "help")


def _summary(b: Bench) -> dict:
    rec, best, rows = b.campaign(), b.best() if b.active() else {}, b.ledger() if b.active() else []
    primary = b.cfg.goal.metric
    return {"bench": b.name, "workspace": b.ws.root, "goal": {"metric": primary, "direction": b.cfg.goal.direction},
            "target": "local" if b.cfg.target.local else f"{b.cfg.target.scheduler}:{b.cfg.target.partition}",
            "campaign": {"id": rec.get("id"), "status": rec.get("status")} if rec else None,
            "baseline": (rec.get("baseline") or {}).get(primary) if rec else None,
            **(campaign_gain(b, rec, best) if best else {"best": None}),
            "trials": sum(1 for r in rows if not _is_base(r)),
            "budget": {"max_trials": b.cfg.budget.max_trials, "max_node_hours": b.cfg.budget.max_node_hours},
            "running": rec.get("pending") if rec else None,
            "last": rows[-1] if len(rows) > 1 else None,
            **({"broken": broken} if (broken := commands_missing(b.ws, b.cfg)) else {})}


def _kept(row: dict) -> bool:
    """Whether *row* moved the best: a base, a trial the ratchet accepted and no judgement
    retired, or one a judgement kept."""
    judged = (row.get("judged") or {}).get("action")
    return (row.get("verdict") == "baseline" or judged == "keep"
            or (row.get("verdict") == "accept" and judged != "judge"))


def to_start(b: Bench, cid: str = "") -> dict[int, float]:
    """Each trial's factor onto the scale where the campaign started: 1, then at each
    rebaseline the best before it over the rebaseline's value, multiplied along. A time
    measured after a rebaseline on another machine, so scaled, reads as the start's would,
    and the gain over the campaign is the product of each stretch's. A rebaseline whose
    configuration is an improvement like an edit (``counted``) moves no scale."""
    primary, factor, best, out = b.cfg.goal.metric, 1.0, None, {}
    for row in b.ledger(cid):
        value = (row.get("values") or {}).get(primary)
        if (row.get("kind") == "rebaseline" and row.get("verdict") == "baseline" and best and value
                and not row.get("counted")):
            factor *= best / value
        out[row["trial"]] = factor
        if _kept(row) and value is not None:
            best = value
    return out


def _on_start(value: float | None, factor: float) -> float | None:
    return None if value is None else round(value * factor, 6)


def curve(b: Bench, cid: str = "") -> list[dict]:
    """The trials of campaign *cid* (the open one by default) as points: each one's value as
    measured and on the start's scale (``to_start``), verdict and kind, whether it measured
    the best's files (``_is_base``) and which tables of bench.toml changed under them
    (``configured``), whether it was kept (the ratchet's verdict, or
    the judgement that overrode it), and the best after it, on the start's scale."""
    cid = cid or b.active()
    if not cid:
        return []
    primary, best, out, scale = b.cfg.goal.metric, None, [], to_start(b, cid)
    for row in b.ledger(cid):
        value = (row.get("values") or {}).get(primary)
        on_start = _on_start(value, scale[row["trial"]])
        kept = _kept(row)
        if kept:
            best = on_start
        out.append({"trial": row.get("trial"), "value": value, "on_start": on_start, "verdict": row.get("verdict"),
                    "kind": row.get("kind"), "base": _is_base(row), "kept": kept, "note": row.get("note", ""),
                    "best": best, **({"configured": row["configured"]} if row.get("configured") else {})})
    return out


def campaign_gain(b: Bench, rec: dict, best: dict, cid: str = "") -> dict:
    """The best as measured and on the start's scale, and the gain over the campaign."""
    primary = b.cfg.goal.metric
    top = best.get("values", {}).get(primary)
    on_start = _on_start(top, to_start(b, cid).get(best.get("trial"), 1.0))
    base = (rec.get("baseline") or {}).get(primary)
    return {"best": {"trial": best.get("trial"), "value": top, "on_start": on_start},
            "gain_pct": round((base - on_start) / base * 100, 2) if base and on_start is not None else None}


def previous(b: Bench) -> dict:
    """What a bench whose campaign holds no trial yet (none open, or its baseline still
    measured) last measured: the latest other campaign with trials, its baseline, best, gain
    and trials (``previous``), and, when the latest campaign is a setup that failed, where
    and why (``setup_failed``)."""
    cdir = os.path.join(b.dir(), "campaigns")
    try:
        ids = sorted((c for c in os.listdir(cdir) if not name_problem("", c)), reverse=True)
    except OSError:
        return {}
    out: dict = {}
    latest = b.campaign(ids[0]) if ids else {}
    if latest.get("status") == "failed":
        held = read_json(os.path.join(b.trial_dir(0, ids[0]), "trial.json"), {}) or {}
        tail = [line for line in str(held.get("stderr_tail") or "").splitlines() if line.strip()][-3:]
        out["setup_failed"] = {"campaign": ids[0], "ended": latest.get("ended"),
                               "stopped_at": held.get("stopped_at"), "cause": held.get("cause"),
                               "stderr_tail": "\n".join(tail)[-400:]}
    primary, active = b.cfg.goal.metric, b.active()
    for cid in ids:
        rows = b.ledger(cid) if cid != active else []
        if not rows:
            continue
        rec, best = b.campaign(cid), b.best(cid)
        out["previous"] = {"campaign": {"id": cid, "status": rec.get("status"), "ended": rec.get("ended")},
                           "baseline": (rec.get("baseline") or {}).get(primary),
                           **(campaign_gain(b, rec, best, cid) if best else {"best": None}),
                           "trials": sum(1 for r in rows if not _is_base(r))}
        break
    return out


def _import_view(path: str) -> dict:
    """What each proxy of the store *path* becomes, and the call that sets it up."""
    found = migrate.drafts(path)
    for row in found["proxies"]:
        if "fields" in row:
            row["setup"] = replies.proposal("bench_setup", name=row["bench"], from_proxy=found["store"])
    return replies.success(found, why="each proxy drafted as a bench; bench_setup(from_proxy=...) writes it, "
                                      "copies its sessions' records into lab/history and measures its baseline")


def status(store: BenchStore, name: str = "", what: str = "overview", trial: int | None = None,
           path: str = "", campaign_id: str = "") -> dict:
    if what not in VIEWS:
        raise BenchError(f"what is one of {', '.join(VIEWS)}")
    if what == "help":
        return replies.success({"manual": MANUAL})
    if what == "import":
        return _import_view(path or workspace_root())
    if not name:
        if what == "usage":
            return replies.success(store.usage())
        rows = []
        for n in store.names():
            try:
                rows.append(_summary(Bench.open(store, n)))
            except BenchError as exc:
                rows.append({"bench": n, "error": exc.cause})
        legacy = os.path.join(workspace_root(), PROXY_STORE_DIRNAME)
        if os.path.isfile(os.path.join(legacy, "registry.json")):
            return replies.success({"dir": store.dir, "benches": rows, "proxy_store": legacy},
                                   next=replies.proposal("bench_status", what="import"),
                                   warnings=[f"{legacy} holds proxies of the server benches replace: "
                                             "bench_status(what='import') says what each becomes (/bench import)"])
        return replies.success({"dir": store.dir, "benches": rows},
                               next=None if rows else replies.proposal("bench_setup", name="<name>", fields={}))
    b = Bench.open(store, name)
    if what == "overview":
        return replies.success(_summary(b))
    if what == "config":
        with open(store.config_path(name), encoding="utf-8") as fh:
            return replies.success({"bench": name, "path": store.config_path(name), "text": fh.read()})
    if what == "usage":
        return replies.success({**store.usage(name), "free_bytes": shutil.disk_usage(store.dir).free})
    if what == "doctor":
        return replies.success(doctor(store, b.ws, b.cfg))
    if what == "trial":
        return settle(store, name, trial, campaign_id)
    if not b.active():
        raise BenchError(f"{name} has no campaign open, so no trial to read")
    if what == "trials":
        return replies.success({"bench": name, "campaign": b.active(), "trials": b.ledger()})
    best = b.best()
    number = best["trial"] if trial is None else trial
    held = read_json(os.path.join(b.trial_dir(number), "trial.json"))
    if not held:
        raise BenchError(f"no trial {number} in campaign {b.active()}")
    if what == "metrics":
        return replies.success({"bench": name, "trial": number, "values": held.get("values"), "draws": held.get("draws"),
                                "checks": held.get("checks"), "bounds": held.get("bounds")})
    if what == "log":
        logs = {}
        for d, _dirs, files in os.walk(b.trial_dir(number)):
            for f in sorted(files):
                if f.endswith(".log"):
                    with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                        logs[os.path.relpath(os.path.join(d, f), b.trial_dir(number))] = fh.read()[-4000:]
        return replies.success({"bench": name, "trial": number, "logs": logs})
    row = next((r for r in b.ledger() if r["trial"] == number), {})
    against = int(row.get("incumbent") or 0)
    return replies.success({"bench": name, "trial": number, "against": against,
                            "diff": snapshots.diff(store.blobs(name), b.files(against), b.files(number))[:200_000]})


MANUAL = """\
A bench measures one piece of code and keeps only what makes it better.

bench_setup(name, fields={...} | from_file=<bench.toml>, from_step='config')
  writes bench.toml, runs the doctor, measures the baseline (trial 0, its outputs the
  reference) and opens a campaign. A failed step names itself; fix it and pass from_step.
  In an open campaign, fields may change [build], [run], [target] (the best is measured
  again under them; bench.toml comes back as it was if that fails, or if the best is slower
  under another build or command, unless slower=true), [budget] and keep_outputs; what
  another build or run.cmd wins counts in the gain, another target or time source does not; [code], [cases], [check] and [goal] need a campaign of their own.
bench_try(name, note, rebaseline?)
  snapshots code.paths, builds, runs every case, checks against the reference and judges
  against the best: verdict accept | reject | tradeoff | incomparable, with kind and why.
  rebaseline=true measures the best's files again (another machine, the clock or files
  outside code.paths changed): checked against the reference, it becomes the base the
  next trials are judged on (verdict baseline), and the gain reads on the start's scale.
bench_decide(name, action, trial?, reason?)
  revert (code.paths back to the best), keep (a trial becomes the best: a judgement, with
  its reason), judge (an accepted trial is not kept, with its reason), apply (a trial's edit
  merged onto the files), stop, end; clean (the closed campaigns but the last,
  and the blobs nothing names), delete (the bench whole, once no campaign is open).
bench_status(name?, what='overview', trial?)
  overview | trial (the one running, settled once its job ends) | trials | diff | log |
  metrics | config | usage | doctor | help.

bench.toml:
  name = "<bench>"            keep_outputs = "best" | "all" | "none"
  [code]   paths = [files, directories, globs]        the only files a trial may change
  [build]  cmd (with {workspace}, {harness.dir}, {bench.dir}), cwd, env = {...}, timeout_s
                                                        run before every trial
  [run]    cmd (with {case.<key>}, {trial.outputs}, {bench.dir}), repeat,
           time = { regex = '<one group>', unit = 's' | 'ms' | 'us' | 'min' },
           phases = { regex = '(?P<name>...) ... (?P<time>...)', unit }   the time of each part
                                                        the code prints, given beside the best's
  [[cases]] name, <key> = <value> ...
  [check]  cmd (with {trial.outputs}, {reference.outputs}),
           metrics = { l2_rel = { lte = 1e-5 }, time_s = { of_baseline = 1.0 } },
           raw = { "*.bin" = "<f8" }   raw binary fields, by name, with their element type
  [target] scheduler = "local" (default: here) | "slurm" | "lsf" (this host's) | <host>,
           partition, gpus, cpus_per_task, mem, constraint, exclusive, wall_time,
           build_on = "login" | "node" | "partition:<name>",
           on_login = true to time a local target on a cluster's login node anyway,
           peak_bandwidth_gbytes_per_s: what a counters profile's DRAM traffic is a share of
  [budget] max_trials, max_node_hours
  [goal]   minimize = "time_s" | maximize = "<metric>",
           also = [{ metric, goal = "min" | "max", tolerance = 0.1 }]   tradeoffs past it
On a scheduler a trial is a job: its answer says state=running and the verdict comes
when it ends (bench_status(what='trial')). The job runs node/trial.sh, a shell script,
and stops at once when it holds fewer GPUs than asked; a [budget] is required there.
lab_profile is a job there too, read by the call its answer names; no trial runs beside it.
{bench.dir} is the bench's own folder in the store, for a wrapper or a conversion it runs:
write there (no approval asked), never in the project.
Here the check runs once a case's first draw is in: a wrong answer stops the trial there.
The time is the regex's, else the region the harness marks (here only), else the wall time.
A harness marks its region with the helpers in {harness.dir}: mimir_region.py (on sys.path),
mimir_region.h (C, C++: -I {harness.dir}), mimir_region.f90 (Fortran). Fields
(.npz, .npy, and the raw files check.raw types) under {trial.outputs} are compared with the
reference's by the server itself: l2_abs, l2_rel, linf_abs, linf_rel, finite. The baseline
is checked with its last draw against its first, so its norms are its run-to-run spread.
An lte gives way to the looser of of_baseline times the baseline's value (that spread for a
norm) and, with precision_floor = true, what the reference's float type keeps (float64 1e-10,
float32 1e-5, float16 1e-2). With fields compared and no rule on a norm,
l2_rel = { lte = 1e-10, of_baseline = 10, precision_floor = true }.
"""
