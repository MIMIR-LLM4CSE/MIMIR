"""How a run scales with the cores it is given: its longest case timed at 1, 2, 4… threads.

Each count sets the threads of OpenMP and of the BLAS libraries (and leaves the rest of the
environment as it is), takes the median of three runs, and gives the speedup, the parallel
efficiency and the Karp–Flatt serial fraction. Amdahl's serial fraction is fitted to every
count, with the speedup it caps. A plateau has two usual causes: a serial part, or memory
bandwidth the cores share; the counters level tells them apart.
"""
from __future__ import annotations

import os
import statistics
import subprocess
import time
from typing import TextIO

from .target import Target

THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
               "BLIS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
_DRAWS = 3


def counts(cores: int) -> list[int]:
    """1, 2, 4… up to *cores*, *cores* itself included."""
    out, n = [], 1
    while n < cores:
        out.append(n)
        n *= 2
    return out + [cores]


def _cores() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def _time(argv: list[str], threads: int, cwd: str, log: TextIO, timeout: float | None) -> float | None:
    env = {**os.environ, **{v: str(threads) for v in THREAD_VARS}, "OMP_PROC_BIND": "close",
           "OMP_PLACES": "cores"}
    started = time.perf_counter()
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, stdout=log, stderr=log, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return time.perf_counter() - started if done.returncode == 0 else None


def amdahl_fraction(points: list[tuple[int, float]]) -> float | None:
    """Amdahl's serial fraction *s* fitted to ``(threads, speedup)``: 1/S = s + (1 - s)/p,
    least squares in *s*. None with fewer than two counts past one thread."""
    pts = [(p, s) for p, s in points if p > 1 and s > 0]
    if len(pts) < 2:
        return None
    # 1/S - 1/p = s (1 - 1/p): a line through the origin in x = 1 - 1/p.
    num = sum((1 / s - 1 / p) * (1 - 1 / p) for p, s in pts)
    den = sum((1 - 1 / p) ** 2 for p, _ in pts)
    return min(max(num / den, 0.0), 1.0) if den else None


def study(target: Target, out_dir: str, log: TextIO, timeout: float | None) -> dict:
    """The scaling of *target* over the cores this process may use, or why there is none."""
    cores = _cores()
    if cores < 2:
        return {"unavailable": "one core here: there is nothing to scale over"}
    if target.mpi:
        return {"unavailable": "an MPI run: its ranks are set by its launcher, not by threads"}
    rows: list[dict] = []
    base: float | None = None
    for p in counts(cores):
        draws = [t for t in (_time(target.argv, p, out_dir, log, timeout) for _ in range(_DRAWS))
                 if t is not None]
        if not draws:
            rows.append({"threads": p, "failed": True})
            continue
        t = statistics.median(draws)
        base = base if base is not None else (t if p == 1 else None)
        row = {"threads": p, "time_s": round(t, 4)}
        if base:
            speedup = base / t
            row.update(speedup=round(speedup, 3), efficiency=round(speedup / p, 3))
            if p > 1:
                row["karp_flatt"] = round((1 / speedup - 1 / p) / (1 - 1 / p), 4)
        rows.append(row)
    if base is None:
        return {"unavailable": "the single-thread run failed", "counts": rows}
    serial = amdahl_fraction([(r["threads"], r["speedup"]) for r in rows if "speedup" in r])
    out: dict = {"cores": cores, "counts": rows, "basis": "wall time of the whole command, "
                 "harness included; median of three"}
    if serial is not None:
        out["amdahl_serial_fraction"] = round(serial, 4)
        out["amdahl_speedup_cap"] = round(1 / serial, 2) if serial > 0 else None
        last = rows[-1]
        if last.get("efficiency", 1) < 0.5:
            out["diagnosis"] = (
                f"efficiency falls to {last['efficiency']:.0%} at {last['threads']} threads. "
                f"Amdahl's fit puts {serial:.0%} of the run in a serial part"
                + (": the threads have little left to share." if serial > 0.1 else
                   "; that is too little to explain the plateau, which is likely memory "
                   "bandwidth the cores share: level='counters' says how close to the peak it is."))
    return out
