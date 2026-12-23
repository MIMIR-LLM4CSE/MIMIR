"""What lies outside code.paths: an edit there would be measured without being the trial's."""

from __future__ import annotations

import hashlib
import os
import subprocess

from ...paths.protected import GIT_INERT
from ..workspace import Workspace
from .records import Bench


def outside_state(ws: Workspace, entries: list[str]) -> dict | None:
    """The workspace's tracked files edited outside *entries* (git's view, each with its
    content's hash) and its HEAD; None outside a git work tree."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *GIT_INERT, "-C", ws.root, *args], capture_output=True, text=True, timeout=60)
    try:
        top = git("rev-parse", "--show-toplevel")
        if top.returncode:
            return None
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=no")
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = git("rev-parse", "-q", "--verify", "HEAD").stdout.strip()
    changed: dict[str, str] = {}
    for record in status.stdout.split("\0"):
        if len(record) < 4:
            continue
        rel = os.path.relpath(os.path.join(top.stdout.strip(), record[3:]), ws.root).replace(os.sep, "/")
        if rel.startswith("../") or ws.covers(entries, rel):
            continue
        try:
            with open(ws.path(rel), "rb") as fh:
                changed[rel] = hashlib.sha256(fh.read()).hexdigest()[:16]
        except OSError:
            changed[rel] = "deleted"
    return {"head": head, "changed": changed}


def outside_left(b: Bench) -> None:
    """Record the files outside code.paths as the last run left them: what the bench's own
    build or run writes there (objects or a binary git tracks) is no edit of the next trial."""
    b.save_campaign({**b.campaign(), "outside": outside_state(b.ws, list(b.cfg.code_paths))})


def outside_untouched(b: Bench) -> bool:
    """Whether the files outside code.paths are as the last run left them."""
    return bool(b.active()) and not outside_moved(b.campaign().get("outside"), outside_state(b.ws, list(b.cfg.code_paths)))


def outside_moved(before: dict | None, now: dict | None) -> list[str]:
    if not before or not now:
        return []
    moved = sorted(f for f in set(before["changed"]) | set(now["changed"])
                   if before["changed"].get(f) != now["changed"].get(f))
    return (["HEAD"] if before.get("head") != now.get("head") else []) + moved
