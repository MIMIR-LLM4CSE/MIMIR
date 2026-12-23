"""What a campaign measures on this machine now: one measure at a time, which one it is for who
reads the bench, and the way to stop it from another call or another process."""

from __future__ import annotations

import contextlib
import os
import socket
from collections.abc import Iterator

from ...clock import utc_iso
from ... import locks
from ...atomic import read_json, write_json
from .. import proc_run
from ..errors import BenchError
from .records import Bench


class Stopped(BenchError):
    """The measure under way was asked to stop."""


def _paths(b: Bench) -> tuple[str, str, str]:
    """The lock, what it is held for, and the stop asked."""
    at = os.path.join(b.campaign_dir(), "running")
    return f"{at}.lock", f"{at}.json", f"{at}.stop"


class Held:
    """The campaign's one measure here, once taken (``holding``)."""

    def __init__(self, b: Bench) -> None:
        self.b = b
        self._lock, self._info, self._stop = _paths(b)

    def announce(self, trial: int, what: str = "trial", note: str = "") -> None:
        """Say that *trial* runs, or, as *what*, the last checks (final)."""
        write_json(self._info, {"trial": trial, "what": what, "note": note, "since": utc_iso(), "pid": os.getpid(),
                                "host": socket.gethostname()})

    def on_process(self, pid: int) -> None:
        """Told of each process of the measure (``proc_run.told``): ends or refuses it once a stop
        was asked."""
        if pid:
            write_json(self._info, {**(read_json(self._info, {}) or {}), "child": pid})
            if os.path.exists(self._stop):
                proc_run.stop_session(pid)
        elif os.path.exists(self._stop):
            raise Stopped("stopped before it ended")


@contextlib.contextmanager
def holding(b: Bench) -> Iterator[Held]:
    """Take the campaign's measure here for the block; refused while another holds it. A stop
    asked meanwhile ends the process running, and the next to start raises ``Stopped``."""
    held = Held(b)
    lock_path, info, stop = _paths(b)
    lock = locks.take(lock_path, blocking=False)
    if lock is None:
        raise BenchError(f"{_named(read_json(info, {}) or {})} of {b.name} is still running",
                         hint=f"Its answer comes when it ends; bench_decide(name={b.name!r}, action='stop') stops it.")
    try:
        for left in (info, stop):
            with contextlib.suppress(OSError):
                os.remove(left)
        with proc_run.told(held.on_process):
            yield held
    finally:
        for left in (info, stop):
            with contextlib.suppress(OSError):
                os.remove(left)
        locks.release(lock)


def _named(info: dict) -> str:
    return "the last check" if info.get("what") == "final" else f"trial {info.get('trial', '?')}"


def now(b: Bench) -> dict:
    """The measure running here: ``trial``, ``what``, ``note``, ``since``; {} for none, or when the
    process that ran it is gone."""
    if not b.active():
        return {}
    info = read_json(_paths(b)[1], {}) or {}
    if info and info.get("host") == socket.gethostname():
        try:
            os.kill(int(info["pid"]), 0)
        except (ProcessLookupError, ValueError, KeyError):
            return {}
        except PermissionError:
            pass
    return info


def refuse(b: Bench) -> None:
    """Refuse what would change the files or the records under a measure."""
    if info := now(b):
        raise BenchError(f"{_named(info)} of {b.name} is still running",
                         hint="Its answer comes when it ends; bench_decide(action='stop') stops it.")


def stop(b: Bench) -> dict:
    """Ask the measure running here to stop, and end its process: what it was, {} for none."""
    info = now(b)
    if info:
        with open(_paths(b)[2], "w", encoding="utf-8"):
            pass
        if info.get("child") and info.get("host") == socket.gethostname():
            proc_run.stop_session(int(info["child"]))
    return info
