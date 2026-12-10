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

def _load_field_npz(path: str):
    try:
        import numpy as np
        data = np.load(path)
        keys = list(data.keys())
        return data[keys[0]] if keys else None
    except Exception:
        return None


def _load_field_raw(path: str, shape: tuple | None = None):
    try:
        import numpy as np
        arr = np.fromfile(path, dtype=np.float64)
        if shape:
            try:
                arr = arr.reshape(shape)
            except ValueError:
                pass
        return arr
    except Exception:
        return None


def load_field(path: str, output_format: str = "npz", shape: tuple | None = None):
    if not os.path.isfile(path):
        return None
    if output_format == "npz":
        return _load_field_npz(path)
    if output_format == "raw_float64":
        return _load_field_raw(path, shape)
    return None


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
        n = min(a.size, b.size)
        a = a.flat[:n]
        b = b.flat[:n]
    else:
        a = a.ravel()
        b = b.ravel()
    diff     = a - b
    l2_abs   = float(np.linalg.norm(diff))
    linf_abs = float(np.max(np.abs(diff)))
    norm_a   = float(np.linalg.norm(a))
    norm_b   = float(np.linalg.norm(b))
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
    return bool(np.all(np.isfinite(arr)))


# ── requirements engine ───────────────────────────────────────────────────────

VALID_OPT_OPERATORS = {"lt", "gt", "lte", "gte", "eq"}


def evaluate_requirements(metrics: dict, requirements: list[dict]) -> dict:
    """``{"passed", "results": [{"metric", "operator", "threshold", "actual", "met"}]}``.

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
                "metric": metric, "operator": operator,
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
            "metric": metric, "operator": operator,
            "threshold": thr, "actual": actual, "met": met,
        })
        if not met:
            all_met = False

    return {"passed": all_met, "results": results}
