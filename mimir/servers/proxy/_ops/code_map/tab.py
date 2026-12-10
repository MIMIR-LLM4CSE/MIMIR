"""What the map tab is sent: one session's steps (or several drawn together), the proxies
it can switch between with a line on each, the R&D requests with the runs that tried
them, and, for proxies ticked together, what merging them promises; the tree it draws, and
the user's other trees holding proxies, which it can move to."""
from __future__ import annotations

import os

from ..._lib import history, requests
from .....shared.atomic import read_json
from .....shared.bench.ratchet import baseline_value, relative
from ..._lib.ratchet_store import load_best, read_ledger
from .. import merge_sources
from ..asks import offer
from .session import delta, merged, session
from ..._lib.store import Store


def proxies(st: Store) -> list[str]:
    """The sessions the tab can draw: the live ones, then the frozen ones."""
    return st.opt_sessions() + history.keys(st)


def warm(st: Store) -> None:
    """Build what the tab is first sent, so its first open does not pay for reading every
    snapshot back: run in the background as the server starts. Nothing without a session."""
    try:
        if proxies(st):
            answer(st)
    except Exception:   # a warm-up that fails leaves the first open to build it
        pass


def trees(st: Store) -> list[dict]:
    """The trees the tab can move to from *st*'s: the workspace's, and every other one
    whose store holds sessions, each with its proxies."""
    here = Store.at()
    out = []
    for other in Store.known():
        if os.path.realpath(other.dir) == os.path.realpath(st.dir):
            continue
        names = proxies(other)
        if names or other == here:
            out.append({"root": other.root, "here": other == here, "proxies": names})
    return out


def answer(st: Store, proxy_name: str = "", combined: bool = False, selected: list[str] | None = None) -> dict:
    """The steps of *proxy_name* (else the latest session's), of
    the proxies *selected* together, or of every proxy at once when *combined*; with the
    proxies it can switch between, a line on each. Two proxies or more selected also bring
    what merging them promises (``merge_sources.forecast``). With them, the tree drawn
    (``root``, ``here`` when it is the workspace's, ``store``) and the others (``trees``)."""
    known = proxies(st)
    asked = requests_view(st)
    place = {"root": st.root, "here": not st.elsewhere(), "store": st.dir, "trees": trees(st),
             "actions": asks_for(known)}
    if not known:
        return {"steps": [], "requests": asked, **place} if asked or place["trees"] else {"actions": asks_for(known)}
    picked = [n for n in dict.fromkeys(selected or []) if n in known]
    # A name the tab sends is one it was given; any other reads as the latest.
    latest = _latest(st, known)
    name = proxy_name if proxy_name in known else latest
    together = picked if len(picked) > 1 else known if combined else []
    value = merged(st, together) if together else session(st, name)
    # Always a list of steps, even empty: the tab still offers the other proxies.
    out = {"steps": [], **value, "proxies": known, "latest": latest,
           "proxies_meta": [_line(st, n) for n in known],
           "combined": bool(together and value), "requests": asked, **place}
    if len(picked) > 1:
        out["selected"] = picked
        forecast = merge_sources.forecast(st, picked)
        merging = [x["proxy"] for x in forecast.get("sources", [])] + [x["proxy"] for x in forecast.get("refused") or []]
        # Whatever it promises: it is the model's to say what cannot be merged.
        out["forecast"] = {**forecast, "actions": [offer("merge", "merge_proxies", proxies=merging)]
                           if len(merging) > 1 else []} if forecast else {}
    elif not together:
        # A merge session draws its sources, the whole and the one-at-a-time chain.
        state = value.get("merge") or (read_json(st.merge_file(value["proxy"])) if value.get("proxy") else None)
        if state:
            out["merge"] = merge_view(state)
    return out


def merge_view(state: dict) -> dict:
    """A merge's state as the map draws it. One kept from before merges were git's (all at
    once, then one at a time; frozen on the map) reads as done: the proxies it kept as
    merged, those it set aside as taken back out, its measured gain as the whole's."""
    if "final" not in state and "expected" not in state:
        return state
    final = state.get("final") or {}
    return {
        "phase": "done", "sources": state.get("sources", []), "pairs": state.get("pairs", []),
        "merged": [{"proxy": p, "conflicts": [], "resolution": ""} for p in final.get("kept", [])],
        "dropped": [x["proxy"] for x in final.get("set_aside", [])],
        "conflict": None, "question": None, "kernels": None,
        "whole": {"relative": final.get("relative")} if final else None,
    }


def _latest(st: Store, names: list[str]) -> str:
    """The session that moved last: its ledger, or when it was frozen."""
    def mtime(n: str) -> float:
        try:
            return os.path.getmtime(history.path(st, n) if history.is_key(n) else st.opt_ledger_file(n))
        except OSError:
            return 0.0
    return max(names, key=mtime)


def _gain(rel: float | None) -> float | None:
    """1 - best/baseline, whatever the goal."""
    return None if rel is None else round(1 - rel, 6)


def _line(st: Store, name: str) -> dict:
    """One line of the picker: where the session ran, its metric, how many runs it settled
    and its gain so far."""
    if history.is_key(name):
        s = history.read(st, name)
        base, goal = (s.get("baseline") or {}).get("value"), s.get("goal", "min")
        kept = (relative(step["value"], base, goal) for step in s.get("steps", []) if step.get("verdict") == "accept")
        state = s.get("merge") or {}
        return {"name": name, "branch": "", "metric": s.get("metric", ""), "goal": goal,
                "steps": len(s.get("steps", [])), "gain": _gain(min((r for r in kept if r is not None), default=None)),
                "frozen": (s.get("frozen") or {}).get("why", "frozen"),
                "merge": bool(state), "sources": [x["proxy"] for x in state.get("sources", [])]}
    cfg = st.load_opt_config(name) or {}
    rows = read_ledger(st, name)
    goal = cfg.get("primary_goal", "min")
    state = read_json(st.merge_file(name)) or {}
    return {"name": name, "branch": cfg.get("branch", ""), "metric": cfg.get("primary_metric", ""), "goal": goal,
            "steps": max(0, len(rows) - bool(cfg.get("baseline_run_id"))),
            "gain": _gain(relative((load_best(st, name) or {}).get("primary_value"), baseline_value(cfg, rows), goal)),
            "frozen": "",
            "merge": bool(cfg.get("merge")), "sources": [x["proxy"] for x in state.get("sources", [])]}


def _steps_of(st: Store, name: str) -> list[dict]:
    """A proxy's steps, its frozen sessions' first: a request tried before a clean or a
    re-baseline keeps its runs."""
    keys = [k for k in history.keys(st) if history.proxy_of(k) == name] + [name]
    return [step for k in keys for step in session(st, k).get("steps", [])]


def asks_for(known: list[str]) -> list[dict]:
    """What the tab may ask the model, the reader adding the rest: a request from its form,
    with or without a session; with *known* proxies, a profile of the code as it is now, and
    with two, a merge of those ticked."""
    return ([offer("request", "open_request")] + ([offer("profile", "profile_session")] if known else [])
            + ([offer("merge", "merge_proxies")] if len(known) > 1 else []))

# A request still at work, which can be dropped.
_LIVE = ("open", "studying", "trying")


def request_actions(row: dict) -> list[dict]:
    """What a request offers: to try what a study proposed, to drop one at work."""
    status, rid = row["status"], row.get("id") or ""
    return ([offer("try", "try_request", request_id=rid)] if row.get("mode") == "study" and status == "proposed" else []) \
        + ([offer("drop", "drop_request", request_id=rid)] if status in _LIVE or status == "proposed" else [])


_REQUEST_FIELDS = ("id", "token", "ts", "mode", "kind", "targets", "idea", "variants",
                   "source", "constraints", "summary", "conclusion", "session")


def requests_view(st: Store) -> list[dict]:
    """The R&D requests with the runs that tried them: those of their start's proxy whose
    axis names them, each against the value the request started from. A request with runs
    and no conclusion is being tried, whatever its status says."""
    out = []
    for row in requests.load(st):
        start = row.get("start") or {}
        attached = set(row.get("runs") or [])
        mine = []
        for step in _steps_of(st, start["proxy"]) if start.get("proxy") else []:
            tag = requests.axis_of(step.get("axis", ""))
            # By its axis tag, or attached to the request after the fact.
            if not (tag and tag[0] == row.get("id")) and step.get("run_id") not in attached:
                continue
            mine.append({"run_id": step["run_id"], "variant": tag[1] if tag else None, "axis": step["axis"],
                         "verdict": step["verdict"], "value": step["value"],
                         **{k: step[k] for k in ("near_miss", "regressed", "retired") if k in step},
                         "delta": delta(step["value"], start.get("value"))})
        status = row.get("status", "open")
        if mine and not row.get("conclusion") and status in ("open", "studying", "proposed"):
            status = "trying"
        view = {**{k: row.get(k) for k in _REQUEST_FIELDS},
                "status": status, "proxy": start.get("proxy", ""), "metric": start.get("metric", ""),
                "start_value": start.get("value"), "steps": mine}
        out.append({**view, "actions": request_actions(view)})
    return out
