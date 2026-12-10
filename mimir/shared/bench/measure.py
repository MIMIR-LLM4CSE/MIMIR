"""What a run measured: its time read from its output when the bench says where (``run.time``),
else the region its harness marked, else its wall time; then a trial's draws reduced to one
value per metric, the median over draws of each draw's total over the cases."""

from __future__ import annotations

import re
import statistics

from .config import TIME_UNITS, TimeSource

# Metrics a trial adds over its cases (a time is the cases' sum); any other is their mean.
ADDITIVE = frozenset({"time_s", "wall_s"})


def time_of(text: str, source: TimeSource) -> float | None:
    """The last value *source*'s regex finds in *text*, in seconds; None when it finds none."""
    found = None
    for match in re.finditer(source.regex, text, re.MULTILINE):
        try:
            found = float(match.group(1))
        except (TypeError, ValueError, IndexError):
            continue
    return None if found is None else found * TIME_UNITS[source.unit]


def run_time(text: str, wall_s: float, region: dict | None, source: TimeSource | None) -> tuple[float | None, str]:
    """``(seconds, where it came from)``: the output's when *source* is set (None if the
    regex finds nothing), else the marked region's, else the wall time."""
    if source is not None:
        return time_of(text, source), "output"
    if region and isinstance(region.get("time_s"), (int, float)):
        return float(region["time_s"]), "region"
    return wall_s, "wall"


def reduce(cases: list[dict]) -> tuple[dict[str, float], dict[str, list[float]]]:
    """``(values, draws)``: each metric's median over the draws, and the draws themselves,
    a draw being one run of every case (``cases[i]["draws"][k]`` for draw k)."""
    count = min((len(c.get("draws") or []) for c in cases), default=0)
    draws: dict[str, list[float]] = {}
    for k in range(count):
        rows = [c["draws"][k] for c in cases]
        names = set.intersection(*(set(r) for r in rows)) if rows else set()
        for metric in sorted(names):
            vals = [r[metric] for r in rows if isinstance(r[metric], (int, float)) and not isinstance(r[metric], bool)]
            if len(vals) != len(rows):
                continue
            total = sum(vals) if metric in ADDITIVE else sum(vals) / len(vals)
            draws.setdefault(metric, []).append(total)
    return {m: statistics.median(v) for m, v in draws.items()}, draws


def spread(draws: list[float]) -> float:
    """How far a series of draws spreads, as a share of its median; 0 for fewer than two."""
    if len(draws) < 2:
        return 0.0
    mid = statistics.median(draws)
    return (max(draws) - min(draws)) / abs(mid) if mid else 0.0
