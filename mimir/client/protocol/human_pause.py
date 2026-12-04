"""Time spent waiting on a person, excluded from tool timeout budgets.

An approval card waits inside the tool call; counting it reported calls as timed out
before they ran. Thread-local, so sessions never see each other's pauses; reentrant.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, TypeVar

_T = TypeVar("_T")

_local = threading.local()


@contextmanager
def human_pause() -> Iterator[None]:
    """Mark a block of code as waiting on the user, not on the tool.

    Counted, not nested: two coroutines of one loop may wait on two cards and finish in
    either order; the pause runs from the first entry to the last exit.
    """
    _local.depth = getattr(_local, "depth", 0) + 1
    if _local.depth == 1:
        _local.started = time.monotonic()
    try:
        yield
    finally:
        _local.depth -= 1
        if _local.depth == 0:
            _local.total = getattr(_local, "total", 0.0) + (time.monotonic() - _local.started)
            _local.started = None


async def wait_for_person(wait: Callable[..., _T], *args: Any) -> _T:
    """Run *wait*, a blocking wait on the user, in a thread; human time on this one too.

    The event loop goes on meanwhile (concurrent calls, run watchers), and the tool
    budgets measured on this thread do not count the wait. The caller's context travels.
    """
    with human_pause():
        return await asyncio.to_thread(wait, *args)


def elapsed() -> float:
    """Seconds this thread has spent waiting on the user, including a pause in progress.

    Monotonically increasing for the life of the thread; callers take differences
    across an interval rather than reading it as an absolute.
    """
    total = getattr(_local, "total", 0.0)
    if getattr(_local, "depth", 0) > 0:
        total += time.monotonic() - _local.started
    return total
