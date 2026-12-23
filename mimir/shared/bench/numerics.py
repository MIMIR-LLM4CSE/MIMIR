"""The numerical invariants a bench treats as reserved metric names.

Values a run prints under them are discarded, so code cannot satisfy its own
acceptance constraints. The client does not read this module.
"""

from __future__ import annotations


# Invariants that express *correctness*: each is a comparison against something
# the code under test does not itself define. ``finite`` is the weakest (it only
# rules out NaN/Inf) and is deliberately included — it is still an assertion
# about the solution rather than about the process exiting.
# Only what the bench computes itself: a residual or an order the code prints is its own
# metric, kept as printed.
NUMERICAL_INVARIANT_METRICS = frozenset({
    "finite",
    "l2_abs", "l2_rel",
    "linf_abs", "linf_rel",
    # The same against a known answer ([check] references).
    "known_l2_abs", "known_l2_rel",
    "known_linf_abs", "known_linf_rel",
})

# ``wall_s`` is the server's own wall-clock measurement — the tamper-proof twin of the
# time a run reports — and ``peak_rss_mb`` / ``peak_rss_total_mb`` its memory
# high-water marks (the largest process's; every process's summed, as MPI counts ranks),
# with ``processes``, how many there were; ``region_*`` and ``regions`` the same taken
# over the harness's measured regions only (``region.py``). Reserved,
# but measurements rather than correctness invariants, hence absent from
# NUMERICAL_INVARIANT_METRICS: a run that reports only a cost has proved nothing about
# the answer.
REGION_METRICS = frozenset({"region_time_s", "regions", "region_peak_rss_mb", "region_peak_rss_total_mb",
                            "region_extra_mb", "region_peak_device_mb"})
RESERVED_METRICS = (NUMERICAL_INVARIANT_METRICS | REGION_METRICS
                    | {"wall_s", "peak_rss_mb", "peak_rss_total_mb", "processes"})
