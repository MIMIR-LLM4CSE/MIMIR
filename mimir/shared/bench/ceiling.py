"""The most an edit can gain, by Amdahl's law: the share of the best run's time under the
files it changes (their ``reach``, and that of the files compiled with them), plus what the
profile cannot place (a thread pool may be the code's) and the sampling error. The ceiling
errs high: an edit under it could not be kept even removing all of that time.
"""
from __future__ import annotations

import math
import os

from . import build_trace

# Fortran's source suffixes, which a profile's frames are matched against too.
FORTRAN_EXT = (".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp", ".cuf")
# Files a CPU profile places: an edit of any other (a build file, a configuration, a GPU
# kernel, data) may change everything, and leaves the ceiling unknown.
SOURCE_EXT = (".py", ".pyx", ".c", ".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx",
              ".inl", ".ipp", ".tpp", ".rs", ".go", ".jl", *FORTRAN_EXT)
# Standard errors added to a sampled share.
Z = 3.0
# A share a deterministic profiler gave is not the run's time (cProfile's overhead per call,
# callgrind's instructions): half of it added again, and at least this.
DETERMINISTIC_MARGIN = 0.01
DETERMINISTIC = ("cprofile", "callgrind")
# Fewer samples than this say too little to bound anything.
MIN_SAMPLES = 50


def compiled_with(changed: list[str], rules: dict[str, set[str]], root: str) -> set[str]:
    """The workspace files (relative to *root*) built in one unit with a changed file."""
    full = {os.path.realpath(os.path.join(root, c)) for c in changed}
    out: set[str] = set()
    for deps in rules.values():
        real = {os.path.realpath(d) for d in deps}
        if real & full:
            out.update(os.path.relpath(d, os.path.realpath(root)).replace(os.sep, "/")
                       for d in real if d.startswith(os.path.realpath(root) + os.sep))
    return out - set(changed)


def unplaced(changed: list[str], before: list[str]) -> list[str]:
    """The changed files a CPU profile cannot place: not source code, or new."""
    known = set(before)
    return [c for c in changed if not c.lower().endswith(SOURCE_EXT) or c not in known]


def estimate(profile: dict, changed: list[str], also: set[str] | None = None) -> dict:
    """The ceiling of an edit of *changed* (and *also*, built with them) under *profile*:
    ``{"ceiling", "share", "files", "unplaced_time", "margin"}``, or ``{"unknown": why}``."""
    reach = profile.get("reach")
    if profile.get("gpu"):
        return {"unknown": "the run uses a GPU, whose time a CPU profile does not see"}
    if not isinstance(reach, dict) or not profile.get("files"):
        return {"unknown": profile.get("unavailable")
                or "the profile places no time in the workspace's files"}
    tool = str(profile.get("tool") or "")
    samples = int(profile.get("samples") or 0)
    if tool not in DETERMINISTIC and samples < MIN_SAMPLES:
        return {"unknown": f"the profile has {samples} samples, too few to bound a share"}
    touched = sorted(set(changed) | (also or set()))
    shares = {f: float(reach[f]) for f in touched if reach.get(f)}
    share = min(sum(shares.values()), 1.0)
    # cProfile sees the main thread only, its outside time under the code's cumulative times.
    loose = 0.0 if tool == "cprofile" else float(sum((profile.get("outside") or {}).values()))
    share = min(share + loose, 1.0)
    margin = (max(share / 2, DETERMINISTIC_MARGIN) if tool in DETERMINISTIC
              else Z * math.sqrt(max(share * (1 - share), 0.25 / samples) / samples))
    return {"ceiling": round(min(share + margin, 1.0), 4), "share": round(share, 4),
            "files": {f: round(s, 4) for f, s in sorted(shares.items(), key=lambda kv: -kv[1])},
            "unplaced_time": round(loose, 4), "margin": round(margin, 4)}


def warning(profile: dict | None, changed: list[str], before: list[str], root: str, margin: float) -> str | None:
    """What to say of an edit of *changed* (*before* the best's files) whose ceiling under
    the best's *profile* is below *margin*, the least a trial must gain; None otherwise."""
    if not profile or not changed or unplaced(changed, before):
        return None
    compiled = tuple(e for e in SOURCE_EXT if e not in (".py", ".pyx"))
    rules = build_trace.rules_under(root) if any(c.lower().endswith(compiled) for c in changed) else {}
    found = estimate(profile, changed, compiled_with(changed, rules, root))
    top = found.get("ceiling")
    if top is None or top >= margin:
        return None
    where = ", ".join(f"{f} {s:.1%}" for f, s in list(found["files"].items())[:4]) or "none of its samples"
    return (f"the best's profile puts {where} under this edit: at most {top:.1%} of its time with what it cannot "
            f"place and the sampling error, under the {margin:.1%} margin, so removing all of it could not be "
            "kept; lab_profile says where the time goes (this does not hold when the edit changes more than "
            "the profile saw: another algorithm, library or build)")
