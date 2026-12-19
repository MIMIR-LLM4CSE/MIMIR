"""The benches as the code map draws them (the state ``bench.map``): a bench's trials as
steps (what each changed against the best it was measured on, the dependencies those
files add or drop, its verdict, note and value, its profile in fractions of the
baseline's), several benches drawn together, the picker's line on each, the requests with
the trials their tag names, a lab merge or what merging forks promises, and what the map
may ask the model. Read from the store; rebuilt when a ledger or a profile moves."""

from __future__ import annotations

import os
import threading

from .. import code_map
from ..atomic import read_json
from ..paths.work_root import workspace_root
from . import lab, profiling, snapshots
from .campaign import Bench, to_start
from .errors import BenchError
from .ratchet import relative
from .store import BenchStore

_EDGE_FIELDS = ("from", "to", "line", "kind", "via", "sure", "breaks")
_KERNELS_SHOWN = 8
_CACHE: dict[str, tuple[tuple, dict]] = {}
_GUARD = threading.Lock()


def delta(value, incumbent) -> float | None:
    """The value against its incumbent's, as a fraction; None when either is missing."""
    if not isinstance(value, (int, float)) or not isinstance(incumbent, (int, float)) or not incumbent:
        return None
    return (value - incumbent) / abs(incumbent)


def campaign_of(b: Bench) -> str:
    """The campaign the map draws: the open one, else the last closed."""
    return b.active() or b.last()


# ── one bench ────────────────────────────────────────────────────────────────

def _missed(kind: str | None, moved: float | None, direction: str) -> dict:
    """A rejected trial's gain the margin or the rank test did not let through (``near_miss``), or its loss
    past the margin (``regressed``), as a fraction of the best's value."""
    if moved is None:
        return {}
    gain = -moved if direction != "max" else moved
    if kind in ("within_margin", "overlapping") and gain > 0:
        return {"near_miss": gain}
    return {"regressed": -gain} if kind == "regressed" and gain < 0 else {}


def session(store: BenchStore, name: str) -> dict:
    """The steps of bench *name*'s campaign, or {} when it has none."""
    try:
        b = Bench.open(store, name)
    except BenchError:
        return {}
    cid = campaign_of(b)
    if not cid:
        return {}
    stamp = (cid, _mtime(os.path.join(b.campaign_dir(cid), "ledger.jsonl")), _profiles_stamp(b, cid))
    key = f"{store.dir}\0{name}"
    with _GUARD:
        cached = _CACHE.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
    value = _build(store, b, cid)
    with _GUARD:
        _CACHE[key] = (stamp, value)
    return value


def _build(store: BenchStore, b: Bench, cid: str) -> dict:
    rows = b.ledger(cid)
    if not rows:
        return {}
    metric = b.cfg.goal.metric
    by_trial = {r["trial"]: r for r in rows}
    base = rows[0]
    base_value = (base.get("values") or {}).get(metric)
    memo: dict[int, dict] = {}
    steps: list[dict] = []
    # The metric on the scale where the campaign started, across its rebaselines.
    scale = to_start(b, cid)
    for row in rows[1:]:
        n = row["trial"]
        inc_n = row.get("incumbent") or 0
        inc = by_trial.get(inc_n, base)
        now_files, then_files = _files(b, n, cid), _files(b, inc_n, cid)
        now, then = _edges(store, b, n, now_files, memo), _edges(store, b, inc_n, then_files, memo)
        judged = (row.get("judged") or {}).get("action")
        values, inc_values = row.get("values") or {}, inc.get("values") or {}
        value = None if values.get(metric) is None else values[metric] * scale.get(n, 1.0)
        inc_value = None if inc_values.get(metric) is None else inc_values[metric] * scale.get(inc_n, 1.0)
        moved = delta(value, inc_value)
        steps.append({
            "n": n, "bench": b.name, "ts": row.get("at", ""), "run_id": str(n), "axis": row.get("note", ""),
            "verdict": "accept" if judged == "keep" else row.get("verdict", ""),
            **({"retired": (row.get("judged") or {}).get("reason", "")} if judged == "judge" else {}),
            **({"configured": row["configured"]} if row.get("configured") else {}),
            **_missed(row.get("kind"), moved, b.cfg.goal.direction),
            "value": value, "incumbent_run_id": str(inc_n), "incumbent_value": inc_value, "delta": moved,
            **{f"{pre}{k}": v.get(k) for k in ("peak_rss_mb", "peak_rss_total_mb")
               for pre, v in (("", values), ("incumbent_", inc_values))},
            "changed": snapshots.changed(then_files, now_files) if now_files else [],
            "added": [{k: now[e].get(k) for k in _EDGE_FIELDS} for e in sorted(set(now) - set(then))],
            "removed": [{k: then[e].get(k) for k in _EDGE_FIELDS} for e in sorted(set(then) - set(now))],
            "profile": scaled(b.profile(n, cid), value, base_value),
        })
    return {"bench": b.name, "metric": metric, "goal": "max" if b.cfg.goal.direction == "max" else "min",
            "baseline": {"run_id": "0", "value": base_value,
                         "peak_rss_mb": (base.get("values") or {}).get("peak_rss_mb"),
                         "profile": scaled(b.profile(0, cid), base_value, base_value)},
            "steps": steps}


def _files(b: Bench, n: int, cid: str) -> dict:
    try:
        return b.files(n, cid)
    except BenchError:
        return {}


def _edges(store: BenchStore, b: Bench, n: int, files: dict, memo: dict[int, dict]) -> dict:
    """The code map's edges with the files trial *n* snapshotted as it held them, keyed
    by (from, to, kind); the rest of the tree read from disk."""
    if n not in memo:
        overrides: dict[str, str | None] = {}
        for rel, sha in files.items():
            if not code_map.language_of(rel):
                continue
            try:
                overrides[rel] = None if sha is None else snapshots.read_blob(store.blobs(b.name), sha).decode(
                    "utf-8", errors="replace")
            except BenchError:
                continue
        m = code_map.scan(b.ws.root, overrides=overrides)
        memo[n] = {(e["from"], e["to"], e["kind"]): e for e in m["edges"]}
    return memo[n]


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _profiles_stamp(b: Bench, cid: str) -> tuple[int, float]:
    """How many of the campaign's trials hold a profile and when the latest was written."""
    pdir = os.path.join(b.store.lab(b.name), "profiles", cid)
    stamps = [_mtime(os.path.join(pdir, d, profiling.PROFILE_FILE))
              for d in (os.listdir(pdir) if os.path.isdir(pdir) else [])]
    return len(stamps), max(stamps, default=0.0)


# ── a profile in fractions of the baseline's ─────────────────────────────────

def scaled(prof: dict | None, value, baseline) -> dict | None:
    """*prof* scaled by *value* / *baseline*, so two trials' bars compare; None without one."""
    if not prof:
        return None
    numbers = isinstance(value, (int, float)) and isinstance(baseline, (int, float))
    scale = value / baseline if numbers and baseline else 1.0
    sections = {
        **({"gpu": _gpu(prof["gpu"], scale)} if prof.get("gpu") else {}),
        # Shares of the heap's peak, rates and percentages of peak: never scaled.
        **({"memory": {k: prof["memory"][k] for k in ("tool", "peak_mb", "files", "unavailable", "note")
                       if k in prof["memory"]}} if prof.get("memory") else {}),
        **{k: prof[k] for k in ("counters", "kernel_detail") if prof.get(k)},
    }
    if prof.get("unavailable"):
        return {"unavailable": prof["unavailable"], "tool": prof.get("tool", ""), **sections}
    return {"tool": prof.get("tool", ""), "samples": prof.get("samples", 0), "case": prof.get("case", ""),
            "files": _shares(prof.get("files"), scale),
            "outside": round(sum((prof.get("outside") or {}).values()) * scale, 5),
            **({"functions": {k: {"self": round((v.get("self") or 0) * scale, 5),
                                  "total": round((v.get("total") or 0) * scale, 5),
                                  **({"line": v["line"]} if v.get("line") else {})}
                              for k, v in prof["functions"].items()}} if prof.get("functions") else {}),
            **sections,
            **({"note": prof["note"]} if prof.get("note") else {})}


def _shares(shares: dict | None, scale: float) -> dict:
    return {k: round(v * scale, 5) for k, v in (shares or {}).items()}


def _gpu(g: dict, scale: float) -> dict:
    if g.get("unavailable"):
        return {"unavailable": g["unavailable"], "tool": g.get("tool", "")}
    return {"tool": g.get("tool", ""),
            "busy": round((g.get("busy") or 0) * scale, 5), "idle": round((g.get("idle") or 0) * scale, 5),
            "memcpy": _shares(g.get("memcpy"), scale), "files": _shares(g.get("files"), scale),
            "kernels": {k: {**v, "share": round((v.get("share") or 0) * scale, 5)}
                        for k, v in list((g.get("kernels") or {}).items())[:_KERNELS_SHOWN]},
            **{k: g[k] for k in ("memcpy_mb", "peak_device_mb") if g.get(k) is not None},
            **({"note": g["note"]} if g.get("note") else {})}


# ── several benches ──────────────────────────────────────────────────────────

def merged(store: BenchStore, names: list[str]) -> dict:
    """Every bench's steps as one session, in the order they settled, each value against
    its own baseline (1.0), so one line crosses metrics."""
    sessions = [s for s in (session(store, n) for n in names) if s.get("steps")]
    steps: list[dict] = []
    for s in sessions:
        base, goal = s["baseline"]["value"], s["goal"]
        for step in s["steps"]:
            now = relative(step["value"], base, goal)
            then = relative(step["incumbent_value"], base, goal)
            steps.append({**step, "value": now, "incumbent_value": then, "delta": delta(now, then),
                          "metric": s["metric"]})
    if not steps:
        return {}
    steps.sort(key=lambda step: step.get("ts") or "")
    for i, step in enumerate(steps):
        step["n"] = i + 1
    return {"bench": ", ".join(s["bench"] for s in sessions), "metric": "vs baseline", "goal": "min",
            "baseline": {"run_id": "", "value": 1.0, "profile": None}, "steps": steps}


def _gain(store: BenchStore, name: str) -> tuple[float | None, float | None]:
    """The best's value over the baseline's (1.0 is no gain), and 1 minus it."""
    s = session(store, name)
    if not s:
        return None, None
    best = next((st["value"] for st in reversed(s["steps"])
                 if st["verdict"] in ("accept", "baseline") and "retired" not in st),
                s["baseline"]["value"])
    rel = relative(best, s["baseline"]["value"], s["goal"])
    return rel, None if rel is None else round(1 - rel, 6)


def _line(store: BenchStore, name: str) -> dict:
    """One line of the picker: the bench's metric, its trials, its gain so far, whether
    its campaign is closed (``closed``: how it ended), its fork and its merge."""
    s = session(store, name)
    try:
        state = read_json(os.path.join(store.lab(name), "merge.json"), {}) or {}
        b = Bench.open(store, name)
        closed = "" if b.active() else str((b.campaign(campaign_of(b)) or {}).get("status") or "")
    except BenchError:
        state, closed = {}, ""
    fork = lab.forked_from(store, name)
    return {"name": name, "metric": s.get("metric", ""), "goal": s.get("goal", "min"),
            "steps": len(s.get("steps", [])), "gain": _gain(store, name)[1], "closed": closed,
            **({"fork_of": fork["parent"], "axis": fork.get("axis", "")} if fork.get("parent") else {}),
            "merge": bool(state), "sources": [x["bench"] for x in state.get("sources", [])]}


def _latest(store: BenchStore, names: list[str]) -> str:
    def moved(n: str) -> float:
        try:
            b = Bench.open(store, n)
        except BenchError:
            return 0.0
        cid = campaign_of(b)
        return _mtime(os.path.join(b.campaign_dir(cid), "ledger.jsonl")) if cid else 0.0
    return max(names, key=moved)


# ── merges ───────────────────────────────────────────────────────────────────

def _source(store: BenchStore, name: str) -> dict:
    s = session(store, name)
    files = sorted({f for st in s.get("steps", []) if st["verdict"] == "accept" and "retired" not in st
                    for f in st["changed"]})
    return {"bench": name, "relative": _gain(store, name)[0], "files": files}


def forecast(store: BenchStore, names: list[str]) -> dict:
    """What merging the benches *names* promises: each one's gain alone and files, the files
    two of them share, and the ones that kept nothing."""
    sources, refused = [], []
    for n in names:
        src = _source(store, n)
        if src["relative"] is None or src["relative"] >= 1.0 or not src["files"]:
            refused.append({"bench": n, "why": "it kept nothing beyond its baseline"})
        else:
            sources.append(src)
    return {"sources": sources, "pairs": _pairs(sources, {}), "refused": refused}


def _pairs(sources: list[dict], conflicts: dict[str, list[str]]) -> list[dict]:
    """The files two sources both change, and those of them a merge conflicted on."""
    return [{"a": a["bench"], "b": o["bench"], "shared": both,
             "conflicts": [f for f in both if f in conflicts.get(a["bench"], []) + conflicts.get(o["bench"], [])]}
            for i, a in enumerate(sources) for o in sources[i + 1:]
            if (both := sorted(set(a["files"]) & set(o["files"])))]


def _in_merge(steps: dict[int, dict], src: dict, alone: float | None) -> dict | None:
    """A measured source's gain in the merge (its trial against the best it was put on, of
    the parent's *steps* by number) beside its gain alone, over every case; flagged when
    the merge lost it."""
    step = steps.get(src.get("merged_trial", -1))
    if step is None or not step.get("value") or not step.get("incumbent_value"):
        return None
    rel = step["value"] / step["incumbent_value"]
    return {"bench": src["bench"], "case": "every case", "alone": alone, "in_merge": rel,
            "interaction": rel / alone if alone else None, "flagged": src.get("status") == "lost_in_merge"}


def merge_view(store: BenchStore, name: str) -> dict | None:
    """A lab merge into bench *name* as the map draws it, or None."""
    state = read_json(os.path.join(store.lab(name), "merge.json"), {}) or {}
    if not state:
        return None
    srcs = state.get("sources", [])
    at = srcs[state["at"]] if 0 <= state.get("at", -1) < len(srcs) else {}
    rel, _ = _gain(store, name)
    sources = [{"bench": s["bench"], "relative": None if s.get("gain_pct") is None else 1 - s["gain_pct"] / 100,
                "files": s.get("changed", [])} for s in srcs]
    conflicts = {s["bench"]: s.get("conflicts", []) for s in srcs}
    steps = {st["n"]: st for st in session(store, name).get("steps", [])}
    kernels = [k for s, src in zip(srcs, sources, strict=True) if (k := _in_merge(steps, s, src["relative"]))]
    return {"phase": state.get("phase", ""), "sources": sources, "pairs": _pairs(sources, conflicts),
            "merged": [{"bench": s["bench"], "conflicts": conflicts[s["bench"]], "resolution": s.get("resolution", "")}
                       for s in srcs if s.get("status") in ("applied", "measured", "lost_in_merge")],
            "dropped": [s["bench"] for s in srcs if s.get("status") == "dropped"],
            "conflict": {"bench": at["bench"], "files": state.get("conflicts", [])} if state.get("phase") == "conflict" else None,
            "question": {"bench": at.get("bench", ""), "question": state["question"]}
            if state.get("phase") == "paused" and state.get("question") else None,
            "kernels": kernels,
            "whole": {"relative": rel} if state.get("phase") == "done" else None}


# ── requests and asks ────────────────────────────────────────────────────────

_LIVE = ("open", "studying", "trying")


def offer(action_id: str, prompt: str, **args) -> dict:
    """An action asking the model through *prompt*, *args* fixed by the server."""
    return {"id": action_id, "prompt": prompt, **({"args": args} if args else {})}


def asks_for(known: list[str]) -> list[dict]:
    """What the map may ask: a request from its form; with benches, a profile of the code as
    it stands; with two, a merge of those ticked."""
    return ([offer("request", "open_request")] + ([offer("profile", "profile_bench")] if known else [])
            + ([offer("merge", "merge_benches")] if len(known) > 1 else []))


def requests_view(store: BenchStore, names: list[str]) -> list[dict]:
    """The requests on the benches *names*, each with the trials its tag names against the
    value it started from; one with trials and no conclusion is being tried."""
    out = []
    for name in names:
        try:
            b = Bench.open(store, name)
        except BenchError:
            continue
        s = session(store, name)
        values = {st["n"]: st["value"] for st in s.get("steps", [])} | {0: (s.get("baseline") or {}).get("value")}
        for row in lab.requests(b):
            start = values.get(row.get("from_trial") or 0)
            mine = []
            for st in s.get("steps", []):
                tag = lab.request_of(st.get("axis", ""))
                if tag and tag[0] == row.get("id"):
                    mine.append({"run_id": st["run_id"], "variant": tag[1], "axis": st["axis"], "verdict": st["verdict"],
                                 "value": st["value"], **{k: st[k] for k in ("retired", "near_miss", "regressed") if k in st},
                                 "delta": delta(st["value"], start)})
            status = row.get("status", "open")
            if mine and not row.get("conclusion") and status in ("open", "studying", "proposed"):
                status = "trying"
            rid = row.get("id", "")
            actions = ([offer("try", "try_request", bench=name, request_id=rid)]
                       if row.get("mode") == "study" and status == "proposed" else []) \
                + ([offer("drop", "drop_request", bench=name, request_id=rid)] if status in (*_LIVE, "proposed") else [])
            out.append({**{k: row.get(k) for k in ("id", "token", "mode", "kind", "targets", "idea", "variants",
                                                   "source", "constraints", "summary", "conclusion", "session")},
                        "ts": row.get("at", ""), "status": status, "bench": name, "metric": s.get("metric", ""),
                        "start_value": start, "steps": mine, "actions": actions})
    return out


# ── what the tab is sent ─────────────────────────────────────────────────────

def _trees(store: BenchStore) -> dict[str, list[str]]:
    """The benches by the tree each measures (a fork's is a sub-agent's copy)."""
    out: dict[str, list[str]] = {}
    for name, row in store.index().items():
        if name in store.names():
            out.setdefault(os.path.realpath(str((row or {}).get("workspace") or "")), []).append(name)
    return out


def answer(store: BenchStore, bench: str = "", combined: bool = False, selected: list[str] | None = None,
           root: str = "") -> dict:
    """The steps of *bench* (else the one that moved last), of the benches *selected*
    together, or of every bench of the tree at once when *combined*; with the picker's
    lines, the requests, a merge or what merging promises, the tree drawn (``root``) and
    the others holding benches (``trees``)."""
    here = os.path.realpath(workspace_root())
    tree = os.path.realpath(root) if root else here
    by_tree = _trees(store)
    known = sorted(by_tree.get(tree, []))
    place = {"root": tree, "here": tree == here, "store": store.dir, "actions": asks_for(known),
             "trees": [{"root": t, "here": t == here, "benches": sorted(ns)} for t, ns in sorted(by_tree.items())
                       if t != tree] + ([{"root": here, "here": True, "benches": []}]
                                        if tree != here and here not in by_tree else [])}
    asked = requests_view(store, known)
    if not known:
        return {"steps": [], "requests": asked, **place} if place["trees"] else {"actions": place["actions"]}
    picked = [n for n in dict.fromkeys(selected or []) if n in known]
    latest = _latest(store, known)
    name = bench if bench in known else latest
    together = picked if len(picked) > 1 else known if combined else []
    value = merged(store, together) if together else session(store, name)
    out = {"steps": [], **value, "benches": known, "latest": latest,
           "benches_meta": [_line(store, n) for n in known], "combined": bool(together and value),
           "requests": asked, **place}
    if len(picked) > 1:
        out["selected"] = picked
        fc = forecast(store, picked)
        merging = [x["bench"] for x in fc["sources"]] + [x["bench"] for x in fc["refused"]]
        out["forecast"] = {**fc, "actions": [offer("merge", "merge_benches", benches=merging)] if len(merging) > 1 else []}
    elif not together and (state := merge_view(store, value.get("bench") or name)):
        out["merge"] = state
    return out
