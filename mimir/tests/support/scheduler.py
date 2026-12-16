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


def submit_through_path(case: unittest.TestCase) -> None:
    """Run what ``commands.run_bash`` is asked to (a submitter) as argv found on the PATH,
    without the login shell, which would rebuild the PATH a test narrowed to its fakes,
    until *case* ends. A command not found answers as a shell does, 127."""
    import shlex
    import subprocess

    from mimir.shared.cluster import commands as cluster_commands
    from mimir.shared.responses import err

    def run_bash(script: str, timeout: int, stdin: str | None = None, *, host: str = "") -> dict:
        try:
            res = subprocess.run(shlex.split(script), input=stdin, capture_output=True, text=True,
                                 timeout=timeout)
        except FileNotFoundError:
            return err(f"{script}: command not found", returncode=127, stdout="", stderr="")
        return cluster_commands.command_result(res)

    original = cluster_commands.run_bash
    cluster_commands.run_bash = run_bash
    case.addCleanup(setattr, cluster_commands, "run_bash", original)
