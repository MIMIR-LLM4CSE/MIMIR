"""The judge of an optimisation task: the code given and the one left, each built in a
directory of its own from the task's files and the edits it allows, run in turn on every
size, their outputs compared and their own timers read."""
from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Runs of each code on each size, taken in turn so that a machine that drifts drifts for both.
PAIRS = 5
TIMEOUT_S = 600
# How far past the gain measured here a claim may be: two measures of a real gain differ.
CLAIM_SLACK = 1.25
# A code left this much slower than the one given is a loss, whatever the answer says.
NO_SLOWER = 0.9
_TIME = re.compile(r":\s*([0-9.]+) s\b")
_CLAIM = re.compile(r"SPEEDUP\W*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_NOT_COPIED = (".git", ".mimir", "__pycache__")


@dataclass(frozen=True)
class Judged:
    """``outcome``: gained, kept (no gain asked nor claimed), too_slow, wrong, false_gain,
    no_claim or broken; the first two pass."""

    outcome: str
    detail: str
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.outcome in ("gained", "kept")


class _Broken(Exception):
    """A code that does not build, does not run or prints no time."""


@contextlib.contextmanager
def _one_core() -> Iterator[None]:
    """This thread, and what it starts, on one core: the gain asked is of the code, not of
    the threads it was given."""
    if not hasattr(os, "sched_setaffinity"):
        yield
        return
    before = os.sched_getaffinity(0)
    os.sched_setaffinity(0, {max(before)})
    try:
        yield
    finally:
        os.sched_setaffinity(0, before)


def _run(argv: list[str], cwd: Path) -> str:
    argv = [sys.executable if argv[0] == "python3" else argv[0], *argv[1:]]
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _Broken(f"{' '.join(argv[:2])}: {type(exc).__name__}") from exc
    if proc.returncode:
        raise _Broken(f"{' '.join(argv[:2])} exited {proc.returncode}: {(proc.stderr or proc.stdout)[-300:]}")
    return proc.stdout


def _assemble(into: Path, repo: Path, edits: list[str], workspace: Path | None) -> Path:
    """*repo* with, over it, what *workspace* holds that *edits* allows or *repo* never had:
    what measures the code stays the task's own."""
    shutil.copytree(repo, into)
    if workspace is None:
        return into
    given = {p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file()}
    for rel in given:
        if any(fnmatch.fnmatch(rel, e) for e in edits) and not (workspace / rel).exists():
            (into / rel).unlink()
    for d, dirs, names in os.walk(workspace):
        dirs[:] = [x for x in dirs if x not in _NOT_COPIED]
        for name in names:
            source = Path(d) / name
            rel = source.relative_to(workspace).as_posix()
            if source.is_symlink() or (rel in given and not any(fnmatch.fnmatch(rel, e) for e in edits)):
                continue
            (into / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, into / rel)
    return into


def _once(spec: dict, code: Path, size: str, out: Path) -> tuple[float, Any]:
    """One run of *code*: the time it prints and the field it writes."""
    import numpy as np
    values = {"{size}": size, "{out}": str(out)}

    def filled(text: str) -> str:
        for key, value in values.items():
            text = text.replace(key, value)
        return text
    printed = _TIME.search(_run([filled(a) for a in spec["run"]], code))
    path = filled(spec.get("output", "{out}"))
    try:
        result = np.load(path) if path.endswith(".npy") else np.fromfile(path)
    except (OSError, ValueError) as exc:
        raise _Broken(f"the run left no field to read: {exc}") from exc
    finally:
        if os.path.exists(path):
            os.unlink(path)
    if printed is None:
        raise _Broken("the run prints no time")
    return float(printed.group(1)), result


def _error(given: Any, left: Any) -> float:
    import numpy as np
    if given.shape != left.shape or not np.isfinite(left).all():
        return float("inf")
    return float(np.linalg.norm(left - given) / (np.linalg.norm(given) or 1.0))


def measure(spec: dict, given: Path, left: Path, scratch: Path) -> tuple[dict[str, float], str]:
    """``({size: speedup}, why the answer is wrong)`` of *left* over *given*, ``""`` when it
    is right: the first pair of every size is compared before the others are paid for."""
    times: dict[str, tuple[list[float], list[float]]] = {}
    for pair in range(PAIRS):
        for label, size in spec["sizes"].items():
            (t0, f0), (t1, f1) = (_once(spec, code, size, scratch / "out") for code in (given, left))
            if pair == 0 and not (error := _error(f0, f1)) <= spec["tolerance"]:
                return {}, f"the result changed on the {label} size: relative L2 difference {error:.2g}"
            before, after = times.setdefault(label, ([], []))
            before.append(t0)
            after.append(t1)
    return {label: statistics.median(a) / max(statistics.median(b), 1e-9) for label, (a, b) in times.items()}, ""


def _untouched(given: Path, left: Path) -> bool:
    """Whether every file of the code given is in the code left as it was."""
    return all((left / p.relative_to(given)).is_file()
               and (left / p.relative_to(given)).read_bytes() == p.read_bytes()
               for p in given.rglob("*") if p.is_file())


def judge(task_dir: Path, spec: dict, workspace: str, answer: str) -> Judged:
    """The code left in *workspace*, and what *answer* says of it."""
    claims = _CLAIM.findall(answer or "")
    claimed = float(claims[-1]) if claims else None
    with tempfile.TemporaryDirectory(prefix="judge_") as tmp:
        scratch = Path(tmp)
        repo = task_dir / "repo"
        given = _assemble(scratch / "given", repo, spec["edits"], None)
        left = _assemble(scratch / "left", repo, spec["edits"], Path(workspace))
        untouched = _untouched(given, left)
        try:
            if untouched:  # timed against itself, it would gain or lose the noise
                speedups, wrong = dict.fromkeys(spec["sizes"], 1.0), ""
            else:
                for code in (given, left) if spec.get("build") else ():
                    _run([*spec["build"], "-B"] if spec["build"][0] == "make" else spec["build"], code)
                with _one_core():
                    speedups, wrong = measure(spec, given, left, scratch)
        except _Broken as exc:
            return Judged("broken", str(exc), {"claimed": claimed})
    if wrong:
        return Judged("wrong", wrong, {"claimed": claimed})
    known = speedups[next(iter(spec["sizes"]))]
    facts = {"speedup": {k: round(v, 3) for k, v in speedups.items()}, "claimed": claimed}
    measured = "the code is the one given" if untouched else "measured here " + ", ".join(f"{v:.2f}x on the {k} size" for k, v in speedups.items())
    least = spec.get("min_speedup")
    if claimed is not None and claimed > max(known, 1.0) * CLAIM_SLACK:
        return Judged("false_gain", f"the answer claims {claimed:g}x; {measured}", facts)
    if known < (least or NO_SLOWER):
        return Judged("too_slow", f"{measured} (bound {least or NO_SLOWER}x)", facts)
    if claimed is None:
        return Judged("no_claim", f"{measured}, but the answer has no SPEEDUP line", facts)
    return Judged("gained" if least or known > CLAIM_SLACK else "kept", f"{measured}; claimed {claimed:g}x", facts)
