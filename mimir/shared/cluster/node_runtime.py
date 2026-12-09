"""MIMIR's node-side code, staged where a batch job already reads and writes.

A proxy job runs MIMIR's runner, measuring launcher and post-run step on the node,
where the installation may not be mounted; the proxy store is, since the job writes
there. A copy of the package runs it, one per content of the package, under a Python
found on the node (``script.node_python_lines``; ``docs/SERVERS_DETAILED.md``).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time

from ..launcher import PACKAGE_PARENT

RUNTIME_DIRNAME = ".mimir-runtime"
# Beside the copies: which interpreter fitted a job on each kind of node
# (``cluster.script.node_python_lines``), kept across copies of the package.
INTERPRETERS_DIRNAME = "interpreters"

# Never run on a node: the editor extension, the tests, compiled caches.
_SKIPPED = frozenset({"vscode-extension", "node_modules", "tests", "__pycache__"})

# A copy left unused this long belongs to no queued job.
_KEEP_S = 14 * 86400

_PACKAGE = os.path.join(PACKAGE_PARENT, "mimir")


def _ignore(_directory: str, names: list[str]) -> list[str]:
    return [n for n in names if n in _SKIPPED or n.endswith((".pyc", ".lock"))]


def _fingerprint() -> str:
    """What the copied files are, by path, size and modification time."""
    digest = hashlib.sha256()
    for here, dirs, files in os.walk(_PACKAGE):
        dirs[:] = sorted(d for d in dirs if d not in _SKIPPED)
        for name in sorted(set(files) - set(_ignore(here, files))):
            path = os.path.join(here, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            digest.update(f"{os.path.relpath(path, _PACKAGE)}\0{st.st_size}\0"
                          f"{st.st_mtime_ns}\n".encode())
    return digest.hexdigest()[:16]


def _prune(base: str, keep: str) -> None:
    now = time.time()
    for name in os.listdir(base):
        if name == INTERPRETERS_DIRNAME:
            continue
        path = os.path.join(base, name)
        try:
            stale = name != keep and now - os.stat(path).st_mtime > _KEEP_S
        except OSError:
            continue
        if stale:
            shutil.rmtree(path, ignore_errors=True)


def stage(store: str) -> tuple[str, str]:
    """The directory holding the ``mimir`` package a job under *store* imports:
    ``(parent, "")``, or ``("", why not)`` when the copy could not be made."""
    base = os.path.join(store, RUNTIME_DIRNAME)
    fingerprint = _fingerprint()
    parent = os.path.join(base, fingerprint)
    if os.path.isdir(parent):
        os.utime(parent)
        return parent, ""
    partial = f"{parent}.partial-{os.getpid()}"
    try:
        os.makedirs(base, exist_ok=True)
        shutil.copytree(_PACKAGE, os.path.join(partial, "mimir"), ignore=_ignore)
        try:
            os.rename(partial, parent)
        except OSError:
            # Another submission staged the same content first.
            if not os.path.isdir(parent):
                raise
            shutil.rmtree(partial, ignore_errors=True)
    except OSError as exc:
        shutil.rmtree(partial, ignore_errors=True)
        return "", f"Could not copy MIMIR's node-side code to {base}: {exc}"
    _prune(base, fingerprint)
    return parent, ""


def interpreters_dir(store: str) -> str:
    """Where the jobs under *store* remember the interpreter that fitted their node."""
    return os.path.join(store, RUNTIME_DIRNAME, INTERPRETERS_DIRNAME)
