"""Running git on the project, and what to say when git does not hold it.

A writing sub-agent works in a copy (a git worktree) and a merge picks commits: without a
repository, or one with no commit, there is neither. The way out is to put the project
under git, with the user's agreement since it is their project: a refusal that only sends
the agent around it leaves the work half done.
"""
from __future__ import annotations

import subprocess

from .paths.protected import GIT_INERT

GIT_TIMEOUT_SECS = 120

PUT_UNDER_GIT = (
    "Ask the user whether to put the project under git, then, if they agree: `git init` at "
    "its root, `proxy_bench/` and build outputs in `.gitignore`, and a first commit of what "
    "is there (`git add -A && git commit -m 'Initial state'`). Then call this again."
)


def git(args: list[str], cwd: str, *, timeout: float = GIT_TIMEOUT_SECS) -> tuple[bool, str]:
    """Run one git command with no hook or monitor of the repository's own: ``(ok, output)``,
    never raising."""
    try:
        done = subprocess.run(["git", *GIT_INERT, *args], cwd=cwd, capture_output=True,
                              text=True, timeout=timeout)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return done.returncode == 0, ((done.stdout or "") + (done.stderr or "")).strip()
