"""A modest gain its draws leave in doubt, measured again: the best's own draws date from the
day it was kept, so both are drawn anew by turns, and both measures judged together."""

from __future__ import annotations

import os
import statistics

from .. import measure, versions
from ..ratchet import MIN_IMPROVEMENT, RANK_MIN_DRAWS, better_by_rank, better_over, is_improvement, relative
from .records import Bench
from .turns import by_turns, copy_of, keep_copy

# A gain past this share of the best is never in doubt.
MODEST = 0.25
# Under it, one is when identical code would rank as well more often than this, or when it
# stands less than this many margins from the best.
_SURE_P = 0.01
_SURE_MARGINS = 2.0


def doubtful(b: Bench, best: dict, record: dict, margin: float) -> bool:
    """Whether *record*'s gain on the goal, past its *margin*, is to be measured again. Its own
    draws count beside the best's, as a machine that drifts spreads them."""
    metric, goal = b.cfg.goal.metric, b.cfg.goal.direction
    new, old = record["draws"].get(metric) or [], (best.get("draws") or {}).get(metric) or []
    held = relative(record["values"].get(metric), (best.get("values") or {}).get(metric), goal)
    if not b.cfg.target.local or held is None or min(len(new), len(old)) < RANK_MIN_DRAWS:
        return False
    p = better_by_rank(new, old, goal)
    return 0 < 1 - held < MODEST and (p is None or p > _SURE_P
                                      or 1 - held < _SURE_MARGINS * max(margin, measure.noise(new)))


def measured_again(b: Bench, best: dict, record: dict) -> dict:
    """The best and the trial drawn anew by turns: ``confirmed`` when the new draws show a gain
    of their own and the two measures together rank it past doubt, with both medians and
    ``p_value``; ``not_run``, the reason, when they could not be."""
    metric, goal, number = b.cfg.goal.metric, b.cfg.goal.direction, record["trial"]
    if why := versions.unusable(b.ws, copy_of(b, best["trial"])):
        return {"not_run": f"the best cannot run beside it: {why}"}
    if why := keep_copy(b, number):
        return {"not_run": f"it cannot run beside the best: {why}"}
    first = record["draws"][metric], best["draws"][metric]
    series, cause = by_turns(b, {"best": best["trial"], "trial": number}, os.path.join(b.trial_dir(number), "again"),
                             len(first[0]))
    if cause:
        return {"not_run": cause}
    new, old = series["trial"], series["best"]
    p = better_over([first, (new, old)], goal)
    here = statistics.median(new), statistics.median(old)
    return {"confirmed": is_improvement(*here, goal, MIN_IMPROVEMENT) and p is not None and p <= _SURE_P,
            "trial": here[0], "best": here[1], "p_value": None if p is None else round(p, 4),
            "draws": {"trial": new, "best": old}}
