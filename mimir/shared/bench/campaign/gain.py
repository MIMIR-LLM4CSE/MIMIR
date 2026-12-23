"""The campaign's gain: every trial on the scale where it started, the curve and the best."""

from __future__ import annotations

from ..ratchet import relative
from .records import Bench, is_base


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
    and the gain over the campaign is the product of each stretch's. A trial the best ran
    ``beside``, on its node, is scaled by that run likewise. A rebaseline whose
    configuration is an improvement like an edit (``counted``) moves no scale."""
    primary, factor, best, out = b.cfg.goal.metric, 1.0, None, {}
    for row in b.ledger(cid):
        value = (row.get("values") or {}).get(primary)
        if (row.get("kind") == "rebaseline" and row.get("verdict") == "baseline" and best and value
                and not row.get("counted")):
            factor *= best / value
        beside = (row.get("beside") or {}).get(primary)
        out[row["trial"]] = own = factor * best / beside if best and beside else factor
        if _kept(row) and value is not None:
            best, factor = value, own
    return out


def _on_start(value: float | None, factor: float) -> float | None:
    return None if value is None else round(value * factor, 6)


def curve(b: Bench, cid: str = "") -> list[dict]:
    """The trials of campaign *cid* (the open one by default) as points: each one's value as
    measured and on the start's scale (``to_start``), verdict and kind, whether it measured
    the best's files (``is_base``) and which tables of bench.toml changed under them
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
                    "kind": row.get("kind"), "base": is_base(row), "kept": kept, "note": row.get("note", ""),
                    "best": best, **({"configured": row["configured"]} if row.get("configured") else {})})
    return out


def campaign_gain(b: Bench, rec: dict, best: dict, cid: str = "") -> dict:
    """The best as measured and on the start's scale, and the gain over the campaign: the share
    of the start's time saved, or for a metric to maximise of the time its throughput stands for
    (twice as much is 50 %)."""
    primary = b.cfg.goal.metric
    top = best.get("values", {}).get(primary)
    on_start = _on_start(top, to_start(b, cid).get(best.get("trial", 0), 1.0))
    base = (rec.get("baseline") or {}).get(primary)
    held = relative(on_start, base, b.cfg.goal.direction)
    return {"best": {"trial": best.get("trial"), "value": top, "on_start": on_start},
            "gain_pct": None if held is None else round((1 - held) * 100, 2)}
