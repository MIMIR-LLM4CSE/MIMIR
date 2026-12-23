"""The current time in UTC, in the forms MIMIR writes, and a sub-agent card's stamps read back."""
from __future__ import annotations

import time
from datetime import datetime, timezone


def utc_stamp() -> str:
    """``2026-10-17T08:10:46Z``: what a record stores."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_iso() -> str:
    """``2026-10-17T08:10:46+00:00``: what a record compared as a date stores."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_minute() -> str:
    """``2026-10-17 08:10``: what a person reads."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")


def utc_date() -> str:
    """``2026-10-17``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def card_epoch(stamp: str | None) -> float:
    """A sub-agent card's timestamp as seconds, or 0 when it has none that parses.

    The cards write local time without an offset, and both are read on the machine
    that wrote them, so a naive parse is right there, and a stamp that does not
    parse yields 0 rather than failing a read.
    """
    try:
        return time.mktime(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return 0.0
