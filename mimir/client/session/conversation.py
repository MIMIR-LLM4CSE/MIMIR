"""One conversation in memory: the one copy every writer goes through.

:class:`Conversations` hands out the same :class:`Conversation`
object to whoever asks for a session id, the connection and the pool alike, and every
change goes through it and is saved from it. They all run on the server's one event
loop, so nothing about sharing it needs a lock.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from ..context.checkpoints import Checkpoints
from ..context.live_turn import take_live_turn
from ..protocol.messages import reconcile_tool_pairs
from ..query_engine.history import carries_compaction_summary
from .store import FullSession, SessionMeta, SessionStore

logger = logging.getLogger(__name__)


def turn_messages(full: list[dict], submitted: int | None = None,
                  start: Any = None) -> list[dict]:
    """The slice of *full* this turn produced, from the loop's boundary *start*.

    The submitted length stops being an index once the budget rewrote the list; it is
    only the fallback, and then the answer alone.
    """
    if not isinstance(start, int):
        start = submitted
    if not isinstance(start, int):
        return full[-1:] if full else []
    added = full[start:] if len(full) > start else []
    return added or full[-1:]


def trim_front(history: list[dict], counts: list[int], usable: int) -> int:
    """Drop the oldest messages until *history* fits *usable* tokens; return how many went.

    *counts* are per-message token counts. The window then starts on a turn boundary, never
    on an orphaned tool result; at least one message stays.
    """
    before = len(history)
    total = sum(counts)
    idx = 0
    while total > usable and len(history) > 1 and idx < len(counts):
        history.pop(0)
        total -= counts[idx]
        idx += 1
    while history and history[0].get("role") == "tool":
        history.pop(0)
    return before - len(history)


def _resume_window(record: FullSession) -> list[dict]:
    """The window the model resumes on: the stored window if it carries a compaction summary,
    else the untrimmed record.

    Copied message by message (the budget rewrites messages in place) and repaired.
    """
    full = record.llm_history_full or record.llm_history
    resumed = (record.llm_history if carries_compaction_summary(record.llm_history)
               else full)
    window = [dict(m) for m in resumed]
    try:
        return reconcile_tool_pairs(window)
    except Exception:
        logger.warning("conversation %s: its stored window could not be repaired",
                       record.id, exc_info=True)
        return window


INTERRUPTED_TURN_ANSWER = (
    "This turn was interrupted: the MIMIR server stopped before it ended. The steps above "
    "are what it did; files it wrote are as it left them. Ask to continue from there."
)


class Conversation:
    """A conversation: what the model works on, what the user sees, what is owed.

    ``history`` is the working window, ``history_full`` the untrimmed record, ``display``
    the transcript, ``submitted_len`` what the running turn inherited. Also kept here: wakes
    not yet given a turn, the held check-in, the live steering.
    """

    def __init__(self, record: FullSession, *, saved: bool) -> None:
        self.record = record
        self.saved = saved
        self.history: list[dict] = _resume_window(record) if saved else []
        if not record.llm_history_full:
            # The untrimmed record is always the archive. Sessions saved before it
            # existed only have the trimmed window, which is still the best they have.
            record.llm_history_full = list(record.llm_history)
        self.submitted_len = len(self.history)
        # Finished runs whose wake no turn has taken in yet, each remembering whether
        # the user has already been shown it: ``{"ev": job_complete, "told": bool}``.
        self.pending_wakes: list[dict] = []
        # The last bulletin this conversation was not interrupted with.
        self.held_checkin: dict | None = None
        # The history entries written for steering the running turn was sent, held by
        # identity: a steer the run never read is moved to the end of the history,
        # where the turn that answers it starts, and matching its text instead could
        # move an older, identical user turn.
        self.live_steer: list[dict] = []

    # ── What it is ────────────────────────────────────────────────────────────

    @property
    def id(self) -> str:
        return self.record.id

    @property
    def title(self) -> str:
        return self.record.title or ""

    @property
    def history_full(self) -> list[dict]:
        return self.record.llm_history_full

    @property
    def display(self) -> list[dict]:
        return self.record.display_messages

    @display.setter
    def display(self, messages: list[dict]) -> None:
        self.record.display_messages = messages

    @property
    def pending_interaction(self) -> dict | None:
        return self.record.pending_interaction

    @pending_interaction.setter
    def pending_interaction(self, value: dict | None) -> None:
        self.record.pending_interaction = value

    def meta(self) -> SessionMeta:
        return self.record.meta()

    # ── Changing it ───────────────────────────────────────────────────────────

    @property
    def window_epoch(self) -> int:
        return self.record.window_epoch

    def window_rewritten(self) -> None:
        """The window was rewritten from the front: its old lengths no longer cut it."""
        self.record.window_epoch += 1

    @property
    def checkpoints(self) -> Checkpoints | None:
        return Checkpoints.of(self.id)

    def open_checkpoint(self, message_id: str, carry_context: dict | None) -> None:
        """Remember the conversation as it stands, for a rewind to the message *message_id* opens."""
        checkpoints = self.checkpoints
        if checkpoints is None or not message_id:
            return
        head, start = _window_split(self.history, self.history_full)
        checkpoints.open(
            message_id, full_len=len(self.history_full), history_len=len(self.history),
            window_epoch=self.window_epoch, window_head=head, window_from=start,
            carry_context=carry_context,
            todos=self.record.todos, todo_deps=self.record.todo_deps)

    def add_user_message(self, text: str, *, show: bool = False,
                         message_id: str | None = None, mode: str | None = None) -> None:
        """A turn's opening message: to the window and the record, and — when *show* —
        as a bubble, under the client's *message_id* and in the agent *mode* it was sent in,
        when it gave them. A wake or a check-in is addressed to the model, not to a
        reader; the bubble that announces it is the caller's to write."""
        self.history.append({"role": "user", "content": text})
        self.history_full.append({"role": "user", "content": text})
        if show:
            bubble = {"role": "user", "kind": "text", "text": text}
            if message_id:
                bubble.update(id=message_id, opensTurn=True)  # type: ignore[call-overload]
            if mode:
                bubble["mode"] = mode
            self.display.append(bubble)
        self.submitted_len = len(self.history)

    def rewind(self, checkpoint: dict) -> None:
        """Go back to just before the message *checkpoint* was opened for.

        The record is cut at its length then; the window too while nothing rewrote it
        from the front since, else it is put back as the checkpoint kept it. Everything
        owed to the turns that are gone goes with them.
        """
        full_len = int(checkpoint.get("full_len") or 0)
        history_len = int(checkpoint.get("history_len") or 0)
        del self.history_full[full_len:]
        if (checkpoint.get("window_epoch") == self.window_epoch
                and len(self.history) >= history_len):
            del self.history[history_len:]
        elif "window_from" in checkpoint:
            start = int(checkpoint.get("window_from") or 0)
            self.history = ([dict(m) for m in checkpoint.get("window_head") or []]
                            + [dict(m) for m in self.history_full[start:]])
            self.window_rewritten()
        else:
            # A checkpoint without its window: the next query's budget fits the record.
            self.history = reconcile_tool_pairs([dict(m) for m in self.history_full])
            self.window_rewritten()
        message_id = checkpoint.get("id")
        cut = next((i for i, m in enumerate(self.display) if m.get("id") == message_id),
                   None)
        if cut is not None:
            self.display = self.display[:cut]
        self.pending_interaction = None
        self.pending_wakes = []
        self.held_checkin = None
        self.live_steer = []
        self.record.todos = list(checkpoint.get("todos") or [])
        self.record.todo_deps = list(checkpoint.get("todo_deps") or [])
        self.record.carry_context = dict(checkpoint.get("carry_context") or {})
        self.submitted_len = len(self.history)

    def add_steer(self, text: str) -> None:
        """Steering typed into the running turn.

        Not added to ``history_full``: it comes back inside the turn's own messages
        when the answer lands, and recording it here too would double it.
        """
        entry = {"role": "user", "content": text}
        self.history.append(entry)
        self.live_steer.append(entry)
        self.display.append({"role": "user", "kind": "text", "text": text})

    def take_unread_steer(self, texts: list[str]) -> None:
        """Drop the live copies of the steering the finished turn never read (its own entries only).

        Its catch-up turn answers them at the end; left in place they would read as said twice.
        """
        stale, self.live_steer = self.live_steer, []
        wanted = set(texts)
        unread = [e for e in stale if e.get("content") in wanted]
        if unread:
            self.history = [m for m in self.history if not any(m is e for e in unread)]

    def note(self, text: str) -> None:
        """A line this layer writes into the transcript itself (a run finished, the
        process is stopping) — never sent by the client, so never in its copy."""
        self.display.append({"role": "system", "kind": "text", "text": text})

    def commit_answer(self, ev: dict, extras: dict) -> bool:
        """Write a finished turn into the conversation; True when its full transcript was kept.

        Only what the turn itself produced goes to the record, copied message by message.
        *extras* are the worker's private keys: transcript, boundary, submitted length, the
        agent's context mode, a deferred interaction.
        """
        full = extras.get("_full")
        context_mode = extras.get("_context_mode") or "full"
        submitted = extras.get("_submitted_len")
        if not isinstance(submitted, int):
            submitted = self.submitted_len
        if full is not None and context_mode == "full":
            added = turn_messages(full, submitted, start=extras.get("_turn_start"))
            # The user's message itself may come back with its attachments resolved;
            # everything before it must be as it was, or the turn compacted the window.
            kept = max(0, submitted - 1)
            if full[:kept] != self.history[:kept]:
                self.window_rewritten()
            self.history_full.extend(dict(m) for m in added)
            self.history = list(full)
            wrote_full = True
        else:
            # No transcript to place, or a mode that does not keep one: the answer
            # alone is the honest record of the turn.
            answer = {"role": "assistant", "content": ev.get("text", "")}
            self.history.append(answer)
            self.history_full.append(dict(answer))
            wrote_full = False
        if ev.get("text"):
            self.display.append({"role": "agent", "kind": "text", "text": ev["text"]})
        if extras.get("_deferred"):
            self.pending_interaction = extras["_deferred"]
        return wrote_full

    def take_interrupted_turn(self) -> bool:
        """Take back the steps of a turn the server died in, if its log was left.

        They join the history with their calls paired and an answer saying the turn was
        cut, so the model and the user both see what was done. True when there was one.
        """
        steps = take_live_turn(self.id)
        if steps and self.history and steps[0] == self.history[-1]:
            steps = steps[1:]  # the opening message was saved with the conversation
        if not steps:
            return False
        steps.append({"role": "assistant", "content": INTERRUPTED_TURN_ANSWER})
        before = len(self.history)
        self.history = reconcile_tool_pairs(self.history + steps)
        self.history_full.extend(dict(m) for m in self.history[before:])
        self.display.append({"role": "agent", "kind": "text", "text": INTERRUPTED_TURN_ANSWER})
        return True

    def to_record(self) -> FullSession:
        """The record to save: the window as it now stands, the title if it has none."""
        record = self.record
        record.llm_history = list(self.history)
        if not record.title:
            # From the first thing the user said.
            for msg in record.display_messages:
                if msg.get("role") == "user":
                    record.title = (msg.get("text") or msg.get("content", ""))[:60].strip()
                    break
        record.preview = record.title[:80]
        record.updated_at = datetime.now(timezone.utc).isoformat()
        return record


class Conversations:
    """Every conversation of this process, one object each.

    The one thing that loads and saves them. A conversation is loaded the first time
    it is asked for and kept: the next asker must get the same object, or there are two
    copies again.
    """

    def __init__(self, store: SessionStore | None = None) -> None:
        self.store = store or SessionStore()
        self._open: dict[str, Conversation] = {}

    def new(self, session_id: str | None = None) -> Conversation:
        """A conversation not on disk yet. It is saved once it has something in it:
        saving on creation left an empty "New session" behind every reconnect."""
        record = self.store.new_session()
        if session_id:
            record.id = session_id
        conversation = Conversation(record, saved=False)
        self._open[conversation.id] = conversation
        return conversation

    def get(self, session_id: str | None) -> Conversation | None:
        """The conversation *session_id*, or None if there is no such conversation."""
        if not session_id:
            return None
        conversation = self._open.get(session_id)
        if conversation is not None:
            return conversation
        try:
            record = self.store.load_session(session_id)
        except FileNotFoundError:
            return None
        except Exception:
            logger.warning("conversation %s could not be loaded", session_id,
                           exc_info=True)
            return None
        conversation = Conversation(record, saved=True)
        self._open[session_id] = conversation
        if conversation.take_interrupted_turn():
            self.save(conversation)
        return conversation

    def save(self, conversation: Conversation) -> bool:
        """Write *conversation* down. False, logged, when the store would not have it:
        a caller on the pump serves every conversation and must not be stopped by one."""
        try:
            self.store.save_session(conversation.to_record())
        except Exception:
            logger.warning("conversation %s would not save", conversation.id,
                           exc_info=True)
            return False
        conversation.saved = True
        return True

    def unsaved(self) -> list[SessionMeta]:
        """The conversations that exist only here yet, for a listing to show."""
        return [c.meta() for c in self._open.values() if not c.saved]

    def forget(self, session_id: str) -> None:
        """Drop a conversation from memory (and only from memory)."""
        self._open.pop(session_id, None)

    def delete(self, session_id: str) -> None:
        self.forget(session_id)
        self.store.delete_session(session_id)


def _window_split(window: list[dict], full: list[dict]) -> tuple[list[dict], int]:
    """(head, start) such that *window* is *head* + *full*[start:], with the shortest head.

    Before any compaction or trim the head is empty; after, it holds the summaries.
    """
    i, j = len(window), len(full)
    while i > 0 and j > 0 and window[i - 1] == full[j - 1]:
        i -= 1
        j -= 1
    return [dict(m) for m in window[:i]], j
