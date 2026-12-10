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
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import exec_seals
from ..atomic import read_json, write_json
from ..cluster.cpu_facts import local_machine
from ..paths.protected import GIT_INERT
from ..paths.state import workspace_id
from . import config as config_mod, measure, replies, runner, snapshots
from .config import BenchConfig
from .errors import BenchError
from .metrics import evaluate_requirements
from .ratchet import NOISE_CEILING, RANK_MIN_DRAWS, better_by_rank, effective_repeat, objectives_verdict
from .store import BenchStore
from .workspace import Workspace

STEPS = ("config", "doctor", "build", "run", "check", "reference", "baseline", "campaign")
SEAL_OWNER = "bench"
# The least a trial must gain to be kept, unless the baseline's draws spread wider.
MIN_IMPROVEMENT = 0.02
# Above this a bench's directory is worth a word in every answer.
WARN_BYTES = int(float(os.environ.get("MIMIR_BENCH_WARN_GB", "5")) * 1024**3)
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
        return cls(store, Workspace.at(root or held or os.getcwd()), name, config_mod.load(path))

    # ── paths and records ──────────────────────────────────────────────────

    def dir(self) -> str:
        return self.store.bench(self.name)

    def active(self) -> str:
        return str((read_json(os.path.join(self.dir(), "active.json"), {}) or {}).get("campaign") or "")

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

    def tracked(self, also: dict | None = None) -> list[str]:
        """The files code.paths covers now, and those a manifest names (gone since, maybe)."""
        return sorted(set(self.ws.expand(list(self.cfg.code_paths))) | set(also or {}))


# ── the doctor ───────────────────────────────────────────────────────────────

def _gpus_here() -> int | None:
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None:
        return len([d for d in visible.split(",") if d.strip() and d.strip() != "-1"])
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return sum(1 for line in out.stdout.splitlines() if line.startswith("GPU "))


def doctor(store: BenchStore, ws: Workspace, cfg: BenchConfig) -> dict:
    """``{"ok", "checks": [{"check", "ok", "detail"}]}``, in order: the paths, the store,
    the nodes' view (a cluster's, from phase 3), the GPUs, the machine, the commands."""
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
        free = shutil.disk_usage(store.dir).free
        add("store", True, {"dir": store.dir, "free_bytes": free})
    except OSError as exc:
        add("store", False, f"{store.dir} is not writable: {exc}")
    add("nodes", True, "local target: the store and the workspace are this machine's"
        if cfg.target.local else "a scheduler target is read from phase 3 on")
    if cfg.target.gpus:
        found = _gpus_here()
        add("gpus", found is not None and found >= cfg.target.gpus,
            {"asked": cfg.target.gpus, "seen": found,
             **({"cause": "no GPU is visible here (nvidia-smi -L, CUDA_VISIBLE_DEVICES)"} if not found else {})})
    machine = local_machine()
    add("machine", True, {k: machine.get(k) for k in ("host", "arch", "cpu_model", "machine_signature")})
    missing = []
    for label, cmd in (("build.cmd", cfg.build.cmd if cfg.build else ""), ("run.cmd", "" if cfg.build else cfg.run.cmd)):
        if not cmd:
            continue
        try:
            first = runner.render(cmd, _dummy_values(cfg))[0]
        except BenchError as exc:
            missing.append(f"{label}: {exc}")
            continue
        if not (shutil.which(first) or os.path.isfile(ws.path(first)) or os.path.isfile(first)):
            missing.append(f"{label}: {first} is neither on the PATH nor in the workspace")
    add("commands", not missing, missing or "found")
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def _dummy_values(cfg: BenchConfig) -> dict[str, str]:
    case = runner.cases_of(cfg)[0]
    return {"workspace": ".", "trial.dir": ".", "trial.outputs": ".", "reference.outputs": ".",
            "case.name": case.name, **{f"case.{k}": v for k, v in case.values.items()}}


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


def _outside_moved(before: dict | None, now: dict | None) -> list[str]:
    if not before or not now:
        return []
    moved = sorted(f for f in set(before["changed"]) | set(now["changed"])
                   if before["changed"].get(f) != now["changed"].get(f))
    return (["HEAD"] if before.get("head") != now.get("head") else []) + moved


# ── one trial's measurement ──────────────────────────────────────────────────

def _bounds(cfg: BenchConfig, baseline: dict) -> list[dict]:
    """check.metrics as requirements, an ``of_baseline`` factor read against the baseline."""
    out = []
    for metric, rule in (cfg.check.metrics if cfg.check else {}).items():
        for op, value in rule.items():
            if op in ("lt", "lte", "gt", "gte", "eq"):
                out.append({"metric": metric, "operator": op, "threshold": value})
        if "of_baseline" in rule and isinstance(baseline.get(metric), (int, float)):
            out.append({"metric": metric, "operator": "lte", "threshold": baseline[metric] * rule["of_baseline"],
                        "of_baseline": rule["of_baseline"]})
    return out


def run_trial(b: Bench, number: int) -> dict:
    """Build and run trial *number*: its record, ``outcome`` measured, build_failed, crashed,
    timeout or no_time, with its values and draws."""
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": _now()}
    built = runner.build(b.ws, b.cfg, tdir)
    record["build"] = {k: built.get(k) for k in ("status", "duration_s", "returncode", "error", "log") if k in built}
    if built["status"] not in ("ok", "skipped"):
        return {**record, "outcome": "build_failed", "cause": built.get("error") or built["status"]}
    draws = effective_repeat({"repeat": b.cfg.run.repeat, "primary_metric": b.cfg.goal.metric})
    cases = []
    for case in runner.cases_of(b.cfg):
        ran = runner.run_case(b.ws, b.cfg, case, tdir, draws, DRAW_TIMEOUT_S)
        cases.append(ran)
        if ran["status"] != "ok":
            return {**record, "cases": cases, "outcome": ran["status"],
                    "cause": f"{case.name}: {ran.get('cause')}", "stderr_tail": ran.get("stderr_tail", "")}
    values, series = measure.reduce(cases)
    return {**record, "cases": cases, "values": values, "draws": series, "outcome": "measured"}


def check_trial(b: Bench, record: dict, reference_dir: str, baseline: dict) -> dict:
    """*record* checked: every case's check command, its fields against the reference's,
    and check.metrics' bounds; ``outcome`` check_failed when one fails."""
    tdir = b.trial_dir(record["trial"])
    values = dict(record["values"])
    checks, failed = [], []
    for case in runner.cases_of(b.cfg):
        checked = runner.check_case(b.ws, b.cfg, case, tdir, reference_dir, DRAW_TIMEOUT_S)
        compared = runner.compare_outputs(tdir, reference_dir, case.name)
        checked["metrics"] = {**checked["metrics"], **{k: v for k, v in compared.items() if k != "fields_missing"}}
        if compared.get("fields_missing"):
            checked["fields_missing"] = compared["fields_missing"]
        checks.append(checked)
        if checked["status"] in ("failed", "timeout"):
            failed.append(f"the check failed on {case.name}")
        if compared.get("fields_missing"):
            failed.append(f"{case.name} lacks the reference's {', '.join(compared['fields_missing'][:5])}")
        if compared.get("finite") == 0:
            failed.append(f"{case.name}'s outputs hold NaN or Inf")
        for metric, value in checked["metrics"].items():
            values[metric] = min(values.get(metric, value), value) if metric == "finite" else max(values.get(metric, value), value)
    bounds = evaluate_requirements(values, _bounds(b.cfg, baseline))
    out = {**record, "checks": checks, "values": values, "bounds": bounds["results"]}
    unmet = [f"{r['metric']} {r['operator']} {r['threshold']} (got {r['actual']})" for r in bounds["results"] if not r["met"]]
    if failed or unmet:
        return {**out, "outcome": "check_failed", "cause": "; ".join(failed + unmet)}
    return out


# ── setup ────────────────────────────────────────────────────────────────────

def _config_text(ws: Workspace, fields: dict | None, from_file: str, current: str) -> str:
    if from_file:
        try:
            with open(os.path.join(ws.root, os.path.expanduser(from_file)), encoding="utf-8") as fh:
                return fh.read()
        except OSError as exc:
            raise BenchError(f"cannot read {from_file}: {exc}") from exc
    if fields:
        return config_mod.dumps(fields)
    if current:
        return current
    raise BenchError("a new bench needs its configuration",
                     hint="Pass fields={...} (bench.toml's tables as a mapping) or from_file=<a bench.toml>; "
                          "bench_status(what='help') shows the schema.")


def setup(store: BenchStore, root: str, name: str, *, fields: dict | None = None, from_file: str = "",
          from_step: str = "config") -> dict:
    """Write and check bench.toml, run the doctor, measure the baseline and open a campaign:
    one answer per step, stopping at the first that fails."""
    if from_step not in STEPS:
        raise BenchError(f"from_step is one of {', '.join(STEPS)}")
    steps: list[dict] = []
    path = store.config_path(name)
    current = ""
    with contextlib.suppress(OSError):
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
    ws = Workspace.at(root or (store.index().get(name) or {}).get("workspace") or os.getcwd())
    if STEPS.index(from_step) <= STEPS.index("config"):
        text = _config_text(ws, fields, from_file, current)
        cfg = config_mod.parse(text, path)
        if cfg.name != name:
            raise BenchError(f"bench.toml names {cfg.name!r}, the call {name!r}", hint="Make them the same.")
        problems = config_mod.check_workspace(cfg, ws)
        if problems:
            raise BenchError("; ".join(problems), hint="Fix code.paths, then bench_setup again.")
        os.makedirs(store.bench(name), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        store.remember(name, ws.root)
        steps.append({"step": "config", "ok": True, "path": path, "files": len(ws.expand(list(cfg.code_paths)))})
    b = Bench.open(store, name, ws.root)
    if b.active() and b.campaign().get("status") == "active":
        raise BenchError(f"{name} has a campaign open ({b.active()})",
                         hint="bench_decide(action='end') closes it, or action='rebaseline' measures a new baseline.")
    if STEPS.index(from_step) <= STEPS.index("doctor"):
        found = doctor(store, ws, b.cfg)
        steps.append({"step": "doctor", **found})
        if not found["ok"]:
            failed = "; ".join(f"{c['check']}: {c['detail']}" for c in found["checks"] if not c["ok"])
            return replies.failure(BenchError(f"the setup stopped at the doctor: {failed}",
                                              hint="Fix what it names, then set up again from the doctor."),
                                   next=replies.proposal("bench_setup", name=name, from_step="doctor"),
                                   fields={"bench": name, "stopped_at": "doctor", "steps": steps})
    return _baseline(b, steps)


def _baseline(b: Bench, steps: list[dict]) -> dict:
    """Trial 0 of a new campaign: build, run, keep its outputs as the reference, check them,
    and the campaign opens with it as the best."""
    cid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.makedirs(b.store.campaign(b.name, cid), exist_ok=True)
    write_json(os.path.join(b.dir(), "active.json"), {"campaign": cid})
    files = snapshots.take(b.ws, b.store.blobs(b.name), b.tracked())
    snapshots.save(os.path.join(b.trial_dir(0), "manifest.json"), files, trial=0)
    machine = local_machine()
    write_json(os.path.join(b.trial_dir(0), "machine.json"), machine, indent=2)

    def stop(step: str, hint: str, cause: str, **fields: object) -> dict:
        _close(b, cid, "failed")
        return replies.failure(BenchError(f"the setup stopped at the {step}: {cause}", hint=hint),
                               next=replies.proposal("bench_setup", name=b.name, from_step="build"),
                               fields={"bench": b.name, "stopped_at": step,
                                       "steps": [*steps, {"step": step, "ok": False, "cause": cause, **fields}]})

    record = run_trial(b, 0)
    if record["outcome"] == "build_failed":
        return stop("build", "Fix the build, then set up again from the build.", record["cause"], **record["build"])
    steps.append({"step": "build", "ok": True, **record["build"]})
    if record["outcome"] != "measured":
        return stop("run", "Fix the run, then set up again from the build.", record.get("cause") or record["outcome"],
                    outcome=record["outcome"], stderr_tail=record.get("stderr_tail", ""))
    primary = b.cfg.goal.metric
    if primary not in record["values"]:
        return stop("run", f"[goal] names a metric the run measures, or the run prints {primary}=<value>.",
                    f"the baseline measured no {primary}: it has {', '.join(sorted(record['values']))}")
    steps.append({"step": "run", "ok": True, "values": record["values"]})
    ref = b.reference_dir()
    outputs = os.path.join(b.trial_dir(0), "outputs")
    if os.path.isdir(outputs):
        shutil.copytree(outputs, os.path.join(ref, "outputs"), dirs_exist_ok=True)
    snapshots.save(os.path.join(ref, "manifest.json"), files, campaign=cid)
    write_json(os.path.join(ref, "machine.json"), machine, indent=2)
    record = check_trial(b, record, ref, {})
    if record["outcome"] != "measured":
        return stop("check", "The baseline fails its own check against its own outputs: the check is wrong.",
                    record["cause"], checks=record["checks"])
    steps.append({"step": "check", "ok": True, "cases": len(record["checks"])})
    steps.append({"step": "reference", "ok": True, "dir": ref})
    noise = measure.spread(record["draws"].get(primary, []))
    margin = max(MIN_IMPROVEMENT, noise)
    warnings = ([f"the baseline's draws spread {noise:.0%}: a gain smaller than that cannot be told from noise"]
                if noise > NOISE_CEILING else [])
    steps.append({"step": "baseline", "ok": True, "value": record["values"][primary], "noise_pct": round(noise * 100, 2),
                  "margin_pct": round(margin * 100, 2), "draws": record["draws"].get(primary)})
    b.save_campaign({"id": cid, "status": "active", "started": _now(), "workspace": b.ws.root,
                     "machine": machine, "noise": noise, "margin": margin, "baseline": record["values"],
                     "outside": outside_state(b.ws, list(b.cfg.code_paths))})
    _write_record(b, 0, {**record, "verdict": "baseline", "kind": "baseline"})
    write_json(os.path.join(b.campaign_dir(), "best.json"),
               {"trial": 0, "values": record["values"], "draws": record["draws"]}, indent=2)
    b.write_ledger([_row(record, "baseline", "baseline", None, "the baseline")])
    _seal(b)
    steps.append({"step": "campaign", "ok": True, "campaign": cid})
    return replies.success({"bench": b.name, "campaign": cid, "steps": steps,
                            "baseline": {"value": record["values"][primary], "unit": _unit(primary)}},
                           next=replies.proposal("bench_try", name=b.name, note="<what this trial changes>"),
                           warnings=warnings, why="the baseline is measured; edit code.paths, then try")


def _unit(metric: str) -> str:
    return "s" if metric.endswith("_s") else ""


def _row(record: dict, verdict: str, kind: str, incumbent: int | None, why: str, note: str = "") -> dict:
    return {"trial": record["trial"], "at": _now(), "note": note, "verdict": verdict, "kind": kind,
            "incumbent": incumbent, "values": record.get("values", {}), "why": why,
            "feasible": record.get("outcome") == "measured"}


def _write_record(b: Bench, number: int, record: dict) -> None:
    write_json(os.path.join(b.trial_dir(number), "trial.json"), record, indent=2)


def _close(b: Bench, cid: str, status: str) -> None:
    rec = b.campaign(cid) or {"id": cid}
    b.save_campaign({**rec, "status": status, "ended": _now()})
    with contextlib.suppress(OSError):
        os.remove(os.path.join(b.dir(), "active.json"))
    exec_seals.unseal(_seal_key(b))


def _seal_key(b: Bench) -> str:
    return f"bench-{workspace_id(b.ws.root)}-{b.name}"


def _seal(b: Bench) -> None:
    """Refuse running the program the run command names, while the campaign is open."""
    try:
        argv = runner.render(b.cfg.run.cmd, _dummy_values(b.cfg))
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
    if rec.get("status") != "active":
        raise BenchError(f"{b.name} has no campaign open",
                         hint=f"bench_setup(name={b.name!r}, from_step='build') measures a baseline and opens one.")
    return rec


def _objectives(cfg: BenchConfig) -> list[dict]:
    given = cfg.goal.spec.get("objectives")
    if isinstance(given, list) and given and all(isinstance(o, dict) and o.get("metric") for o in given):
        return given
    return [{"metric": cfg.goal.metric, "goal": cfg.goal.direction}]


def try_trial(store: BenchStore, name: str, note: str) -> dict:
    """Snapshot code.paths, build, run, check and judge against the best."""
    b = Bench.open(store, name)
    rec = _open_campaign(b)
    with store.lock(name):
        rows = b.ledger()
        used = sum(1 for r in rows if r["trial"] > 0)
        if b.cfg.budget.max_trials is not None and used >= b.cfg.budget.max_trials:
            raise BenchError(f"the budget of {b.cfg.budget.max_trials} trials is spent",
                             hint="bench_decide(action='end') closes the campaign; a larger [budget] needs a new setup.")
        number = max(r["trial"] for r in rows) + 1
        best = b.best()
        files = snapshots.take(b.ws, store.blobs(name), b.tracked(b.files(best["trial"])))
        snapshots.save(os.path.join(b.trial_dir(number), "manifest.json"), files, trial=number, note=note)
    warnings = []
    if files == b.files(best["trial"]):
        warnings.append("code.paths holds exactly the best's files: this trial measures the noise")
    machine = local_machine()
    write_json(os.path.join(b.trial_dir(number), "machine.json"), machine, indent=2)
    primary, direction = b.cfg.goal.metric, b.cfg.goal.direction
    incumbent = best["trial"]
    not_run = {"trial": number, "outcome": "not_run", "values": {}}
    if machine.get("machine_signature") != (rec.get("machine") or {}).get("machine_signature"):
        return _settle(b, rec, not_run, "incomparable", "machine", incumbent, note, warnings,
                       f"this machine ({machine.get('host')}) is not the baseline's "
                       f"({(rec.get('machine') or {}).get('host')}): run where the baseline ran, or rebaseline here")
    if moved := _outside_moved(rec.get("outside"), outside_state(b.ws, list(b.cfg.code_paths))):
        return _settle(b, rec, not_run, "incomparable", "outside", incumbent, note, warnings,
                       f"files outside code.paths changed since the baseline ({', '.join(moved[:10])}): "
                       "put them back, or rebaseline to measure against them")
    record = run_trial(b, number)
    if record["outcome"] == "measured":
        record = check_trial(b, record, b.reference_dir(), rec.get("baseline") or {})
    if record["outcome"] != "measured":
        return _settle(b, rec, record, "reject", record["outcome"], incumbent, note, warnings, record.get("cause", ""))
    margins = {o["metric"]: rec.get("margin", MIN_IMPROVEMENT) for o in _objectives(b.cfg)}
    new, old = record["draws"].get(primary, []), best.get("draws", {}).get(primary, [])
    ranks = ((better_by_rank(new, old, direction), better_by_rank(old, new, direction))
             if min(len(new), len(old)) >= RANK_MIN_DRAWS else (None, None))
    verdict, better, worse = objectives_verdict(True, record["values"], best.get("values"), _objectives(b.cfg),
                                                margins, ranks=ranks)
    kind = {"accept": "improved", "tradeoff": "tradeoff"}.get(verdict or "", "regressed" if worse else "within_margin")
    why = {"improved": f"better than the best by more than the {margins[primary]:.1%} margin",
           "tradeoff": f"better on {', '.join(better)}, worse on {', '.join(worse)}",
           "regressed": f"worse than the best beyond the margin on {', '.join(worse)}",
           "within_margin": f"within the {margins[primary]:.1%} margin of the best"}[kind]
    return _settle(b, rec, record, verdict or "reject", kind, incumbent, note, warnings, why)


def _settle(b: Bench, rec: dict, record: dict, verdict: str, kind: str, incumbent: int, note: str,
            warnings: list[str], why: str) -> dict:
    primary = b.cfg.goal.metric
    best = b.best()
    _write_record(b, record["trial"], {**record, "verdict": verdict, "kind": kind, "why": why, "note": note})
    with b.store.lock(b.name):
        rows = b.ledger()
        rows.append(_row(record, verdict, kind, incumbent, why, note))
        b.write_ledger(rows)
        if verdict == "accept":
            write_json(os.path.join(b.campaign_dir(), "best.json"),
                       {"trial": record["trial"], "values": record["values"], "draws": record["draws"]}, indent=2)
    _prune(b)
    value, base = record.get("values", {}).get(primary), best.get("values", {}).get(primary)
    out = {"bench": b.name, "trial": record["trial"], "verdict": verdict, "kind": kind,
           "feasible": record.get("outcome") == "measured", "value": value, "unit": _unit(primary),
           "delta_pct": round((value - base) / base * 100, 2) if isinstance(value, (int, float)) and base else None,
           "noise_pct": round(rec.get("noise", 0.0) * 100, 2),
           "best": {"trial": (b.best() or best)["trial"], "value": (b.best() or best).get("values", {}).get(primary)},
           "machine": {"host": (read_json(os.path.join(b.trial_dir(record["trial"]), "machine.json"), {}) or {}).get("host"),
                       "same_as_baseline": kind != "machine"}}
    if record.get("stderr_tail"):
        out["stderr_tail"] = record["stderr_tail"]
    if (used := b.store.usage(b.name)["bytes"]) > WARN_BYTES:
        warnings.append(f"the bench takes {used / 1024**3:.1f} GB: move MIMIR_BENCH_DIR or MIMIR_STATE_HOME, "
                        "then /bench clean --gc")
    nxt = {"accept": replies.proposal("bench_try", name=b.name, note="<the next change>"),
           "reject": replies.proposal("bench_decide", name=b.name, action="revert"),
           "tradeoff": replies.proposal("bench_decide", name=b.name, action="keep", trial=record["trial"],
                                        reason="<why the trade is worth it>"),
           }.get(verdict) if kind != "outside" else replies.proposal("bench_decide", name=b.name, action="rebaseline")
    return replies.success(out, next=nxt, warnings=warnings, why=why)


def _prune(b: Bench) -> None:
    """Drop the outputs ``keep_outputs`` does not keep: every trial's but the best's and the
    baseline's (``best``), every trial's (``none``), none (``all``)."""
    if b.cfg.keep_outputs == "all":
        return
    keep = {0, b.best().get("trial", 0)} if b.cfg.keep_outputs == "best" else set()
    tdir = os.path.join(b.campaign_dir(), "trials")
    for n in os.listdir(tdir) if os.path.isdir(tdir) else []:
        if n.isdigit() and int(n) not in keep:
            shutil.rmtree(os.path.join(tdir, n, "outputs"), ignore_errors=True)


# ── decisions ────────────────────────────────────────────────────────────────

DECISIONS = ("keep", "revert", "judge", "apply", "rebaseline", "stop", "end")


def _restore(b: Bench, files: dict) -> list[str]:
    """code.paths back to *files*, a file it covers now and *files* lacks removed."""
    target = {**{f: None for f in b.ws.expand(list(b.cfg.code_paths))}, **files}
    return snapshots.restore(b.ws, b.store.blobs(b.name), target)


def decide(store: BenchStore, name: str, action: str, trial: int | None = None, reason: str = "") -> dict:
    if action not in DECISIONS:
        raise BenchError(f"action is one of {', '.join(DECISIONS)}")
    b = Bench.open(store, name)
    if action == "rebaseline":
        rec = _open_campaign(b)
        _close(b, rec["id"], "rebaselined")
        return _baseline(b, [])
    rec = _open_campaign(b)
    rows = b.ledger()
    best = b.best()
    if action == "stop":
        return replies.success({"bench": name, "running": None}, why="a trial run here finishes before its answer: nothing runs")
    if action == "end":
        _close(b, rec["id"], "ended")
        base, top = (rec.get("baseline") or {}).get(b.cfg.goal.metric), best.get("values", {}).get(b.cfg.goal.metric)
        return replies.success({"bench": name, "campaign": rec["id"], "trials": len(rows) - 1,
                                "baseline": base, "best": {"trial": best.get("trial"), "value": top},
                                "gain_pct": round((base - top) / base * 100, 2) if base and top is not None else None},
                               why="the campaign is closed and the run command is free to run again")
    if action == "revert":
        changed = _restore(b, b.files(best["trial"]))
        return replies.success({"bench": name, "restored_to": best["trial"], "files": changed},
                               next=replies.proposal("bench_try", name=name, note="<another change>"),
                               why="code.paths holds the best's files again")
    row = next((r for r in rows if r["trial"] == trial), None)
    if trial is None or row is None or trial == 0:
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
        changed = _restore(b, merged)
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
    changed = _restore(b, b.files(now_best))
    return replies.success({"bench": name, "best": now_best, "files": changed}, why=f"recorded: {reason}")


# ── reading it back ──────────────────────────────────────────────────────────

VIEWS = ("overview", "trials", "diff", "log", "metrics", "config", "usage", "doctor", "help")


def _summary(b: Bench) -> dict:
    rec, best, rows = b.campaign(), b.best() if b.active() else {}, b.ledger() if b.active() else []
    primary = b.cfg.goal.metric
    return {"bench": b.name, "workspace": b.ws.root, "goal": {"metric": primary, "direction": b.cfg.goal.direction},
            "target": "local" if b.cfg.target.local else f"{b.cfg.target.scheduler}:{b.cfg.target.partition}",
            "campaign": {"id": rec.get("id"), "status": rec.get("status")} if rec else None,
            "baseline": (rec.get("baseline") or {}).get(primary) if rec else None,
            "best": {"trial": best.get("trial"), "value": best.get("values", {}).get(primary)} if best else None,
            "trials": max(0, len(rows) - 1),
            "budget": {"max_trials": b.cfg.budget.max_trials, "max_node_hours": b.cfg.budget.max_node_hours},
            "last": rows[-1] if len(rows) > 1 else None}


def status(store: BenchStore, name: str = "", what: str = "overview", trial: int | None = None) -> dict:
    if what not in VIEWS:
        raise BenchError(f"what is one of {', '.join(VIEWS)}")
    if what == "help":
        return replies.success({"manual": MANUAL})
    if not name:
        if what == "usage":
            return replies.success(store.usage())
        rows = []
        for n in store.names():
            try:
                rows.append(_summary(Bench.open(store, n)))
            except BenchError as exc:
                rows.append({"bench": n, "error": exc.cause})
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
bench_try(name, note)
  snapshots code.paths, builds, runs every case, checks against the reference and judges
  against the best: verdict accept | reject | tradeoff | incomparable, with kind and why.
bench_decide(name, action, trial?, reason?)
  revert (code.paths back to the best), keep (a trial becomes the best: a judgement, with
  its reason), judge (an accepted trial is not kept, with its reason), apply (a trial's edit
  merged onto the files), rebaseline, stop, end.
bench_status(name?, what='overview', trial?)
  overview | trials | diff | log | metrics | config | usage | doctor | help.

bench.toml:
  name = "<bench>"            keep_outputs = "best" | "all" | "none"
  [code]   paths = [files, directories, globs]        the only files a trial may change
  [build]  cmd, cwd, env = {...}, timeout_s            run before every trial
  [run]    cmd (with {case.<key>}, {trial.outputs}), repeat,
           time = { regex = '<one group>', unit = 's' | 'ms' | 'us' | 'min' }
  [[cases]] name, <key> = <value> ...
  [check]  cmd (with {trial.outputs}, {reference.outputs}),
           metrics = { l2_rel = { lte = 1e-5 }, time_s = { of_baseline = 1.0 } }
  [target] scheduler = "local" (default), partition, gpus, wall_time, ...
  [budget] max_trials, max_node_hours
  [goal]   minimize = "time_s" | maximize = "<metric>"
The time is the regex's, else the region the harness marks, else the wall time. Fields
(.npz, .npy) under {trial.outputs} are compared with the reference's by the server itself:
l2_abs, l2_rel, linf_abs, linf_rel, finite.
"""
