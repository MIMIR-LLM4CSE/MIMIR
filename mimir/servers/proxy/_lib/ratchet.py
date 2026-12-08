"""The optimization ratchet's decisions and their persistence: verdicts, best-so-far,
ledger, and the measurement policy (replicates, margin). The session-level settle is in
``_ops/_eval_ratchet.py``.
"""

from __future__ import annotations

import itertools
import json
import math
import os
from collections.abc import Sequence
from datetime import datetime, timezone

from ....shared.atomic import read_json, write_json
from . import metric_catalog
from .spec import absolute
from .store import Store


# ── case selection ────────────────────────────────────────────────────────────

def select_best_case(
    results: Sequence[tuple[str, bool, float | None]],
) -> tuple[str | None, float | None]:
    """The fastest passing case of ``(case_id, passed, time_s)``, or ``(None, None)``.

    Across configurations, not replicates (those are reduced by median before).
    """
    best_case: str | None = None
    best_key: float | None = None
    best_time: float | None = None
    for case_id, passed, time_s in results:
        if not passed:
            continue
        key = time_s if time_s is not None else float("inf")
        if best_key is None or key < best_key:
            best_case, best_key, best_time = case_id, key, time_s
    return best_case, best_time


def case_times(results: Sequence[tuple[str, bool, float | None]]) -> dict[str, float | None]:
    """Each case at its fastest passing configuration; None for a case that has none."""
    best: dict[str, float | None] = {}
    for case_id, passed, time_s in results:
        held = best.setdefault(case_id, None)
        if passed and time_s is not None and (held is None or time_s < held):
            best[case_id] = time_s
    return best


def total_time(results: Sequence[tuple[str, bool, float | None]]) -> float | None:
    """The suite's cases end to end: each case at its fastest passing configuration,
    summed; None when a case has none. What a merge of several kernels is judged on,
    where the fastest case alone would speak for one of them."""
    best = case_times(results)
    times = [t for t in best.values() if t is not None]
    return sum(times) if best and len(times) == len(best) else None


def run_case_times(run_dir: str) -> dict[str, float | None]:
    """``case_times`` of a settled run, read off its ``metrics.json``; {} without one."""
    met = read_json(os.path.join(run_dir, "metrics.json")) or {}
    return case_times([(r.get("case_id", ""), bool(r.get("passed")), (r.get("metrics") or {}).get("time_s"))
                       for r in met.get("results", [])])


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


def run_series(run_metrics: dict, primary_metric: str) -> list[float]:
    """A run's draws of *primary_metric*, combined across its cases as its value is.

    A run-level total sums the cases draw by draw, a best case gives its own, a metric
    averaged over cases averages them draw by draw. [] when the cases did not keep the
    same number of draws.
    """
    results = [r for r in run_metrics.get("results", []) if r.get("passed")]
    replicates = [(r.get("metrics") or {}).get("primary_replicates") for r in results]
    series = [s for s in replicates if isinstance(s, list) and s]
    if not series or len(series) != len(replicates):
        return []
    if len({len(s) for s in series}) != 1:
        return []
    if primary_metric == "best_time_s":
        best, _time = select_best_case([(r.get("case_id", ""), True,
                                          (r.get("metrics") or {}).get("time_s"))
                                         for r in results])
        chosen = next((s for r, s in zip(results, series) if r.get("case_id") == best), None)
        return [float(x) for x in chosen] if chosen else []
    columns = list(zip(*series))
    if primary_metric == "total_time_s":
        return [float(sum(c)) for c in columns]
    return [float(sum(c) / len(c)) for c in columns]


# A loss this much worse than the best, or twice the margin if larger, is a regression:
# a change that should have helped and did the opposite has a cause worth finding.
REGRESSION = 0.05


def regression(new, best, goal: str, margin: float) -> float | None:
    """How much worse *new* is than *best* (0.37 for 37 %) when it is a regression; else None."""
    rel = relative(new, best, goal)
    return round(rel - 1, 4) if rel is not None and rel - 1 > max(2 * float(margin), REGRESSION) else None


def near_miss(new, best, goal: str, margin: float) -> float | None:
    """The gain of a run better than *best* but within the margin (-0.028 for 2.8 %); else None.

    Kept aside rather than lost: small gains on independent axes add up when combined.
    """
    rel = relative(new, best, goal)
    return round(rel - 1, 4) if rel is not None and rel < 1 and not is_improvement(new, best, goal, margin) else None


# ── hardware bound ────────────────────────────────────────────────────────────

# A best within this factor of the bound is near it: a stall there is a convergence.
NEAR_BOUND = 1.5

_TIME_METRICS = ("time_s", "best_time_s", "total_time_s", "wall_time_s")


def roofline_floor(run_metrics: dict, primary_metric: str, peaks: tuple[float, float]) -> float | None:
    """The fastest *primary_metric* the hardware allows for the cases of *run_metrics*.

    Per case, ``max(flops / peak_gflops, bytes_moved / peak_bandwidth)`` from what the
    code reports and the proxy's registered *peaks* ``(gflops, gbytes_per_s)``,
    aggregated as the metric is. None without both peaks, or when a case lacks a count.
    """
    gf, bw = peaks
    if primary_metric not in _TIME_METRICS or not (gf > 0 and bw > 0):
        return None
    floors: list[tuple[str, bool, float]] = []
    for r in run_metrics.get("results") or []:
        m = r.get("metrics") or {}
        flops, moved = m.get("flops"), m.get("bytes_moved")
        if not (isinstance(flops, (int, float)) and isinstance(moved, (int, float))):
            return None
        floors.append((r.get("case_id", ""), bool(r.get("passed")),
                       max(flops / (gf * 1e9), moved / (bw * 1e9))))
    if not floors:
        return None
    if primary_metric == "best_time_s":
        return select_best_case(floors)[1]
    if primary_metric == "total_time_s":
        return total_time(floors)
    return sum(f for _, _, f in floors) / len(floors)


def bound_of(cfg: dict, best_metrics: dict, peaks: tuple[float, float],
             peaks_basis: str = "registered peaks") -> tuple[float | None, str]:
    """``(bound, basis)``: the declared bound, else the roofline floor, else ``(None, "")``."""
    declared = cfg.get("bound")
    if isinstance(declared, (int, float)) and declared > 0:
        return float(declared), str(cfg.get("bound_basis") or "declared")
    floor = roofline_floor(best_metrics, cfg.get("primary_metric", "time_s"), peaks)
    if floor:
        return floor, f"roofline: flops and bytes_moved against the {peaks_basis}"
    return None, ""


def bound_ratio(best_value, bound, goal: str) -> float | None:
    """How far the best is from the bound: 1.0 at it, 5.7 for a time 5.7 times the floor."""
    if not isinstance(best_value, (int, float)) or not isinstance(bound, (int, float)) or not best_value or not bound:
        return None
    return round(best_value / bound if goal != "max" else bound / best_value, 3)


def run_primary_value(run_metrics: dict, primary_metric: str):
    """Scalar objective of a completed run for the given *primary_metric*.

    Prefers a run-level metric of that name (e.g. ``best_time_s``,
    ``convergence_order``); otherwise averages the per-case value across the run's
    cases.  Returns ``None`` when the metric appears nowhere.
    """
    top = run_metrics.get(primary_metric)
    if isinstance(top, (int, float)):
        return float(top)
    vals = []
    for r in run_metrics.get("results", []):
        v = (r.get("metrics") or {}).get(primary_metric)
        if isinstance(v, (int, float)):
            vals.append(float(v))
    return sum(vals) / len(vals) if vals else None


# ── best-so-far persistence + ledger ──────────────────────────────────────────

def load_best(st: Store, proxy_name: str) -> dict | None:
    """Return the best-so-far record, or ``None`` if none has been recorded yet."""
    return read_json(st.opt_best_file(proxy_name))


def save_best(st: Store, proxy_name: str, run_id: str, primary_value: float | None,
               tree_snapshot_id: str, wall_value: float | None = None,
               memory: dict | None = None, measured: float | None = None,
               values: dict | None = None, replicates: list[float] | None = None) -> str | None:
    """Record *run_id* as best, pointing at the tree snapshot taken at its launch.

    One snapshot for the whole set, so a restore is a measured combination. *measured* is
    the run's own value when *primary_value*, the value to beat, is another run's; *values*
    are each objective's values to beat.
    """
    snapped = tree_snapshot_id or None
    record = {
        "run_id":        run_id,
        "primary_value": primary_value,
        "wall_value":    wall_value,
        **({"measured_value": measured} if measured is not None else {}),
        **(memory or {}),
        **({"values": values} if values else {}),
        # The draws the value to beat was measured with: the next run is ranked against them.
        **({"replicates": list(replicates)} if replicates else {}),
        "tree_snapshot": snapped,
        "updated_at":    datetime.now(timezone.utc).isoformat(),
    }
    try:
        write_json(st.opt_best_file(proxy_name), record, indent=2)
    except OSError:
        pass
    return snapped


def append_ledger(st: Store, proxy_name: str, entry: dict) -> None:
    """Append one JSON entry as a line to the session ledger (best-effort)."""
    path = st.opt_ledger_file(proxy_name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def rewrite_ledger(st: Store, proxy_name: str, rows: list[dict]) -> None:
    """Write the whole ledger again: a judgement changes a row already settled."""
    path = st.opt_ledger_file(proxy_name)
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(row) + "\n" for row in rows)
    os.replace(temp, path)


def read_ledger(st: Store, proxy_name: str) -> list[dict]:
    """Every settled run of *proxy_name*, oldest first.

    One JSON object per line, appended as runs settle. A line that does not parse is
    dropped rather than failing the read: the file is written by another process and
    its last line can be half there. An entry may carry no axis.
    """
    rows = []
    try:
        with open(st.opt_ledger_file(proxy_name), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows


def incumbent_of(rows: list[dict], row: dict) -> str | None:
    """The run *row*'s run was judged against; None for the first, judged against nothing.

    A row says it (``incumbent_run_id``); an older one only the best after it settled,
    which for an accepted run is itself, so the row before it says it then.
    """
    if "incumbent_run_id" in row:
        return row.get("incumbent_run_id")
    incumbent = row.get("best_run_id")
    if incumbent == row.get("run_id"):
        at = next((i for i, r in enumerate(rows) if r.get("run_id") == row.get("run_id")), 0)
        incumbent = next((r.get("best_run_id") for r in reversed(rows[:at])
                          if r.get("best_run_id")), None)
    return incumbent


def incumbent_tree(cfg: dict, rows: list[dict], row: dict) -> str:
    """The tree *row*'s run was measured against: its incumbent's launch tree, else the
    baseline's. "" when it is not on record."""
    by_id = {r.get("run_id"): r for r in rows}
    incumbent = incumbent_of(rows, row)
    if incumbent:
        return (by_id.get(incumbent) or {}).get("launch_tree") or ""
    return cfg.get("baseline_id", "")


def baseline_value(cfg: dict, rows: list[dict]):
    """The session's baseline metric, read off its ledger *rows*; None until it is measured."""
    run_id = cfg.get("baseline_run_id")
    return next((r.get("primary_value") for r in rows if run_id and r.get("run_id") == run_id), None)


# ── measurement policy ────────────────────────────────────────────────────────

# Metrics whose value moves between two runs of identical code: the catalogue says which.
NOISY_METRICS = metric_catalog.NOISY_METRICS

# Run-level metrics summed up from the cases' ``time_s``: a replicate of a case holds that.
_FROM_CASE_TIMES = ("best_time_s", "total_time_s")

# Replicates per case when the primary metric is a noisy one and the caller expressed no
# preference. Three is the smallest number with a middle — enough for a median to mean
# something, cheap enough to be the default.
_AUTO_REPEAT = 3


def replicate_metric(primary_metric: str) -> str:
    """The metric a case's replicates hold for *primary_metric*, which their spread is read on."""
    return "time_s" if primary_metric in _FROM_CASE_TIMES else primary_metric


def effective_repeat(cfg: dict) -> int:
    """How many times to measure each case: what was asked, else what the metric needs."""
    asked = int(cfg.get("repeat", 0) or 0)
    if asked > 0:
        return asked
    return _AUTO_REPEAT if cfg.get("primary_metric", "time_s") in NOISY_METRICS else 1


# A baseline whose draws spread past this share of their median is no reference: a quiet
# laptop spreads a one-second run by 10 to 20 %.
NOISE_CEILING = 0.5


def noise_limit(cfg: dict) -> float:
    """The widest spread a baseline may have: ``NOISE_CEILING``, or a margin set wider."""
    return max(NOISE_CEILING, float(cfg.get("min_improvement", 0.0) or 0.0))


def effective_min_improvement(cfg: dict) -> tuple[float, str]:
    """``(margin, source)``: the configured margin, or the baseline's measured spread if larger."""
    configured = float(cfg.get("min_improvement", 0.0) or 0.0)
    floor = cfg.get("noise_floor")
    if not isinstance(floor, (int, float)) or floor <= configured:
        return configured, "configured"
    return float(floor), "measured noise floor"


def bounded_references(st: Store, cfg: dict) -> list[dict]:
    """The session's references an absolute threshold bounds an error to, with the metrics
    bounded and the machine that sealed each. A bound of_baseline is read against the
    baseline's own error, measured where the session runs, so it is not listed; nor is a
    reference sealed before machines were recorded: nothing says where it came from."""
    out, seen = [], set()
    session = cfg.get("requirements") or []
    for case in (st.load_suite(cfg.get("benchmark_name", "")) or {}).get("cases") or []:
        reference = case.get("reference_name") or ""
        bounded = [r["metric"] for r in absolute(case.get("requirements") or session)
                   if r.get("metric") in metric_catalog.REFERENCE_ERRORS]
        sealed = ((st.load_ref_config(reference) or {}).get("machine") or {}) if reference else {}
        if bounded and sealed.get("machine_signature") and reference not in seen:
            seen.add(reference)
            out.append({"reference": reference, "metrics": bounded, "sealed_on": sealed})
    return out


def reference_elsewhere(st: Store, cfg: dict, machine: dict,
                        bounded: list[dict] | None = None) -> dict | None:
    """The first of *bounded* (``bounded_references``) sealed on another machine than
    *machine*, with where the run is; else None. An error to it holds both machines: a
    login node and a GPU node differ in their last bits whatever the edit. A run that
    recorded no machine is not held back."""
    ran = machine.get("machine_signature") or ""
    if not ran:
        return None
    for found in bounded_references(st, cfg) if bounded is None else bounded:
        if found["sealed_on"]["machine_signature"] != ran:
            return {**found, "run_on": machine}
    return None
