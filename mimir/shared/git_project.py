"""Running git on the project, and what to say when git does not hold it.

A writing sub-agent works in a copy (a git worktree) and a merge picks commits: without a
repository, or one with no commit, there is neither. The way out is to put the project
under git, with the user's agreement since it is their project: a refusal that only sends
the agent around it leaves the work half done.
"""
from __future__ import annotations

import os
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


# The directories already kept out, per process: a later write need not ask git again.
_KEPT_OUT: set[str] = set()


def keep_out_of_commits(path: str) -> bool:
    """Keep the directory *path*, which MIMIR writes in a project (its proxy store), out of
    the project's commits: a line in the repository's ``info/exclude``, which no commit
    carries and every worktree of it reads. Whether it is out; False outside a repository,
    to be asked again once there is one."""
    path = os.path.realpath(path)
    if path in _KEPT_OUT:
        return True
    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        return False
    ok, top = git(["rev-parse", "--show-toplevel"], parent)
    rel = os.path.relpath(path, os.path.realpath(top)) if ok else ".."
    if rel == ".." or rel.startswith(".." + os.sep):
        return False
    pattern = "/" + rel.replace(os.sep, "/") + "/"
    ignored, _ = git(["check-ignore", "-q", "--", pattern.lstrip("/")], top)
    if not ignored:
        ok, where = git(["rev-parse", "--git-path", "info/exclude"], top)
        if not ok:
            return False
        exclude = os.path.join(top, where)
        try:
            with open(exclude, encoding="utf-8") as fh:
                known = fh.read()
        except OSError:
            known = ""
        if pattern not in known.splitlines():
            try:
                os.makedirs(os.path.dirname(exclude), exist_ok=True)
                with open(exclude, "a", encoding="utf-8") as fh:
                    fh.write(("" if not known or known.endswith("\n") else "\n")
                             + "# MIMIR's proxy store: kept out of the project's commits\n"
                             + pattern + "\n")
            except OSError:
                return False
    _KEPT_OUT.add(path)
    return True
