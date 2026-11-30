"""What the machine a run is timed on can do at most: its memory bandwidth and its
double-precision compute, measured once per machine and kept.

The registration may declare both (``peak_bandwidth_gbytes_per_s``, ``peak_gflops_per_s``);
what it leaves out is measured here. The bandwidth is a STREAM triad compiled with OpenMP on
every core, else a NumPy copy on one thread (a lower bound, and said so); the compute is a
DGEMM through NumPy's BLAS.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time

from .....shared.atomic import read_json, write_json
from .....shared.paths.state import state_dir

_TRIAD = r"""
#include <stdio.h>
#include <stdlib.h>
#include <omp.h>
int main(void) {
    const long n = 1L << 24;
    double *a = malloc(n * sizeof(double)), *b = malloc(n * sizeof(double)),
           *c = malloc(n * sizeof(double));
    if (!a || !b || !c) return 1;
    #pragma omp parallel for
    for (long i = 0; i < n; i++) { a[i] = 0.0; b[i] = 1.0; c[i] = 2.0; }
    double best = 1e30;
    for (int rep = 0; rep < 8; rep++) {
        double t = omp_get_wtime();
        #pragma omp parallel for
        for (long i = 0; i < n; i++) a[i] = b[i] + 3.0 * c[i];
        t = omp_get_wtime() - t;
        if (t < best) best = t;
    }
    printf("%f\n", 3.0 * 8.0 * (double)n / best / 1e9);
    return a[n / 2] == 7.0 ? 0 : 2;
}
"""


def _cache_path(signature: str) -> str:
    return os.path.join(state_dir(), "peaks", f"{signature or 'unknown'}.json")


def _stream_triad() -> float | None:
    """GB/s of a STREAM triad on every core, or None without a C compiler and OpenMP."""
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler:
        return None
    with tempfile.TemporaryDirectory(prefix="mimir-peaks-") as work:
        src, exe = os.path.join(work, "triad.c"), os.path.join(work, "triad")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(_TRIAD)
        try:
            built = subprocess.run([compiler, "-O3", "-fopenmp", src, "-o", exe],
                                   capture_output=True, text=True, timeout=60)
            if built.returncode != 0:
                return None
            ran = subprocess.run([exe], capture_output=True, text=True, timeout=120)
            return float(ran.stdout.strip()) if ran.returncode == 0 else None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None


def _numpy_copy() -> float | None:
    """GB/s of a NumPy copy on one thread: a lower bound of the machine's bandwidth."""
    try:
        import numpy as np
    except ImportError:
        return None
    src = np.ones(1 << 24)
    dst = np.empty_like(src)
    best = float("inf")
    for _ in range(5):
        t = time.perf_counter()
        np.copyto(dst, src)
        best = min(best, time.perf_counter() - t)
    return 2 * src.nbytes / best / 1e9


def _dgemm() -> float | None:
    """GFLOP/s of a double-precision matrix product through NumPy's BLAS."""
    try:
        import numpy as np
    except ImportError:
        return None
    n = 2048
    a, b = np.random.default_rng(0).random((n, n)), np.random.default_rng(1).random((n, n))
    best = float("inf")
    for _ in range(3):
        t = time.perf_counter()
        a @ b
        best = min(best, time.perf_counter() - t)
    return 2.0 * n ** 3 / best / 1e9


def measure() -> dict:
    """This machine's peaks, as measured now, with where each comes from."""
    out: dict = {}
    triad = _stream_triad()
    if triad:
        out.update(peak_bandwidth_gbytes_per_s=round(triad, 2),
                   bandwidth_basis="STREAM triad, OpenMP on every core")
    else:
        copy = _numpy_copy()
        if copy:
            out.update(peak_bandwidth_gbytes_per_s=round(copy, 2),
                       bandwidth_basis="NumPy copy on one thread (a lower bound)")
    flops = _dgemm()
    if flops:
        out.update(peak_gflops_per_s=round(flops, 2), compute_basis="DGEMM through NumPy's BLAS")
    return out


def measured(signature: str) -> dict:
    """This machine's peaks, measured once per *signature* and kept; {} when nothing ran."""
    path = _cache_path(signature)
    kept = read_json(path)
    if isinstance(kept, dict) and kept:
        return kept
    peaks = measure()
    if peaks:
        try:
            write_json(path, peaks)
        except OSError:
            pass
    return peaks


def ceiling(entry: dict, signature: str) -> tuple[float, float, str]:
    """``(gflops, gbytes_per_s, basis)``: the registration's peaks, and those it lacks
    measured on this machine."""
    gf = float(entry.get("peak_gflops_per_s", 0) or 0)
    bw = float(entry.get("peak_bandwidth_gbytes_per_s", 0) or 0)
    if gf > 0 and bw > 0:
        return gf, bw, "registered peaks"
    peaks = measured(signature)
    basis = []
    if gf <= 0 and peaks.get("peak_gflops_per_s"):
        gf = float(peaks["peak_gflops_per_s"])
        basis.append(f"compute measured: {peaks.get('compute_basis')}")
    if bw <= 0 and peaks.get("peak_bandwidth_gbytes_per_s"):
        bw = float(peaks["peak_bandwidth_gbytes_per_s"])
        basis.append(f"bandwidth measured: {peaks.get('bandwidth_basis')}")
    return gf, bw, "; ".join(basis) or "registered peaks"

