"""Around a bench's ratchet: where its time goes (``profile``), the requests the code map
puts to the agent (``requests_*``), an axis worked in a sub-agent's copy (``fork``), and the
axes merged back (``merge_*``); ``mapview`` draws it all. Records live in the bench's
``lab/`` directory; trials and verdicts stay ``campaign``'s, which this only reads and
proposes (``next``)."""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
from dataclasses import asdict
from datetime import datetime, timezone

from ..atomic import read_json, write_json
from . import campaign, config as config_mod, measure_queue, profiling, replies, runner, snapshots
from .campaign import Bench
from .errors import BenchError
from .profiling import lines
from .store import BenchStore
from .workspace import Workspace

MODES = ("study", "try")
KINDS = ("method", "algorithm", "external", "parallel", "layout", "precision", "refactor", "other")
STATUSES = ("open", "studying", "proposed", "trying", "done", "dropped")
MERGE_OPS = ("plan", "start", "next", "resolved", "pause", "drop", "report")
# A trial's note heads with "[R3]", or "[R3.2]" for a request's second variant.
# What a target names: a file (a function in it), a module, a component.
_TARGET_KEYS = ("file", "function", "module", "component")
_TAG_RE = re.compile(r"^\s*\[R(\d+)(?:\.(\d+))?\]")
_MARKERS = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.M)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32]


def _lab(b: Bench, *parts: str) -> str:
    return os.path.join(b.store.lab(b.name), *parts)


# ── where the time goes ──────────────────────────────────────────────────────

def profile(store: BenchStore, name: str, level: str | list[str] = "file", focus: str = "", tool: str = "") -> dict:
    """Profile the code as it stands, its first case run once under the profiler each
    *level* needs, never measured: the trial whose files are on disk names it."""
    b = Bench.open(store, name)
    levels = list(dict.fromkeys([level] if isinstance(level, str) else level))
    unknown = [lv for lv in levels if lv not in profiling.LEVELS]
    if unknown or not levels:
        raise BenchError(f"unknown profile level {unknown or levels!r}", hint=f"One or more of: {', '.join(profiling.LEVELS)}.")
    if tool and tool not in profiling.cpu.TOOLS:
        raise BenchError(f"unknown profiler {tool!r}", hint=f"One of: {', '.join(profiling.cpu.TOOLS)}.")
    if not b.cfg.target.local:
        raise BenchError("a profile runs on this machine, and this bench's trials run on a scheduler's nodes",
                         hint="Profile from a session on a node of the target (an allocation), where the "
                              "profilers see the hardware the trials run on.")
    if (b.campaign() or {}).get("pending") is not None:
        raise BenchError("a trial is running; a profile beside it would skew its timing",
                         hint="Wait for it to settle, then profile.")
    label = _on_disk(b)
    out = _lab(b, "profiles", b.active() or "none", label)
    os.makedirs(out, exist_ok=True)
    case = runner.cases_of(b.cfg)[0]
    argv = runner.render(b.cfg.run.cmd, runner.case_values(b.ws, case, out))
    rels = b.ws.expand(list(b.cfg.code_paths))
    untouched = campaign.outside_untouched(b)
    built = lines.build(b.ws, b.cfg, out, _lab(b), argv, rels)
    if built["status"] not in ("ok", "skipped"):
        raise BenchError(f"the build failed: {built.get('error') or built['status']}", hint="bench_try reports the build's log.")
    os.makedirs(runner.outputs_dir(out, case.name), exist_ok=True)
    stamp, measured = _stamp(b, rels, argv), _measured(b, label, case.name)
    views = {}
    for lv in levels:
        kept = profiling.kept(out, stamp)
        if take := profiling.lacks(kept, lv, tool):
            with measure_queue.measuring(f"bench {name}, profile ({lv})"):
                kept = profiling.profile(argv, out, b.ws.root, _walk(b.ws), timeout=campaign.DRAW_TIMEOUT_S,
                                         case=case.name, level=take, focus=focus, code=[b.ws.path(f) for f in rels],
                                         tool=tool, measured=measured, stamp=stamp,
                                         peak_gbytes_per_s=b.cfg.target.peak_bandwidth_gbytes_per_s or None)
        views[lv] = profiling.top(kept, level=lv, focus=focus)
    if untouched:
        campaign.outside_left(b)        # a binary git tracks, built with line tables, is no edit
    lacking = [lv for lv, v in views.items() if isinstance(v, dict) and v.get("unavailable")]
    admin = profiling.cpu.perf_admin() if lacking else ""
    return replies.success({"bench": name, "of": label, "dir": out,
                            **({"view": views[levels[0]]} if len(levels) == 1 else {"views": views}),
                            **({"admin": {"command": admin, "levels": lacking}} if admin else {})},
                           next=_ask_admin(admin, lacking) if admin else None,
                           why="a profile says where the time goes; it measures nothing, and moves no verdict")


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
    ran = next((c for c in record.get("cases") or [] if c.get("case") == case), {})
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


# ── requests ─────────────────────────────────────────────────────────────────

def requests(b: Bench) -> list[dict]:
    found = read_json(_lab(b, "requests.json"), [])
    return found if isinstance(found, list) else []


def _save_requests(b: Bench, rows: list[dict]) -> None:
    os.makedirs(_lab(b), exist_ok=True)
    write_json(_lab(b, "requests.json"), rows, indent=2)


def request_of(note: str) -> tuple[str, int | None] | None:
    """The request a trial's note tags (``[R3]``, ``[R3.2]``) and its variant, or None."""
    m = _TAG_RE.match(note or "")
    return (f"R{m.group(1)}", int(m.group(2)) if m.group(2) else None) if m else None


def request_open(store: BenchStore, name: str, *, mode: str, kind: str, idea: str,
                 targets: list | None = None, variants: list[str] | None = None, token: str = "",
                 source: str = "", constraints: str = "") -> dict:
    """Record what to try on which code; the best's trial is where its variants start from.
    A *token* already recorded (the map's message asked twice) answers its request again."""
    if mode not in MODES:
        raise BenchError(f"mode is one of {', '.join(MODES)}")
    if kind not in KINDS:
        raise BenchError(f"kind is one of {', '.join(KINDS)}")
    if not idea.strip():
        raise BenchError("a request says its idea")
    b = Bench.open(store, name)
    clean = []
    for t in targets or []:
        if isinstance(t, dict) and (t.get("all") or any(isinstance(t.get(k), str) for k in _TARGET_KEYS)):
            clean.append({k: t[k] for k in (*_TARGET_KEYS, "symbol", "line", "all") if k in t})
        elif isinstance(t, str):
            clean.append({"file": t})
    with store.lock(name):
        rows = requests(b)
        held = next((r for r in rows if token and r.get("token") == token), None)
        if held is None:
            number = 1 + max((int(r["id"][1:]) for r in rows if re.fullmatch(r"R\d+", str(r.get("id")))), default=0)
            held = {"id": f"R{number}", "at": _now(), "status": "open", "mode": mode, "kind": kind,
                    "idea": idea.strip(), "targets": clean, "variants": list(variants or []), "campaign": b.active(),
                    "from_trial": b.best().get("trial") if b.active() else None,
                    **{k: v for k, v in (("token", token), ("source", source.strip()),
                                         ("constraints", constraints.strip())) if v}}
            rows.append(held)
            _save_requests(b, rows)
        row = held
    tag = row["id"] if not row["variants"] else f"{row['id']}.1"
    nxt = (replies.proposal("bench_try", name=name, note=f"[{tag}] <the change>") if mode == "try"
           else replies.proposal("lab_map", op="update", name=name, request=row["id"], status="proposed",
                                 summary="<what the study found>"))
    return replies.success({"bench": name, "request": row}, next=nxt,
                           why="a trial whose note starts with the tag belongs to the request")


def request_update(store: BenchStore, name: str, request: str, *, status: str = "", summary: str = "",
                   conclusion: str = "") -> dict:
    if status and status not in STATUSES:
        raise BenchError(f"status is one of {', '.join(STATUSES)}")
    b = Bench.open(store, name)
    with store.lock(name):
        rows = requests(b)
        row = next((r for r in rows if r.get("id") == request), None)
        if row is None:
            raise BenchError(f"no request {request}", hint="lab_map(op='list') lists them.")
        row.update({k: v for k, v in (("status", status), ("summary", summary), ("conclusion", conclusion)) if v})
        row["updated"] = _now()
        _save_requests(b, rows)
    return replies.success({"bench": name, "request": row})


def request_view(store: BenchStore, name: str, request: str = "") -> dict:
    """Every request, or one with the trials its tag names."""
    b = Bench.open(store, name)
    rows = requests(b)
    if not request:
        return replies.success({"bench": name, "requests": rows})
    row = next((r for r in rows if r.get("id") == request), None)
    if row is None:
        raise BenchError(f"no request {request}", hint="lab_map(op='list') lists them.")
    trials = [r for r in (b.ledger() if b.active() else []) if (request_of(r.get("note", "")) or ("",))[0] == request]
    return replies.success({"bench": name, "request": row, "trials": trials})


# ── an axis in a sub-agent's copy ─────────────────────────────────────────────

def fork(store: BenchStore, name: str, axis: str, copy_root: str) -> dict:
    """The bench *name* set up again in the copy *copy_root*, for *axis*:
    ``<name>.<axis>``, its baseline the copy as it was handed over."""
    if not axis.strip():
        raise BenchError("a fork names its axis: what this copy tries, in a few words")
    parent = Bench.open(store, name)
    copy = Workspace.at(copy_root)
    if copy.root == parent.ws.root:
        raise BenchError("this is the parent's own tree, not a copy: a fork works in a sub-agent's copy",
                         hint="Work the axis here with the parent bench itself.")
    missing = config_mod.check_workspace(parent.cfg, copy)
    if missing:
        raise BenchError(f"the copy lacks what the bench edits: {'; '.join(missing)}",
                         hint="Commit those files in the parent's tree (a copy starts from the last commit), "
                              "then fork again from a new copy.")
    child = f"{name}.{_slug(axis)}"
    with open(store.config_path(name), encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r'^name\s*=\s*"[^"]*"', f'name = "{child}"', text, count=1, flags=re.M)
    config_mod.parse(text, child)
    os.makedirs(store.bench(child), exist_ok=True)
    with open(store.config_path(child), "w", encoding="utf-8") as fh:
        fh.write(text)
    # The commands it copies may name the parent's own files as {bench.dir}: they come along.
    if os.path.isdir(store.files(name)):
        shutil.copytree(store.files(name), store.files(child), dirs_exist_ok=True)
    os.makedirs(store.files(child), exist_ok=True)
    store.remember(child, copy.root)
    os.makedirs(store.lab(child), exist_ok=True)
    write_json(os.path.join(store.lab(child), "fork.json"),
               {"parent": name, "axis": axis.strip(), "parent_campaign": parent.active(),
                "parent_best": parent.best().get("trial") if parent.active() else None, "at": _now()}, indent=2)
    return replies.success({"forked": child, "parent": name, "axis": axis.strip(), "workspace": copy.root},
                           next=replies.proposal("bench_setup", name=child, from_step="doctor"),
                           why=f"{child} is {name} set up again in this copy; measure its start, work the axis, "
                               "and the caller merges what gains (lab_merge)")


def forked_from(store: BenchStore, name: str) -> dict:
    return read_json(os.path.join(store.lab(name), "fork.json"), {}) or {}


# ── the axes merged back ─────────────────────────────────────────────────────

def _source(store: BenchStore, child: str) -> dict:
    """A fork's kept edit: its baseline's files to its best's, and the gain."""
    b = Bench.open(store, child)
    if not b.active():
        raise BenchError(f"{child} has no campaign: nothing measured to merge")
    best = b.best()
    if not best or best.get("trial", 0) == 0:
        raise BenchError(f"{child} kept nothing beyond its baseline")
    base_v = (b.campaign().get("baseline") or {}).get(b.cfg.goal.metric)
    best_v = best.get("values", {}).get(b.cfg.goal.metric)
    return {"bench": child, "axis": forked_from(store, child).get("axis", ""), "trial": best["trial"],
            "base": b.files(0), "edit": b.files(best["trial"]), "blobs": store.blobs(child),
            "gain_pct": round((base_v - best_v) / base_v * 100, 2) if base_v and best_v is not None else None,
            "changed": snapshots.changed(b.files(0), b.files(best["trial"]))}


def _merge_path(b: Bench) -> str:
    return _lab(b, "merge.json")


def _state(b: Bench) -> dict:
    found = read_json(_merge_path(b), {}) or {}
    if not found or found.get("phase") in ("done", "dropped"):
        raise BenchError(f"{b.name} has no merge under way", hint="lab_merge(op='start', name=..., benches=[...]).")
    return found


def _public(src: dict) -> dict:
    return {k: src[k] for k in ("bench", "axis", "trial", "gain_pct", "changed", "status", "verdict") if k in src}


def merge(store: BenchStore, op: str, name: str, benches: list[str] | None = None,
          resolution: str = "", question: str = "") -> dict:
    """One step of merging forks' kept edits into bench *name*, one fork at a time, each
    put onto the files by a three-way merge and measured with ``bench_try``."""
    if op not in MERGE_OPS:
        raise BenchError(f"op is one of {', '.join(MERGE_OPS)}")
    b = Bench.open(store, name)
    if op == "plan":
        return _plan(store, b, benches or [])
    if op == "start":
        return _start(store, b, benches or [])
    state = _state(b) if op != "report" else (read_json(_merge_path(b), {}) or {})
    if op == "report":
        if not state:
            raise BenchError(f"{name} has had no merge")
        return replies.success({"bench": name, "phase": state.get("phase"),
                                "sources": [_public(s) for s in state["sources"]],
                                "best": b.best().get("trial") if b.active() else None,
                                **({"question": state["question"]} if state.get("question") else {})})
    if op == "pause":
        state.update(phase="paused", question=question)
        write_json(_merge_path(b), state, indent=2)
        return replies.success({"bench": name, "paused": True, "question": question},
                               why="the merge waits for the user's answer; lab_merge(op='next') goes on")
    if op == "drop":
        for s in state["sources"]:
            if s["bench"] in (benches or []) and s.get("status") in (None, "queued"):
                s["status"] = "dropped"
        write_json(_merge_path(b), state, indent=2)
        return _next(store, b, state)
    if op == "resolved":
        if state.get("phase") != "conflict":
            raise BenchError("no conflict is waiting to be resolved")
        left = [f for f in state.get("conflicts", []) if _MARKERS.search(_text(b.ws, f))]
        if left:
            raise BenchError(f"conflict markers remain in {', '.join(left)}", hint="Resolve them, then call again.")
        current = state["sources"][state["at"]]
        current.update(status="applied", resolution=resolution)
        state.update(phase="measure", conflicts=[])
        write_json(_merge_path(b), state, indent=2)
        return _measure(b, state)
    return _next(store, b, state)


def _text(ws: Workspace, rel: str) -> str:
    try:
        with open(ws.path(rel), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _plan(store: BenchStore, b: Bench, benches: list[str]) -> dict:
    if not benches:
        benches = [n for n in store.names() if forked_from(store, n).get("parent") == b.name]
    sources, refused = [], []
    for child in benches:
        try:
            sources.append(_source(store, child))
        except BenchError as exc:
            refused.append({"bench": child, "why": exc.cause})
    sources.sort(key=lambda s: -(s["gain_pct"] or 0))
    shared = {}
    for i, a in enumerate(sources):
        for other in sources[i + 1:]:
            both = sorted(set(a["changed"]) & set(other["changed"]))
            if both:
                shared[f"{a['bench']} + {other['bench']}"] = both
    return replies.success({"bench": b.name, "sources": [_public(s) for s in sources], "refused": refused,
                            "overlapping": shared},
                           next=replies.proposal("lab_merge", op="start", name=b.name,
                                                 benches=[s["bench"] for s in sources]) if sources else None,
                           why="each fork's kept edit, largest gain first; edits that touch one file may conflict")


def _start(store: BenchStore, b: Bench, benches: list[str]) -> dict:
    rec = b.campaign()
    if rec.get("status") != "active" or rec.get("pending") is not None:
        raise BenchError(f"{b.name} needs an open campaign with no trial running to merge into")
    found = read_json(_merge_path(b), {}) or {}
    if found and found.get("phase") not in ("done", "dropped"):
        raise BenchError(f"a merge into {b.name} is under way", hint="lab_merge(op='next') goes on, op='report' reads it.")
    if snapshots.differing(b.ws, b.files(b.best()["trial"])):
        raise BenchError(f"{b.name}'s files are not its best's", hint="bench_decide(action='revert') first.")
    sources = []
    for child in benches:
        src = _source(store, child)
        sources.append({k: v for k, v in src.items() if k not in ("blobs",)} | {"status": "queued"})
    if not sources:
        raise BenchError("no fork to merge", hint="lab_merge(op='plan') lists what each fork kept.")
    sources.sort(key=lambda s: -(s["gain_pct"] or 0))
    state = {"started": _now(), "phase": "apply", "at": -1, "sources": sources, "campaign": b.active()}
    write_json(_merge_path(b), state, indent=2)
    return _next(store, b, state)


def _blobs_into(store: BenchStore, b: Bench, child: str, files: dict) -> None:
    """Copy the blobs *files* names from *child*'s store into *b*'s."""
    for sha in sorted({s for s in files.values() if s}):
        snapshots.put_blob(store.blobs(b.name), snapshots.read_blob(store.blobs(child), sha))


def _next(store: BenchStore, b: Bench, state: dict) -> dict:
    """Read the last merge trial's verdict, then put the next fork's edit on the files."""
    if state.get("phase") == "measure":
        current = state["sources"][state["at"]]
        row = next((r for r in reversed(b.ledger()) if r.get("note", "").startswith(f"merge: {current['bench']}")), None)
        if row is None:
            return _measure(b, state)
        current.update(status="measured", verdict=row["verdict"], merged_trial=row["trial"])
        if row["verdict"] != "accept":
            campaign.restore_files(b, b.files(b.best()["trial"]))
            current["status"] = "lost_in_merge"
        state["phase"] = "apply"
    if state.get("phase") == "paused":
        state["phase"] = "apply"
    if state.get("phase") == "conflict":
        return _conflict(b, state)
    while True:
        state["at"] += 1
        if state["at"] >= len(state["sources"]):
            state["phase"] = "done"
            write_json(_merge_path(b), state, indent=2)
            lost = [s["bench"] for s in state["sources"] if s.get("status") == "lost_in_merge"]
            return replies.success({"bench": b.name, "phase": "done", "sources": [_public(s) for s in state["sources"]],
                                    "best": b.best().get("trial")},
                                   warnings=[f"{', '.join(lost)} lost their gain in the merge: ask the user whether "
                                             "to keep them apart, drop them or rework the axis"] if lost else [],
                                   why="every fork's edit is merged and measured")
        current = state["sources"][state["at"]]
        if current.get("status") == "dropped":
            continue
        _blobs_into(store, b, current["bench"], {**current["base"], **current["edit"]})
        ours = snapshots.take(b.ws, store.blobs(b.name), sorted(set(current["base"]) | set(current["edit"])))
        merged, conflicts = snapshots.merge(store.blobs(b.name), current["base"], ours, current["edit"],
                                            labels=(b.name, current["bench"]))
        campaign.restore_files(b, {**ours, **merged})
        if conflicts:
            current.update(status="conflict", conflicts=conflicts)
            state.update(phase="conflict", conflicts=conflicts)
            write_json(_merge_path(b), state, indent=2)
            return _conflict(b, state)
        current["status"] = "applied"
        state["phase"] = "measure"
        write_json(_merge_path(b), state, indent=2)
        return _measure(b, state)


def _measure(b: Bench, state: dict) -> dict:
    current = state["sources"][state["at"]]
    return replies.success({"bench": b.name, "phase": "measure", "applied": _public(current)},
                           next=replies.proposal("bench_try", name=b.name,
                                                 note=f"merge: {current['bench']} ({current.get('axis')})"),
                           why="the fork's edit is on the files; measure it, then lab_merge(op='next')")


def _conflict(b: Bench, state: dict) -> dict:
    current = state["sources"][state["at"]]
    hunks = {}
    for rel in state.get("conflicts", []):
        text = _text(b.ws, rel).splitlines()
        at = [i for i, line in enumerate(text) if line.startswith("<<<<<<< ")][:6]
        hunks[rel] = ["\n".join(text[max(0, i - 3): i + 40]) for i in at]
    return replies.success({"bench": b.name, "phase": "conflict", "source": _public(current), "conflicts": hunks},
                           next=replies.proposal("lab_merge", op="resolved", name=b.name, resolution="<how>"),
                           why="both sides changed the same lines: a trivial overlap is resolved in the files; a "
                               "choice of method is the user's (ask, or lab_merge(op='pause', question=...))")
