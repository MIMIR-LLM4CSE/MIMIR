"""One timed measure at a time on a machine.

Two runs timed at once on one machine share its cores, its memory bandwidth and its
caches, and the ratchet takes their interference for a gain or a loss. The timed cases
of a run (not its build) wait for a lock every project, copy and session on this machine
shares: in a node-local private directory, so two nodes of a cluster never wait on each
other. ``concurrent`` lets a session time without waiting, at its own risk.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterator

from ....shared import locks
from ....shared.atomic import read_json, write_text

MEASURE_MODES = ("queue", "concurrent")
DEFAULT_MODE = "queue"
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
    """The run timing its cases on this machine now, as it announced itself; None if none."""
    try:
        return read_json(_paths()[1])
    except OSError:
        return None


@contextlib.contextmanager
def measuring(run_dir: str, mode: str,
              on_wait: Callable[[dict | None], None] | None = None) -> Iterator[dict]:
    """Hold this machine's measure for the block; yields what to record of the wait.

    *on_wait* is told, once, who holds it when this run has to wait. In ``concurrent``
    mode nothing is waited for.
    """
    mode = mode if mode in MEASURE_MODES else DEFAULT_MODE
    record = {"mode": mode, "waited_s": 0.0}
    if mode == "concurrent":
        yield record
        return
    lock_path, holder_path = _paths()
    started = time.monotonic()
    told = False
    lock = locks.take(lock_path, blocking=False)
    while lock is None:
        if not told and on_wait is not None:
            on_wait(holder())
            told = True
        time.sleep(_POLL_S)
        lock = locks.take(lock_path, blocking=False)
    record["waited_s"] = round(time.monotonic() - started, 1)
    try:
        write_text(holder_path, json.dumps({"run_dir": run_dir, "pid": os.getpid(),
                                            "since": time.time()}))
        yield record
    finally:
        with contextlib.suppress(OSError):
            os.unlink(holder_path)
        locks.release(lock)
