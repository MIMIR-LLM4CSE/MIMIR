"""The ratchet's decisions: a trial's verdict against the best over its objectives, the rank
test on two sets of draws, and the measurement policy (replicates, the noise a baseline
may have). Pure: the bench's campaign keeps the records.
"""

from __future__ import annotations

import itertools
import math

from . import metric_catalog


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
# Past this many orderings the exact count gives way to the normal approximation.
_EXACT_ORDERINGS = 200_000


def _u_statistic(a: list[float], b: list[float]) -> float:
    """How many pairs put *a* below *b*, a tie counting half."""
    return sum(1.0 if x < y else 0.5 if x == y else 0.0 for x in a for y in b)


def rank_test(a: list[float], b: list[float]) -> float | None:
    """One-sided Mann–Whitney: the chance that draws of one code rank *a* this far below *b*.

    A small value says *a* is lower (faster, for a time) than *b* beyond what their noise
    gives. Exact over every ordering of the pooled draws while they are few, normal past
    that. None with fewer than ``RANK_MIN_DRAWS`` a side.
    """
    a = [float(x) for x in a if isinstance(x, (int, float))]
    b = [float(x) for x in b if isinstance(x, (int, float))]
    n, m = len(a), len(b)
    if n < RANK_MIN_DRAWS or m < RANK_MIN_DRAWS:
        return None
    observed = _u_statistic(a, b)
    pooled = a + b
    if math.comb(n + m, n) <= _EXACT_ORDERINGS:
        total = hits = 0
        for chosen in itertools.combinations(range(n + m), n):
            picked = set(chosen)
            u = _u_statistic([pooled[i] for i in chosen],
                             [pooled[i] for i in range(n + m) if i not in picked])
            total += 1
            hits += u >= observed - 1e-9
        return hits / total
    ranks = _ranks(pooled)
    ties: dict[float, int] = {}
    for x in pooled:
        ties[x] = ties.get(x, 0) + 1
    correction = sum(t ** 3 - t for t in ties.values()) / ((n + m) * (n + m - 1))
    sigma = math.sqrt(n * m / 12 * ((n + m + 1) - correction))
    if not sigma:
        return 1.0
    u = n * m - (sum(ranks[:n]) - n * (n + 1) / 2)  # pairs with a below b
    z = (u - n * m / 2 - 0.5) / sigma
    return 0.5 * math.erfc(z / math.sqrt(2))


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def better_by_rank(new: list[float], old: list[float], goal: str) -> float | None:
    """The rank test's chance that *new* beats *old* as noise would, for *goal*."""
    return rank_test(new, old) if goal != "max" else rank_test(
        [-x for x in new], [-x for x in old])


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


