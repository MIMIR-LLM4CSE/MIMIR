"""Where a profiled program runs and what is kept of how it went: started in the workspace as
a trial is, its output to the profile's log, bounded in time, and a run that ended badly
under its profiler noted, since what was recorded then stops where the run did; with what
the run's own measurement, never profiled, learnt of it."""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable, NamedTuple, TextIO

from .. import proc_run

Mark = Callable[[str, list[str]], None]


@dataclass(frozen=True)
class Measured:
    """What a trial's run learnt of the command profiled: its wall time, the largest memory
    it held and its region's time, each None when the trial ran other code; the CPU seconds
    the profiler is to record (the region's when it marks one); what it ran (``proc_run``'s
    fingerprint); whether it marks a region."""
    wall_s: float | None = None
    peak_mb: float | None = None
    region_s: float | None = None
    cpu_s: float | None = None
    fingerprint: dict | None = None
    regions: bool = False


class Took(NamedTuple):
    """One run of the program under a profiler: how it ended and how long it lasted, its
    marked region alone when it was given one to mark."""
    returncode: int
    wall_s: float
    region_s: float | None = None

    def ending(self) -> str:
        """How a run that did not end well ended, else ""."""
        code = self.returncode
        if not code:
            return ""
        return f"was killed by signal {-code if code < 0 else code - 128}" if code < 0 or code > 128 else f"exited {code}"


def ended_as(code: int, code_file: str) -> int:
    """How a program ended: as *code_file* says when there is one, else its profiler's *code*."""
    if code_file and os.path.isfile(code_file):
        with open(code_file) as fh:
            return int(fh.read().strip() or code)
    return code


@dataclass
class Session:
    """*root* the directory the program starts from, *log* where its output goes, *timeout*
    how long a run may take; *cuts* says each recorded run that did not end well."""
    root: str
    log: TextIO | None
    timeout: float | None = None
    cuts: list[str] = field(default_factory=list)

    def run(self, argv: list[str], *, stdout: TextIO | int | None = None, text: bool = False,
            region: Mark | None = None, **kwargs) -> subprocess.CompletedProcess:
        """*argv*, its errors to the log, and its output too unless *stdout* takes it."""
        return proc_run.run(argv, cwd=self.root, stdout=self.log if stdout is None else stdout,
                            stderr=subprocess.STDOUT if stdout is None else self.log,
                            timeout=self.timeout, region=region, **({"text": True} if text else {}), **kwargs)

    def program(self, argv: list[str], *, region: Mark | None = None, code_file: str = "") -> Took:
        """The program under a profiler, *argv* the whole command; *code_file* is where the
        program's exit code is left when the profiler's own does not say it."""
        start = time.monotonic()
        done = self.run(argv, region=region)
        spent = time.monotonic() - start
        return Took(ended_as(done.returncode, code_file), spent, (getattr(done, "region", None) or {}).get("time_s"))

    def recorded(self, took: Took, tool: str) -> None:
        """Note that the run *tool* recorded did not end well, when it did not."""
        if took.ending():
            cut = f"the run {took.ending()} under {tool}: what was recorded stops there (see profile.log)"
            if cut not in self.cuts:
                self.cuts.append(cut)

    def with_cuts(self, section: dict) -> dict:
        """*section*, saying that it is partial when a run it was made from was cut short."""
        if not self.cuts:
            return section
        key = "unavailable" if section.get("unavailable") else "note"
        return {**section, key: "; ".join(filter(None, [section.get(key), *self.cuts])),
                **({} if key == "unavailable" else {"partial": True})}
