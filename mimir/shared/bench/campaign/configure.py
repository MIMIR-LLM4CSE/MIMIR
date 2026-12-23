"""A bench written, checked and its baseline measured; its configuration changed in an open
campaign."""

from __future__ import annotations

import contextlib
import os
from dataclasses import asdict, replace

from .. import config as config_mod, migrate, replies, runner
from ..config import BenchConfig
from ..errors import BenchError
from ..store import BenchStore
from ..workspace import Workspace
from . import running
from .baseline import measure_baseline
from .doctor import doctor
from .judging import config_settled
from .records import Bench
from .tries import try_trial

STEPS = ("config", "doctor", "build", "run", "check", "reference", "baseline", "campaign")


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
        if held is not None and open_now:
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
    return measure_baseline(b, steps)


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
    or runs changed, checked by the doctor and the best measured again under it (``judge_rebaseline``,
    which reads the campaign's ``reconfiguring``, so that a job settled later finds it); the
    text as it was comes back when either fails, or when the best is worse under it and not
    *slower* (``record_verdict``)."""
    changed = [_TABLE_OF.get(f, f) for f in BenchConfig.__dataclass_fields__ if getattr(b.cfg, f) != getattr(cfg, f)]
    free = (FREE_IN_A_CAMPAIGN + (("cases",) if runner.cases_of(b.cfg) == runner.cases_of(cfg) else ())
            + (("goal",) if replace(b.cfg.goal, bound=None) == replace(cfg.goal, bound=None) else ()))
    fixed = [t for t in changed if t not in REBASELINED_BY + free]
    if fixed:
        raise BenchError(f"{b.name} has a campaign open, and {', '.join(fixed)} cannot change in it",
                         hint="Only build, run, target, budget, keep_outputs, the final cases and goal.bound change within a campaign; "
                              "bench_decide(action='end') closes it to measure something else.")
    running.refuse(b)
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
        config_settled(b, kept=False)
        raise
    return {**answer, "steps": steps}


def _clipped(value: object, limit: int = 160) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."
