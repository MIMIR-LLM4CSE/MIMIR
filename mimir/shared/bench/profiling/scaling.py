"""How a run scales with the cores it is given: timed at 1, 2, 4… threads up to the
physical cores, then on every hardware thread (``smt``), the median of three each, with
the speedup, efficiency, Karp–Flatt fraction and cores kept busy. ``best_count`` is the
fastest: past it the run is oversubscribed. Amdahl's serial fraction is fitted up to it on
cores of their own. A plateau is a serial part or shared memory bandwidth; the counters
level tells them apart.
"""
from __future__ import annotations

import os
import statistics
import subprocess
import time
from typing import TextIO

from ...cluster import cpu_facts
from .. import proc_run
from .target import Target

THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
               "BLIS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
_DRAWS = 3
# How much slower than the fastest count a larger one must be to say the time rises
# again, above the draws' own wobble.
RISES_BY = 0.05
# Cores kept busy, past the threads given, that say the run sets its threads itself.
_OWN_THREADS_SLACK = 0.5


def counts(cores: int, threads: int | None = None) -> list[int]:
    """1, 2, 4… up to *cores*, *cores* itself included, then *threads* (every hardware
    thread) when there are more of them than cores."""
    out, n = [], 1
    while n < cores:
        out.append(n)
        n *= 2
    return out + [cores] + ([threads] if threads and threads > cores else [])


def _cores() -> tuple[int, int]:
    """``(physical cores, hardware threads)`` this process may run on."""
    try:
        threads = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        threads = os.cpu_count() or 1
    return min(cpu_facts.physical_cores(), threads) or threads, threads


def given(target: Target, threads: int) -> list[str]:
    """*target*'s command with the thread counts its own prefix sets (``env
    OMP_NUM_THREADS=8 ./a.out``) given *threads*: the environment alone would lose to it."""
    prefix = len(target.argv) - len(target.command) if target.command else 0
    return [f"{w.split('=', 1)[0]}={threads}" if i < prefix and w.split("=", 1)[0] in THREAD_VARS else w
            for i, w in enumerate(target.argv)]


def _time(argv: list[str], threads: int, cwd: str, log: TextIO,
          timeout: float | None) -> tuple[float, float | None] | None:
    """``(wall seconds, cores kept busy)`` of one run at *threads*, or None when it failed."""
    env = {**os.environ, **{v: str(threads) for v in THREAD_VARS}, "OMP_PROC_BIND": "close",
           "OMP_PLACES": "cores"}
    started = time.monotonic()
    try:
        done = proc_run.run(argv, cwd=cwd, env=env, stdout=log, stderr=log, timeout=timeout, rusage=True)
    except (OSError, subprocess.SubprocessError):
        return None
    wall = getattr(done, "wall_s", None) or time.monotonic() - started
    if done.returncode != 0:
        return None
    cpu = getattr(done, "cpu_s", None)
    return wall, (cpu / wall if cpu is not None and wall > 0 else None)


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
    cores, threads = _cores()
    if threads < 2:
        return {"unavailable": "one core here: there is nothing to scale over"}
    if target.mpi:
        return {"unavailable": "an MPI run: its ranks are set by its launcher, not by threads"}
    rows: list[dict] = []
    base: float | None = None
    for p in counts(cores, threads):
        draws = [d for d in (_time(given(target, p), p, out_dir, log, timeout) for _ in range(_DRAWS)) if d]
        row: dict = {"threads": p, **({"smt": True} if p > cores else {})}
        if not draws:
            rows.append({**row, "failed": True})
            continue
        t = statistics.median(w for w, _ in draws)
        busy = [b for _, b in draws if b is not None]
        base = base if base is not None else (t if p == 1 else None)
        row["time_s"] = round(t, 4)
        if busy:
            row["cores_busy"] = round(statistics.median(busy), 2)
        if base:
            speedup = base / t
            row.update(speedup=round(speedup, 3), efficiency=round(speedup / p, 3))
            if p > 1:
                row["karp_flatt"] = round((1 / speedup - 1 / p) / (1 - 1 / p), 4)
        rows.append(row)
    if base is None:
        return {"unavailable": "the single-thread run failed", "counts": rows}
    timed = [r for r in rows if "speedup" in r]
    fastest = min(timed, key=lambda r: r["time_s"])
    out: dict = {"cores": cores, "hardware_threads": threads, "counts": rows, "best_count": fastest["threads"],
                 "basis": "wall time of the whole command, harness included; median of three"}
    # Amdahl describes a serial part among cores of their own: past the fastest count, or
    # on a core's second hardware thread, the time says contention instead.
    fitted = [(r["threads"], r["speedup"]) for r in timed if not r.get("smt") and r["threads"] <= fastest["threads"]]
    serial = amdahl_fraction(fitted)
    if serial is not None:
        out["amdahl_serial_fraction"] = round(serial, 4)
        if serial > 0:
            out["amdahl_speedup_cap"] = round(max(1 / serial, fastest["speedup"]), 2)
    out.update(_diagnosis(rows, timed, fastest, serial))
    return out


def _diagnosis(rows: list[dict], timed: list[dict], fastest: dict, serial: float | None) -> dict:
    """What the counts say, the likeliest first: a run that sets its threads itself, a time
    that rises again past the fastest count, or a plateau a serial part or the memory
    bandwidth explains."""
    one = next((r for r in rows if r["threads"] == 1), {})
    if one.get("cores_busy", 0) > 1 + _OWN_THREADS_SLACK:
        return {"diagnosis": f"at one thread the run kept {one['cores_busy']:.1f} cores busy: it sets its "
                             "threads itself (a pool, a runtime option), so these counts did not reach it"}
    slower = [r for r in timed if r["threads"] > fastest["threads"] and r["time_s"] > fastest["time_s"] * (1 + RISES_BY)]
    if slower:
        worst = max(slower, key=lambda r: r["time_s"])
        if all(r.get("smt") for r in slower):
            why = "a core's second hardware thread only competes for it"
        else:
            why = "more threads than the work or the memory bandwidth feeds contend for it"
        return {"oversubscribed": True,
                "diagnosis": f"oversubscribed: past {fastest['threads']} threads the time rises again "
                             f"({fastest['time_s']:.3g} s at {fastest['threads']}, {worst['time_s']:.3g} s at "
                             f"{worst['threads']}): {why}; run it at {fastest['threads']}"}
    last = timed[-1]
    if serial is None or last.get("efficiency", 1) >= 0.5:
        return {}
    return {"diagnosis": (
        f"efficiency falls to {last['efficiency']:.0%} at {last['threads']} threads. "
        f"Amdahl's fit puts {serial:.0%} of the run in a serial part"
        + (": the threads have little left to share." if serial > 0.1 else
           "; that is too little to explain the plateau, which is likely memory "
           "bandwidth the cores share: level='counters' says how close to the peak it is."))}
