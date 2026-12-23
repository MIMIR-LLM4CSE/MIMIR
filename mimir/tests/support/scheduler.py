"""Pin which scheduler this machine has of its own, for the rest of one test.

Scheduler resolution starts from a probe of the local machine, made once at import.
A test that does not pin it depends on the host it runs on.
"""
from __future__ import annotations

import unittest

from mimir.shared.cluster import commands as cluster_commands
from mimir.shared.cluster import site as cluster_site


def local_slurm(case: unittest.TestCase, present: bool = True) -> None:
    """Answer the local-scheduler probe with Slurm, or none, until *case* ends."""
    local_scheduler(case, "slurm" if present else "")


def local_scheduler(case: unittest.TestCase, kind: str) -> None:
    """Answer the local-scheduler probe with *kind* (``slurm``, ``lsf`` or "") until *case* ends."""
    original = cluster_site._LOCAL_KIND
    cluster_site._LOCAL_KIND = kind
    case.addCleanup(setattr, cluster_site, "_LOCAL_KIND", original)


def reads_through_stubs(case: unittest.TestCase) -> None:
    """Send ``cluster_commands.capture``, the seam the Slurm reads go through, to whatever stands for
    ``cluster_commands.run_argv`` (a scontrol read) or ``cluster_commands.run_bash`` (the rest) when it is called,
    so a test's canned answers serve both, until *case* ends."""
    import shlex


    def capture(script: str, timeout: int, *, host: str = "") -> str | None:
        argv = shlex.split(script) if script.startswith("scontrol show node") else None
        res = cluster_commands.run_argv(argv, timeout, host=host) if argv else cluster_commands.run_bash(script, timeout, host=host)
        return res.get("stdout", "") if res.get("status") == "ok" else None

    original = cluster_commands.capture
    cluster_commands.capture = capture
    case.addCleanup(setattr, cluster_commands, "capture", original)
