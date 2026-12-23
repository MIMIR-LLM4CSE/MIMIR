"""One timed measure at a time on a machine.

Two runs timed at once on one machine share its cores, its memory bandwidth and its
caches, and the ratchet takes their interference for a gain or a loss. A trial's draws and
a profile wait for a lock every project, copy and session on this machine shares: in a
node-local private directory, so two nodes of a cluster never wait on each other.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Iterator

from .. import locks
from ..atomic import read_json, write_text
from . import proc_run

_POLL_S = 0.5


def lock_dir() -> str:
    """This machine's queue: ``MIMIR_MEASURE_LOCK_DIR``, else a private dir in its temp."""
    return (os.environ.get("MIMIR_MEASURE_LOCK_DIR")
            or os.path.join(tempfile.gettempdir(), f"mimir-measure-{os.getuid()}"))


def _paths() -> tuple[str, str]:
    base = lock_dir()
    os.makedirs(base, mode=0o700, exist_ok=True)
    return os.path.join(base, "measure.lock"), os.path.join(base, "holder.json")


def holder() -> dict | None:
    """What times on this machine now, as it announced itself; None if nothing."""
    try:
        return read_json(_paths()[1])
    except OSError:
        return None


@contextlib.contextmanager
def measuring(what: str) -> Iterator[dict]:
    """Hold this machine's measure for the block; yields ``{"waited_s", "behind"}``, what
    the wait was and who held the measure when it began."""
    lock_path, holder_path = _paths()
    started = time.monotonic()
    record: dict = {"waited_s": 0.0}
    lock = locks.take(lock_path, blocking=False)
    if lock is None:
        record["behind"] = (holder() or {}).get("what", "")
    while lock is None:
        proc_run.tell()
        time.sleep(_POLL_S)
        lock = locks.take(lock_path, blocking=False)
    record["waited_s"] = round(time.monotonic() - started, 1)
    try:
        write_text(holder_path, json.dumps({"what": what, "pid": os.getpid(), "since": time.time()}))
        yield record
    finally:
        with contextlib.suppress(OSError):
            os.unlink(holder_path)
        locks.release(lock)
