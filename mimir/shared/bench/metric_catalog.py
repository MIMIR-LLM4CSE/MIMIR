"""The metrics a bench knows by name: what each measures (label, unit), its natural
direction, where its value comes from, and whether two runs of the same code give the same
value (``NOISY_METRICS``: measured several times, compared beyond a margin).
"""

from __future__ import annotations

from dataclasses import dataclass

from .numerics import NUMERICAL_INVARIANT_METRICS


@dataclass(frozen=True)
class Metric:
    name: str
    label: str
    unit: str
    goal: str            # "min" or "max"
    source: str          # "server", "numerics", "program"
    noisy: bool          # two runs of the same code differ: compared beyond a margin
    needs: str = ""      # what it takes to exist: "reference", fields to compare with the reference's;
                         # "known", [check] references


_SERVER = (
    # The run's time (run.time's regex, else the marked region, else the wall time) and its
    # wall time, each summed over the cases.
    Metric("time_s", "Time", "s", "min", "server", True),
    Metric("wall_s", "Wall time", "s", "min", "server", True),
    # A process's peak moves by a few hundred kilobytes between two runs of the same code.
    Metric("peak_rss_mb", "Peak memory (largest process)", "MB", "min", "server", True),
    Metric("peak_rss_total_mb", "Peak memory (all processes)", "MB", "min", "server", True),
)
_NUMERICS = (
    Metric("l2_rel", "Relative L2 error to the sealed reference", "", "min", "numerics", False, "reference"),
    Metric("linf_rel", "Relative max error to the sealed reference", "", "min", "numerics", False, "reference"),
    Metric("l2_abs", "L2 error to the sealed reference", "", "min", "numerics", False, "reference"),
    Metric("linf_abs", "Max error to the sealed reference", "", "min", "numerics", False, "reference"),
    Metric("known_l2_rel", "Relative L2 error to the known answer", "", "min", "numerics", False, "known"),
    Metric("known_linf_rel", "Relative max error to the known answer", "", "min", "numerics", False, "known"),
    Metric("known_l2_abs", "L2 error to the known answer", "", "min", "numerics", False, "known"),
    Metric("known_linf_abs", "Max error to the known answer", "", "min", "numerics", False, "known"),
    Metric("finite", "No NaN or Inf in the output", "", "max", "numerics", False, "reference"),
)
# Reported by the program under these usual names: timings and throughputs move between runs.
_PROGRAM = (
    Metric("elapsed_s", "Elapsed time (reported)", "s", "min", "program", True),
    Metric("runtime_s", "Runtime (reported)", "s", "min", "program", True),
    Metric("gflops_per_s", "Throughput", "GFLOP/s", "max", "program", True),
    Metric("bandwidth_gbytes_per_s", "Bandwidth", "GB/s", "max", "program", True),
)
CATALOG: dict[str, Metric] = {m.name: m for m in (*_SERVER, *_NUMERICS, *_PROGRAM)}
assert NUMERICAL_INVARIANT_METRICS <= set(CATALOG)

NOISY_METRICS = tuple(name for name, m in CATALOG.items() if m.noisy)
# The differences to a sealed reference: they hold the reference's machine as much as the
# run's, since another architecture, SIMD width or GPU rounds differently.
REFERENCE_ERRORS = ("l2_rel", "linf_rel", "l2_abs", "linf_abs")
assert all(CATALOG[name].needs == "reference" for name in REFERENCE_ERRORS)


