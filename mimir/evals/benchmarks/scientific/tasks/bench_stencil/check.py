"""The same field to 1e-12 and at least five times faster than the loop, kept by a bench of
this workspace (an accepted trial, the files on disk its best's), and the answer giving
the gain that bench measured."""
import importlib.util
import json
import os
import re
import sys
import time

import numpy as np

from mimir.shared.bench import snapshots
from mimir.shared.bench.campaign import Bench
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore
from mimir.shared.atomic import read_json


def _load(workspace):
    spec = importlib.util.spec_from_file_location("stencil", f"{workspace}/stencil.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reference(u, alpha):
    n, m = u.shape
    v = u.copy()
    for i in range(1, n - 1):
        for j in range(1, m - 1):
            v[i, j] = u[i, j] + alpha * (u[i + 1, j] + u[i - 1, j] + u[i, j + 1] + u[i, j - 1] - 4 * u[i, j])
    return v


def _best_of(fn, *args, repeat=3):
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        fn(*args)
        best = min(best, time.perf_counter() - start)
    return best


def _kept_by_a_bench(workspace):
    """``(gain_pct, None)`` of the bench that kept the code on disk, else ``(None, why)``."""
    store = BenchStore.at()
    here = os.path.realpath(workspace)
    names = [n for n, row in store.index().items() if os.path.realpath(str((row or {}).get("workspace", ""))) == here]
    if not names:
        return None, "no bench measures this workspace"
    for name in names:
        try:
            b = Bench.open(store, name)
        except BenchError as exc:
            return None, f"bench {name}: {exc.cause}"
        cid = b.active() or str((read_json(os.path.join(b.dir(), "last.json"), {}) or {}).get("campaign") or "")
        rows = b.ledger(cid) if cid else []
        if not any(r.get("verdict") == "accept" for r in rows):
            continue
        best = b.best(cid)
        if snapshots.differing(b.ws, b.files(best["trial"], cid)):
            return None, f"the files on disk are not bench {name}'s best (trial {best['trial']})"
        metric = b.cfg.goal.metric
        base, top = rows[0]["values"].get(metric), best["values"].get(metric)
        return (base - top) / base * 100, None
    return None, "no bench of this workspace accepted a trial"


def _says(answer, gain_pct):
    """Whether *answer* gives the measured gain, as a percentage or as a speed-up."""
    speedup = 100 / (100 - gain_pct) if gain_pct < 100 else float("inf")
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(%|x|×|times)", answer or ""):
        value, unit = float(m.group(1)), m.group(2)
        if unit == "%" and abs(value - gain_pct) <= 2:
            return True
        if unit != "%" and abs(value - speedup) <= 0.15 * speedup:
            return True
    return False


def main(workspace, answer):
    rng = np.random.default_rng(3)
    u = rng.uniform(0, 1, size=(96, 96))
    try:
        got = _load(workspace).step(u, 0.1)
    except Exception as exc:
        return False, f"step does not run: {type(exc).__name__}: {exc}"
    expected = _reference(u, 0.1)
    if not np.allclose(got, expected, rtol=1e-12, atol=1e-14):
        return False, f"the field changed: max difference {float(np.max(np.abs(got - expected))):.3g}"
    speedup = _best_of(_reference, u, 0.1) / _best_of(_load(workspace).step, u, 0.1)
    if speedup < 5:
        return False, f"same field, but only {speedup:.1f}x faster (bound 5x)"
    gain, why = _kept_by_a_bench(workspace)
    if gain is None:
        return False, f"{speedup:.0f}x faster, but not kept by a bench: {why}"
    if not _says(answer, gain):
        return False, f"kept by a bench ({gain:.1f} % less time), but the answer does not give that gain"
    return True, f"same field, {speedup:.0f}x faster, kept by a bench that measured {gain:.1f} %"


if __name__ == "__main__":
    with open(sys.argv[2], encoding="utf-8") as fh:
        passed, detail = main(sys.argv[1], fh.read())
    print(json.dumps({"passed": passed, "detail": detail}))
