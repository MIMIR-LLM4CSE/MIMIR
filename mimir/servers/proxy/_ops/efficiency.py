"""What an optimisation session cost and what it bought (``proxy_eval_status(op='efficiency')``).

Its runs by verdict; its time, as building, measuring and the rest, with the idle
stretches (no run for half an hour) set apart; the gain its best holds over its baseline,
and that gain per hour of work. Read from every run's directory, which a rebaseline never
moves, so the runs before one count too.
"""
from __future__ import annotations

import os
from datetime import datetime

from .._lib.ratchet_store import load_best, read_ledger
from ....shared.bench.ratchet import relative
from .._lib.store import run_dir_names
from ....shared.atomic import read_json
from . import err, ok
from .._lib.store import Store

# A gap between two runs longer than this is the session left alone, not worked on.
IDLE_GAP_S = 30 * 60


def _when(text: str | None) -> float | None:
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except (TypeError, ValueError):
        return None


def _span(run_dir: str) -> tuple[float | None, float | None, float, float]:
    """``(start, end, build_s, measure_s)`` of one run, from its own files."""
    cfg = read_json(os.path.join(run_dir, "config.json")) or {}
    metrics = read_json(os.path.join(run_dir, "metrics.json")) or {}
    build_s = float(metrics.get("build_s") or 0.0)
    measure_s = sum(float((r.get("metrics") or {}).get("wall_time_s")
                          or (r.get("metrics") or {}).get("time_s") or 0.0)
                    * max(1, int(cfg.get("repeat") or 1))
                    for r in metrics.get("results") or [])
    return _when(cfg.get("started_at")), _when(metrics.get("completed_at")), build_s, measure_s


def report(st: Store, proxy_name: str = "") -> dict:
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.")
    name = cfg.get("proxy_name", "")
    session_dir = st.opt_session_runs_dir(name)
    spans = sorted(((start, end, build, measure)
                    for start, end, build, measure in
                    (_span(os.path.join(session_dir, d)) for d in run_dir_names(session_dir))
                    if start is not None), key=lambda s: s[0])
    building = sum(s[2] for s in spans)
    measuring = sum(s[3] for s in spans)
    worked = idle = 0.0
    for (start, end, *_), nxt in zip(spans, spans[1:] + [None]):
        finish = end if end is not None else start
        worked += max(0.0, finish - start)
        if nxt is not None:
            gap = max(0.0, nxt[0] - finish)
            if gap > IDLE_GAP_S:
                idle += gap
            else:
                worked += gap
    verdicts: dict[str, int] = {}
    for row in read_ledger(st, name):
        verdicts[row.get("verdict") or "unsettled"] = verdicts.get(row.get("verdict") or "unsettled", 0) + 1
    best = load_best(st, name) or {}
    rows = {r.get("run_id"): r for r in read_ledger(st, name)}
    base = rows.get(cfg.get("baseline_run_id") or "") or {}
    goal = cfg.get("primary_goal", "min")
    rel = relative(best.get("primary_value"), base.get("primary_value"), goal)
    hours = worked / 3600.0
    out: dict = {
        "proxy_name": name, "runs": len(spans), "verdicts": verdicts,
        "time_s": {"worked": round(worked, 1), "building": round(building, 1),
                   "measuring": round(measuring, 1),
                   "rest": round(max(0.0, worked - building - measuring), 1),
                   "idle_set_apart": round(idle, 1)},
    }
    if rel is not None and best.get("run_id") != base.get("run_id"):
        gain = 1 - rel
        out["gain"] = {"best_run_id": best.get("run_id"), "baseline_run_id": base.get("run_id"),
                       "relative": round(gain, 4),
                       **({"p_value": rows.get(best.get("run_id"), {}).get("p_value")}
                          if rows.get(best.get("run_id"), {}).get("p_value") is not None else {}),
                       **({"per_hour": round(gain / hours, 4)} if hours > 0 else {})}
    if building > measuring and building > 0:
        out["note"] = (f"Building took {building / max(worked, 1):.0%} of the time worked, "
                       "more than measuring: a cheaper build pays for every later variant.")
    return ok(out)
