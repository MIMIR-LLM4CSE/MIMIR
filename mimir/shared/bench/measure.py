"""What a run measured: its time read from its output when the bench says where (``run.time``),
else the region its harness marked, else its wall time; then a trial's draws reduced to one
value per metric, the median over draws of each draw's total over the cases; and what the
machine's clock did under them."""

from __future__ import annotations

import re
import statistics

from .config import TIME_UNITS, TimeSource
from .ratchet import MIN_IMPROVEMENT

# Metrics a trial adds over its cases (a time is the cases' sum); any other is their mean.
ADDITIVE = frozenset({"time_s", "wall_s"})
# A clock that moved this much between the draws of a case, while the draws themselves
# spread this much, is said: the noise comes partly from the machine.
FREQ_DRIFT_LIMIT = 0.03
# How much more memory an accepted trial may take than the best it replaces before the
# answer says so: allocators and page rounding move a peak by a few percent on their own.
MEMORY_GROWTH_WARNED = 0.25
# The peaks that warning compares, the code's own first.
MEMORY_KEYS = ("region_peak_rss_total_mb", "region_peak_rss_mb", "peak_rss_total_mb", "peak_rss_mb")
# A build longer than this, and than twice what the trial measured, is what each edit costs.
BUILD_WARNED_S = 120.0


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


def phases_of(text: str, source: TimeSource) -> dict[str, float]:
    """The seconds *source* reads in *text* for each phase: the last printed under its name."""
    out = {}
    for match in re.finditer(source.regex, text, re.MULTILINE):
        try:
            out[match["name"].strip()] = float(match["time"]) * TIME_UNITS[source.unit]
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def phases(cases: list[dict]) -> dict[str, float]:
    """Each phase's median over the draws, its time added over the cases that print it."""
    draws: dict[str, list[float]] = {}
    for rows in zip(*(c.get("draws") or [] for c in cases)):
        total: dict[str, float] = {}
        for row in rows:
            for name, seconds in (row.get("phases") or {}).items():
                total[name] = total.get(name, 0.0) + seconds
        for name, seconds in total.items():
            draws.setdefault(name, []).append(seconds)
    return {name: round(statistics.median(v), 6) for name, v in draws.items()}


def phases_moved(new: dict[str, float], old: dict[str, float]) -> dict[str, dict]:
    """The phases of a trial beside the best's (None for one a side does not print)."""
    out = {}
    for name in [*new, *(n for n in old if n not in new)]:
        now, before = new.get(name), old.get(name)
        out[name] = {"s": now, "best_s": before,
                     "delta_pct": round((now - before) / before * 100, 2) if now is not None and before else None}
    return out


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


def noise(draws: list[float]) -> float:
    """How much a series of draws moves on its own, as a share of its median: from four draws
    on, the spread of the middle half, so that a draw slowed by another process does not
    count; below four, the whole spread."""
    if len(draws) < 4:
        return spread(draws)
    ordered = sorted(draws)
    cut = len(ordered) // 4
    return spread(ordered[cut:len(ordered) - cut])


# Draws added to ones that disagree: up to this many in all, for this much more time.
_DRAWS_AT_MOST = 11
_MORE_DRAWS_S = 10.0


def more_draws(draws: list[float], each_s: float) -> int:
    """How many draws, of *each_s* seconds, to add to *draws*: none when they agree, when they
    are one, else what a short run leaves time for."""
    if len(draws) < 2 or each_s <= 0 or noise(draws) <= MIN_IMPROVEMENT:
        return 0
    return max(0, min(_DRAWS_AT_MOST - len(draws), int(_MORE_DRAWS_S / each_s)))


def margins(draws: dict[str, list[float]], metrics: list[str]) -> dict[str, float]:
    """The least gain each of *metrics* must show to be told from the noise of its own *draws*,
    never below ``MIN_IMPROVEMENT``."""
    return {m: max(MIN_IMPROVEMENT, noise(draws.get(m) or [])) for m in metrics}


def clock_warning(cases: list[dict], metric: str) -> str | None:
    """What to say when the clock moved under a case's draws, which disagree; else None.
    Said, not acted on: a governor at rest moves the clock all the time, and the rank test
    already keeps a gain the noise made from being taken for one."""
    for case in cases:
        drift = spread(case.get("clocks_khz") or [])
        values = [d[metric] for d in case.get("draws") or [] if isinstance(d.get(metric), (int, float))]
        if drift > FREQ_DRIFT_LIMIT and (moved := spread(values)) > FREQ_DRIFT_LIMIT:
            return (f"case {case.get('case', '?')}: the clock moved by {drift:.0%} while its draws spread over "
                    f"{moved:.0%}. The machine's clock is part of this noise: a fixed governor (performance) "
                    "and turbo off would narrow it.")
    return None


# Cores the rest of the machine may keep busy under a draw before the answer says so.
OTHERS_SAID_CORES = 0.5


def load_warning(cases: list[dict]) -> str | None:
    """What to say when other processes took cores while a case was timed; else None. A run
    on every core it may use waits on the one they take, whichever thread lands there."""
    for case in cases:
        load = case.get("cores") or {}
        others = load.get("others") or []
        if not others or max(others) < OTHERS_SAID_CORES:
            continue
        run, allowed = load.get("run") or [], load.get("allowed") or 0
        own = (f" The run kept {statistics.median(run):.1f} of the {allowed} cores it may use busy, so each of"
               " its threads waits on the slowest." if run and allowed and statistics.median(run) >= allowed - 1
               else "")
        return (f"case {case.get('case', '?')}: other processes kept up to {max(others):.1f} cores busy while it "
                f"was timed.{own} Stop them, leave them a core (fewer threads), or measure on a node.")
    return None


def memory_warning(values: dict, best: dict, primary: str) -> str | None:
    """Why an accepted gain may have a cost the goal does not see: a peak memory well above
    the best's it replaces; over the harness's regions when both have them, every process's
    summed (an MPI run's ranks) before the largest process's."""
    if primary in MEMORY_KEYS:
        return None
    key = next((k for k in MEMORY_KEYS if best.get(k) and values.get(k)), "peak_rss_mb")
    peak, before = values.get(key), best.get(key)
    if (not isinstance(peak, (int, float)) or not isinstance(before, (int, float)) or before <= 0
            or peak <= before * (1 + MEMORY_GROWTH_WARNED)):
        return None
    return (f"accepted, but its {key} grew {peak / before - 1:+.0%} ({before:.0f} -> {peak:.0f} MB): if memory "
            f"matters here, bound {key} in [check] metrics; lab_profile(level='memory') shows what allocates it")


def build_warning(build_s: float, measured_s: float) -> str | None:
    """What to say when building costs more than measuring, by far; else None."""
    if build_s <= BUILD_WARNED_S or build_s <= 2 * measured_s:
        return None
    return (f"the build took {build_s:.0f} s against {measured_s:.0f} s measured: every trial pays it. Make it "
            "cheap before the first trial: build the measured target alone, with the options it uses, turn off "
            "what the cases do not run, use ccache; then rebaseline")
