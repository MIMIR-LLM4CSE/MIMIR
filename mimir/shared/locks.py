"""Exclusive locks on a path that hold on every filesystem a cluster mounts.

``flock`` first. Some network filesystems refuse it outright (NFS without its lock
daemon, Lustre mounted without ``-o flock``): there a lock is a directory made beside the
path with ``mkdir``, which is atomic everywhere, naming its holder's host and pid. A
holder of this host whose process is gone has left it; one of another host, whose
process cannot be checked from here, after ``FOREIGN_HOLDER_SECS``.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO, Any

# What a filesystem answers when it has no flock to give: not "held", "unsupported".
_NO_FLOCK = frozenset({errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL})
FOREIGN_HOLDER_SECS = 6 * 3600
_POLL_SECS = 0.05
_POLL_MAX_SECS = 0.5


@dataclass
class Lock:
    """A lock taken: by ``flock`` on *handle*, or as the directory *marker*."""

    path: str
    handle: IO[Any] | None = None
    marker: str = ""


def _marker(path: str) -> str:
    return path + ".lockdir"


def _holder_gone(marker: str) -> bool:
    """Whether the directory lock *marker* was left by a holder that no longer holds it."""
    try:
        with open(os.path.join(marker, "holder"), encoding="utf-8") as f:
            host, pid = f.read().split()[:2]
        stamp = os.stat(marker).st_mtime
    except (OSError, ValueError):
        # Made but not yet named, or named badly: give its maker a moment.
        try:
            return time.time() - os.stat(marker).st_mtime > 60
        except OSError:
            return True
    if host != socket.gethostname():
        return time.time() - stamp > FOREIGN_HOLDER_SECS
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except (PermissionError, ValueError):
        return False
    return False


def _take_marker(path: str) -> Lock | None:
    marker = _marker(path)
    try:
        os.mkdir(marker, 0o700)
    except FileExistsError:
        if not _holder_gone(marker):
            return None
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(marker, "holder"))
        with contextlib.suppress(OSError):
            os.rmdir(marker)
        try:
            os.mkdir(marker, 0o700)
        except FileExistsError:
            return None  # another waiter took it first
    with open(os.path.join(marker, "holder"), "w", encoding="utf-8") as f:
        f.write(f"{socket.gethostname()} {os.getpid()}\n")
    return Lock(path, marker=marker)


def _try_once(path: str) -> Lock | None:
    """The lock on *path*, or None when someone holds it. Raises on any other failure."""
    handle = open(path, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        if exc.errno in _NO_FLOCK:
            return _take_marker(path)
        raise
    return Lock(path, handle=handle)


def take(path: str, *, blocking: bool = True, timeout: float | None = None) -> Lock | None:
    """Take the exclusive lock on *path*, creating its directory if needed.

    Returns None when it is held and *blocking* is off, or *timeout* seconds passed.
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    deadline = None if timeout is None else time.monotonic() + timeout
    wait = _POLL_SECS
    while True:
        lock = _try_once(path)
        if lock is not None or not blocking:
            return lock
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(wait)
        wait = min(wait * 2, _POLL_MAX_SECS)


def release(lock: Lock | None) -> None:
    """Give *lock* back. Never raises."""
    if lock is None:
        return
    if lock.handle is not None:
        with contextlib.suppress(OSError):
            fcntl.flock(lock.handle.fileno(), fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            lock.handle.close()
    if lock.marker:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(lock.marker, "holder"))
        with contextlib.suppress(OSError):
            os.rmdir(lock.marker)


@contextlib.contextmanager
def exclusive(path: str) -> Iterator[Lock]:
    """Hold the lock on *path* for the block, waiting for it as long as it takes."""
    lock = take(path)
    assert lock is not None
    try:
        yield lock
    finally:
        release(lock)
