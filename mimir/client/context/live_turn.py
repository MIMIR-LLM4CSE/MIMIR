"""The steps of the turn in progress, on disk until the turn is recorded.

A conversation is saved when its turn ends. A server that dies before that loses the
turn's steps: the edits stay on disk, and nothing in the conversation says they were
made. Each step's messages are added here as the loop produces them; the file goes once
the turn is recorded, and a conversation loaded with one left takes its steps back.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
from typing import Any

from ...shared.paths.state import LIVE_TURN_FILENAME, session_file
from ..config import paths

logger = logging.getLogger(__name__)


def live_turn_path(session_id: str) -> str:
    return session_file(LIVE_TURN_FILENAME, session_id, paths.STATE_DIR)


class LiveTurn:
    """The log of one turn: its opening message, then each message after it, once each.

    Messages are told apart by identity: the history passes may shorten what comes
    before the opening, but never replace a message of the turn without replacing it
    whole, so a message already written is never written again.
    """

    def __init__(self, session_id: str, opening: dict[str, Any] | None) -> None:
        self._path = live_turn_path(session_id) if session_id and opening else ""
        self._opening = opening
        self._written: set[int] = set()

    def record(self, messages: list[dict[str, Any]]) -> None:
        """Add the messages of *messages* from the opening on that are not written yet."""
        if not self._path:
            return
        start = next((i for i, m in enumerate(messages) if m is self._opening), None)
        if start is None:
            return  # the opening was summarized away; what was written stands
        fresh = [m for m in messages[start:] if id(m) not in self._written]
        if not fresh:
            return
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as f:
                for m in fresh:
                    f.write(json.dumps(m, ensure_ascii=False, default=str) + "\n")
        except OSError:
            logger.debug("live turn: a step could not be written", exc_info=True)
            return
        self._written.update(id(m) for m in fresh)


def clear_live_turn(session_id: str | None) -> None:
    """Forget the log of *session_id*'s turn: it is recorded, or it never needed one."""
    if session_id:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(live_turn_path(session_id))


def take_live_turn(session_id: str) -> list[dict[str, Any]]:
    """The messages of a turn left unrecorded in *session_id*, and the log gone; [] if none.

    A line the death cut short is dropped with whatever followed it.
    """
    path = live_turn_path(session_id)
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    except OSError:
        logger.warning("live turn of %s could not be read", session_id, exc_info=True)
        return []
    messages: list[dict[str, Any]] = []
    for line in lines:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            break
        if isinstance(message, dict):
            messages.append(message)
    clear_live_turn(session_id)
    return messages
