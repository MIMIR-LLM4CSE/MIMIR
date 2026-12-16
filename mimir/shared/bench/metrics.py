"""Turning solver output into trusted numbers: the metrics block parser, the reserved
invariants, the ``time_s`` guard, field I/O and error norms, the requirements engine.
"""

from __future__ import annotations

import os
import re

from .numerics import RESERVED_METRICS

# ── metrics-block parsing ─────────────────────────────────────────────────────

# The markers a program prints around its metrics (the name predates the bench).
_METRICS_BEGIN = "PROXY_METRICS_BEGIN"
_METRICS_END   = "PROXY_METRICS_END"
# Words only: 0 and 1 are values in a numerics tool, never booleans.
_TRUE_VALS     = {"true", "yes"}
_FALSE_VALS    = {"false", "no"}


def coerce(value: str) -> bool | int | float | str:
    """Read one metric value: a number where it can be, a word-boolean, else the text.

    Numbers are tried FIRST so nothing numeric can be captured as a flag.
    """
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    lv = value.lower()
    if lv in _TRUE_VALS:
        return True
    if lv in _FALSE_VALS:
        return False
    return value


def parse_metrics_block(stdout: str) -> dict:
    """Extract key=value pairs from the PROXY_METRICS_BEGIN…END block.

    Falls back to a single-token scan when no block markers are present.
    """
    metrics: dict = {}
    in_block = False
    block_found = False

    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped == _METRICS_BEGIN:
            in_block = True
            block_found = True
            continue
        if stripped == _METRICS_END:
            in_block = False
            continue
        if in_block:
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)", stripped)
            if m:
                metrics[m.group(1)] = coerce(m.group(2).strip())

    if not block_found:
        # Fallback: scan only the last 20 lines with a strict single-token RHS pattern.
        # This further reduces false positives from verbose logs or compiler output.
        for line in stdout.splitlines()[-20:]:
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(\S+)$", line.strip())
            if m:
                metrics[m.group(1)] = coerce(m.group(2))

    return metrics


# ── reserved server-side invariants ───────────────────────────────────────────

def strip_reserved_metrics(metrics: dict) -> list[str]:
    """Drop reserved keys the program tried to print; return what was dropped."""
    forged = sorted(RESERVED_METRICS.intersection(metrics))
    for key in forged:
        metrics.pop(key, None)
    return forged


# ── field I/O ─────────────────────────────────────────────────────────────────

# Elements a norm reads at a time: a field of several GB is read through a map, a block at
# a time, never whole in memory.
_BLOCK = 1 << 22


def load_field(path: str, raw: str = ""):
    """The field *path* holds: a ``.npy`` mapped, not read; a raw binary file of element type
    *raw* mapped flat; a ``.npz``'s first array (a zip cannot be mapped). None when it cannot
    be read."""
    if not os.path.isfile(path):
        return None
    try:
        import numpy as np
        if raw:
            return np.memmap(path, dtype=np.dtype(raw), mode="r") if os.path.getsize(path) else np.zeros(0, raw)
        if path.endswith(".npy"):
            return np.load(path, mmap_mode="r", allow_pickle=False)
        with np.load(path, allow_pickle=False) as data:
            keys = list(data.keys())
            return data[keys[0]] if keys else None
    except Exception:
        return None


def field_dtypes(path: str, raw: str = "") -> list:
    """The element types of the arrays *path* holds, read off the headers alone (a raw file's
    is *raw*); [] when they cannot be read."""
    try:
        import zipfile

        import numpy as np
        if raw:
            return [np.dtype(raw)]
        if path.endswith(".npy"):
            with open(path, "rb") as fh:
                return [_header_dtype(np, fh)]
        with zipfile.ZipFile(path) as archive:
            out = []
            for member in archive.namelist():
                if member.endswith(".npy"):
                    with archive.open(member) as fh:
                        out.append(_header_dtype(np, fh))
            return out
    except Exception:
        return []


def _header_dtype(np, fh):
    version = np.lib.format.read_magic(fh)
    read = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
    return np.dtype(read(fh)[2])


def _blocks(*arrays):
    """The flattened *arrays* side by side, a block at a time, cut to the shortest."""
    n = min(a.size for a in arrays)
    flat = [a.reshape(-1) for a in arrays]
    for start in range(0, n, _BLOCK):
        yield [f[start:min(start + _BLOCK, n)] for f in flat]


def field_norms(a, b) -> dict:
    try:
        import numpy as np
    except ImportError:
        return {"error": "numpy not available"}
    result: dict = {
        "shape_a": list(a.shape) if hasattr(a, "shape") else None,
        "shape_b": list(b.shape) if hasattr(b, "shape") else None,
    }
    if a.shape != b.shape:
        result["shape_error"] = (
            f"Shape mismatch: a={a.shape}, b={b.shape}. "
            "Norms computed on flattened arrays (min size)."
        )
    sq_diff = sq_a = sq_b = 0.0
    linf_abs = 0.0
    for x, y in _blocks(a, b):
        x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
        diff = np.abs(x - y)
        sq_diff += float(np.dot(diff, diff))
        sq_a, sq_b = sq_a + float(np.dot(x, x)), sq_b + float(np.dot(y, y))
        if diff.size:
            linf_abs = max(linf_abs, float(diff.max()))
    l2_abs, norm_a, norm_b = sq_diff ** 0.5, sq_a ** 0.5, sq_b ** 0.5
    result["l2_abs"]    = l2_abs
    result["l2_rel"]    = l2_abs / norm_a if norm_a > 0 else None
    result["linf_abs"]  = linf_abs
    result["linf_rel"]  = linf_abs / max(norm_a, norm_b) if max(norm_a, norm_b) > 0 else None
    return result


# ── numerical invariants ──────────────────────────────────────────────────────

def finite_check(field) -> bool:
    """True iff *field* contains no NaN/Inf (an empty/None field is not finite)."""
    try:
        import numpy as np
    except ImportError:
        return False
    if field is None:
        return False
    arr = np.asarray(field)
    if arr.size == 0:
        return False
    return all(bool(np.all(np.isfinite(block))) for (block,) in _blocks(arr))


# ── requirements engine ───────────────────────────────────────────────────────

VALID_OPT_OPERATORS = {"lt", "gt", "lte", "gte", "eq"}


def evaluate_requirements(metrics: dict, requirements: list[dict]) -> dict:
    """``{"passed", "results": [{"metric", "operator", "threshold", "actual", "met"}]}``, one
    result per requirement, in order, keeping what else the requirement says of itself.

    Operators: lt, gt, lte, gte, eq.
    """
    results = []
    all_met = True
    for req in requirements:
        metric    = req.get("metric", "")
        operator  = req.get("operator", "")
        threshold = req.get("threshold")

        actual_raw = metrics.get(metric)
        if actual_raw is None or threshold is None or operator not in VALID_OPT_OPERATORS:
            results.append({
                **req,
                "metric":    metric,
                "operator":  operator,
                "threshold": threshold,
                "actual":    actual_raw,
                "met":       False,
                "note":      (
                    (
                        "metric not found: the bench computes it itself (the field "
                        "norms and finite, from .npy/.npz outputs against the "
                        "reference's), and ignores a value the program prints for it"
                        if metric in RESERVED_METRICS else
                        "metric not found in results"
                    ) if actual_raw is None else
                    "invalid operator" if operator not in VALID_OPT_OPERATORS else
                    "missing threshold"
                ),
            })
            all_met = False
            continue

        try:
            actual = float(actual_raw)
            thr    = float(threshold)
        except (TypeError, ValueError):
            results.append({
                **req, "metric": metric, "operator": operator,
                "threshold": threshold, "actual": actual_raw,
                "met": False, "note": "non-numeric value",
            })
            all_met = False
            continue

        met = (
            actual <  thr if operator == "lt"  else
            actual >  thr if operator == "gt"  else
            actual <= thr if operator == "lte" else
            actual >= thr if operator == "gte" else
            actual == thr
        )
        results.append({
            **req, "metric": metric, "operator": operator,
            "threshold": thr, "actual": actual, "met": met,
        })
        if not met:
            all_met = False

    return {"passed": all_met, "results": results}
