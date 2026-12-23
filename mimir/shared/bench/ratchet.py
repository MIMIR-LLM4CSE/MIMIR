"""The ratchet's decisions: a trial's verdict against the best over its objectives, the rank
test on two sets of draws, and the measurement policy (replicates, the noise a baseline
may have). Pure: the bench's campaign keeps the records.
"""

from __future__ import annotations

import math
from collections import Counter

from . import metric_catalog


# The least a trial must gain to be kept, unless the best's own draws move more.
MIN_IMPROVEMENT = 0.02


# ── verdict logic ─────────────────────────────────────────────────────────────

def is_improvement(new, old, goal: str, min_improvement: float = 0.0) -> bool:
    """True iff *new* beats *old* by more than a relative *min_improvement* margin.

    ``goal == "max"`` treats larger as better; anything else minimizes.  A missing
    *old* (no incumbent) counts as an improvement; a missing *new* never does.
    """
    if new is None:
        return False
    if old is None:
        return True
    try:
        new = float(new)
        old = float(old)
    except (TypeError, ValueError):
        return False
    tol = abs(old) * float(min_improvement)
    return new > old + tol if goal == "max" else new < old - tol


def relative(value, base, goal: str) -> float | None:
    """*value* against *base*, lower is better whatever the goal: 0.8 is a fifth better, for
    a time or a throughput alike. None when either is missing or zero."""
    if not isinstance(value, (int, float)) or not isinstance(base, (int, float)) or not base or not value:
        return None
    return round(value / base if goal != "max" else base / value, 6)


def _within_noise(new, old, goal: str, margin: float) -> bool:
    """True iff *new* is no worse than *old* by more than a relative *margin*."""
    if new is None or old is None:
        return old is None and new is not None
    try:
        new, old = float(new), float(old)
    except (TypeError, ValueError):
        return False
    tol = abs(old) * float(margin)
    return new >= old - tol if goal == "max" else new <= old + tol


def objectives_verdict(feasible: bool, values: dict, best_values: dict | None,
                       objectives: list[dict], margins: dict, neutral: bool = False,
                       ranks: tuple[float | None, float | None] = (None, None),
                       ) -> tuple[str | None, list, list]:
    """The verdict against several objectives, with those bettered (past their margin) and
    worsened (past their tolerance). Better on some and worse on none accepts; better on none
    rejects, a *neutral* refactor no worse on any kept; better and worse is ``tradeoff``.
    *ranks*, the rank test's chances for the primary's draws being better then worse, hold a
    gain or a loss on the primary to ``RANK_ALPHA`` as well.
    """
    primary = objectives[0]["metric"]
    if not feasible:
        return ("reject" if best_values is not None else None), [], []
    if best_values is None:
        return ("accept" if values.get(primary) is not None else None), [], []
    if values.get(primary) is None:
        return "reject", [], []
    better, worse = [], []
    for objective in objectives:
        name, goal = objective["metric"], objective.get("goal", "min")
        value, base = values.get(name), best_values.get(name)
        if value is None or base is None:
            continue
        margin = margins.get(name, 0.0)
        tolerance = objective.get("tolerance")
        p_better, p_worse = ranks if objective is objectives[0] else (None, None)
        if is_improvement(value, base, goal, margin) and (p_better is None or p_better <= RANK_ALPHA):
            better.append(name)
        elif (not _within_noise(value, base, goal, max(margin, tolerance if tolerance is not None else margin))
              and (p_worse is None or p_worse <= RANK_ALPHA)):
            worse.append(name)
    if better and worse:
        return "tradeoff", better, worse
    if better:
        return "accept", better, worse
    return ("accept" if neutral and not worse else "reject"), better, worse


# ── the draws of a timing ─────────────────────────────────────────────────────

# A gain is kept only when the draws of the run rank below the best's with at most this
# chance of arising from two runs of the same code.
RANK_ALPHA = 0.05
# Fewer draws than this a side, and the median alone decides, as before.
RANK_MIN_DRAWS = 3
# Past this many pairs of draws the exact count gives way to the normal approximation.
_EXACT_PAIRS = 400


def _numbers(draws: list) -> list[float]:
    return [float(x) for x in draws if isinstance(x, (int, float))]


def _u_statistic(a: list[float], b: list[float]) -> float:
    """How many pairs put *a* below *b*, a tie counting half."""
    return sum(1.0 if x < y else 0.5 if x == y else 0.0 for x in a for y in b)


def rank_test(a: list[float], b: list[float]) -> float | None:
    """One-sided Mann–Whitney: the chance that draws of one code rank *a* this far below *b*.

    A small value says *a* is lower (faster, for a time) than *b* beyond what their noise
    gives. None with fewer than ``RANK_MIN_DRAWS`` a side.
    """
    return _rank_test_over([(a, b)])


def _rank_test_over(measures: list[tuple[list[float], list[float]]]) -> float | None:
    """``rank_test`` over several measures of the same two codes, each ranked within itself, so
    that a machine which moved between two of them favours neither side.

    Exact over every ordering of the pooled draws while they are few, normal past that.
    """
    numbers = [(_numbers(a), _numbers(b)) for a, b in measures]
    if not numbers or any(min(len(a), len(b)) < RANK_MIN_DRAWS for a, b in numbers):
        return None
    observed = sum(_u_statistic(a, b) for a, b in numbers)
    if all(len(a) * len(b) <= _EXACT_PAIRS for a, b in numbers):
        counts = {0.0: 1}
        for a, b in numbers:
            one = _u_counts(a, b)
            added: dict[float, int] = {}
            for u, n in counts.items():
                for v, m in one.items():
                    added[u + v] = added.get(u + v, 0) + n * m
            counts = added
        return sum(n for u, n in counts.items() if u >= observed - 1e-9) / sum(counts.values())
    variance = sum(_u_variance(a, b) for a, b in numbers)
    if not variance:
        return 1.0
    z = (observed - sum(len(a) * len(b) for a, b in numbers) / 2 - 0.5) / math.sqrt(variance)
    return 0.5 * math.erfc(z / math.sqrt(2))


def _u_counts(a: list[float], b: list[float]) -> dict[float, int]:
    """How many orderings of the pooled draws give each value of ``_u_statistic``: the values
    are dealt to the two sides from the lowest up, those tied together."""
    dealt = {(0, 0.0): 1}      # (how many went to a's side, the pairs won so far): orderings
    for _value, tied in sorted(Counter(a + b).items()):
        after: dict[tuple[int, float], int] = {}
        for (below, u), ways in dealt.items():
            for mine in range(min(tied, len(a) - below) + 1):
                theirs = tied - mine
                key = (below + mine, u + (below + mine / 2) * theirs)
                after[key] = after.get(key, 0) + ways * math.comb(tied, mine)
        dealt = after
    return {u: ways for (mine, u), ways in dealt.items() if mine == len(a)}


def _u_variance(a: list[float], b: list[float]) -> float:
    """The variance of ``_u_statistic`` over those orderings, its ties counted."""
    n, m = len(a), len(b)
    ties = Counter(a + b)
    correction = sum(t ** 3 - t for t in ties.values()) / ((n + m) * (n + m - 1))
    return n * m / 12 * ((n + m + 1) - correction)


def better_by_rank(new: list[float], old: list[float], goal: str) -> float | None:
    """The rank test's chance that *new* beats *old* as noise would, for *goal*."""
    return better_over([(new, old)], goal)


def better_over(measures: list[tuple[list[float], list[float]]], goal: str) -> float | None:
    """``better_by_rank`` over several measures, each ``(new, old)``, judged together."""
    sign = -1.0 if goal == "max" else 1.0
    return _rank_test_over([([sign * x for x in new], [sign * x for x in old]) for new, old in measures])


# ── measurement policy ────────────────────────────────────────────────────────

# Replicates per case when the primary metric is a noisy one and the caller expressed no
# preference. Three is the smallest number with a middle — enough for a median to mean
# something, cheap enough to be the default.
_AUTO_REPEAT = 3


def effective_repeat(asked: int, metric: str) -> int:
    """How many times to measure each case: what was asked, else what *metric* needs."""
    if asked > 0:
        return asked
    return _AUTO_REPEAT if metric in metric_catalog.NOISY_METRICS else 1


# A baseline whose draws spread past this share of their median is no reference: a quiet
# laptop spreads a one-second run by 10 to 20 %.
NOISE_CEILING = 0.5


