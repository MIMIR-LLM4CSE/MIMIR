"""The event bus: one pump for the process, the journal as the record.

The pump drains every worker, journals each event under its session's ``seq`` (assigned
here only), hands it to the pool, then fans it out to 0..N subscribers. What a slow
subscriber's queue drops is read back from the journal.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Iterable

from ....protocol.events import (
    CONCLUSIVE_EVENTS,
    DURABLE_EVENTS,
    REPLAY_ONLY_EVENTS,
    pop_answer_extras,
)
from ....session.journal import TranscriptLog, read_since

logger = logging.getLogger(__name__)

# How often the pump looks without being asked. A worker's outbox nudges it on every
# event (see ``nudge``), so this is not the latency of anything a turn produces: it is
# the housekeeping tick — telling parked workers whether anyone is attached — and the
# backstop for an event put before its worker was wired to nudge.
_PUMP_INTERVAL = 1.0

# How many events one subscriber may fall behind. Past this the oldest leave the queue:
# the journal still holds them, and ``recovered`` reads them back, so the pump never
# stalls for a client.
_SUBSCRIBER_MAX = 2000


class Subscription:
    """One attached client's view of the stream.

    Bounded on purpose. The queue is a delivery buffer, not a record: the record is the
    journal, and a client that cannot keep up must not make the server hold every event
    it has not read.
    """

    def __init__(self, bus: "EventBus", maxsize: int = _SUBSCRIBER_MAX) -> None:
        self._bus = bus
        # ``(event, extras)`` pairs. The extras are the session-layer payload the pump
        # takes off an answer: they must not reach the journal or the wire, but the
        # session that owns the turn still needs them to write its history — so they
        # travel beside the event rather than inside it.
        self.queue: asyncio.Queue[tuple[dict, dict]] = asyncio.Queue(maxsize=maxsize)
        # Per conversation, the seq at or below which this client has already rendered
        # everything (the replay covers it). Per conversation because ``seq`` is: one number for
        # the socket would gate out every shorter journal.
        self._rendered: dict[str, int] = {}
        # What an overflow took off the queue and is still to deliver: per conversation the
        # first and last ``seq``, and the extras, which the journal does not hold.
        self._lost: dict[str, tuple[int, int]] = {}
        self._lost_extras: dict[tuple[str, int], dict] = {}
        self.dropped: int = 0
        # Events the watermark filtered out. Counted and logged rather than silently
        # discarded: a gate set too high is invisible from the outside.
        self.filtered: int = 0

    def rendered_through(self, session_id: str, seq: int) -> None:
        """Note that *session_id* is rendered up to *seq* on this client.

        Monotonic per conversation: a gate only ever rises, so an event already handed
        to this connection is not sent again by a later replay of the same chat.
        """
        if not session_id:
            return
        self._rendered[session_id] = max(self._rendered.get(session_id, 0), int(seq))

    def wants(self, ev: dict) -> bool:
        seq = ev.get("seq")
        min_seq = self._rendered.get(ev.get("session_id") or "", 0)
        # Unstamped events are stream deltas: live-only, never replayed, so the
        # watermark has nothing to say about them. Note the asymmetry this creates and
        # why it is worth logging: `token` and `thinking` are never journaled, so they
        # bypass the gate entirely. A gate set too high therefore does not look like a
        # dead connection — it looks like a chat that streams text and reasoning
        # normally and never shows a tool call, a diff or an answer.
        if isinstance(seq, int) and seq <= min_seq:
            self.filtered += 1
            if self.filtered == 1 or self.filtered % 100 == 0:
                logger.warning("subscription: dropped %d event(s) at or below the "
                               "rendered watermark %d of session %s (latest: %s seq "
                               "%d)", self.filtered, min_seq, ev.get("session_id"),
                               ev.get("type"), seq)
            return False
        return True

    def offer(self, ev: dict, extras: dict | None = None) -> None:
        if not self.wants(ev):
            return
        if self.queue.full():
            # The oldest, so that what is lost comes before everything still queued.
            self._drop(*self.queue.get_nowait())
        self.queue.put_nowait((ev, extras or {}))

    def _drop(self, ev: dict, extras: dict) -> None:
        self.dropped += 1
        seq, owner = ev.get("seq"), ev.get("session_id") or ""
        if not isinstance(seq, int):
            return   # a streamed delta: no journal holds it
        self._lost[owner] = (self._lost.get(owner, (seq, seq))[0], seq)
        if extras:
            self._lost_extras[owner, seq] = extras

    def recovered(self) -> list[tuple[dict, dict]]:
        """What the queue dropped since the last call, read back from the journal.

        It precedes everything still queued. Prose whose deltas were dropped comes back
        as the aggregate a replay shows.
        """
        lost, self._lost = self._lost, {}
        extras, self._lost_extras = self._lost_extras, {}
        return [(ev, extras.get((owner, ev["seq"]), {}))
                for owner, (first, last) in lost.items()
                for ev in read_since(owner, first - 1)[0] if ev["seq"] <= last]

    def forget(self, session_id: str) -> None:
        """Leave undelivered everything of *session_id* still held for this client."""
        self._lost.pop(session_id, None)
        for _ in range(self.queue.qsize()):
            item = self.queue.get_nowait()
            if item[0].get("session_id") != session_id:
                self.queue.put_nowait(item)

    def close(self) -> None:
        self._bus.unsubscribe(self)


class EventBus:
    """Drains every worker, journals what they emit, and fans it out.

    Owned by the pool, started by the server, and alive for the process — which is the
    point: it must keep recording when no connection exists.
    """

    def __init__(self, pool, *, commit: Callable[[dict, dict], dict] | None = None,
                 durable: Callable[[dict], bool] | None = None,
                 steered: Callable[[str | None, str], None] | None = None,
                 interval: float = _PUMP_INTERVAL) -> None:
        self._pool = pool
        # What the pump hands an event to before any socket sees it: the answer to the
        # conversation it ends, a finished run's wake to the conversation that launched
        # it, the loop's receipt for a steer to the runs it named. Before the fan-out,
        # and whether or not anyone is attached: a subscriber is a view, and what a turn
        # produces has to be acted on with nobody looking.
        self._commit = commit
        self._durable = durable
        self._steered = steered
        self._interval = interval
        self._logs: dict[str, TranscriptLog] = {}
        self._subs: list[Subscription] = []
        # When each session last *concluded* — delivered a final answer, or ended in an
        # error. Not "when it was last heard from": an idle-shutdown predicate built on
        # the absence of noise would stop a server whose turn merely paused, so the
        # criterion is positive. Cleared the moment the session produces again, which is
        # what restarts the clock rather than letting a stale conclusion stand.
        self._concluded: dict[str, float] = {}
        # When the last client left, or None while one is here. Pushed onto every
        # worker each tick, because the thread that needs to know — the one parked on
        # an approval — must not read loop state to find out.
        self._unattended_since: float | None = time.monotonic()
        # Whether a client has ever been here. "Its last client left" presupposes one:
        # a server started by hand and not yet connected to has lost nothing, and must
        # not stop itself out from under the window that is about to attach.
        self.ever_attached = False
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        # Counters, so the chain can be asked what it did rather than inferred from
        # what the chat shows. The pump is the only consumer of every worker's queue, so
        # "the chat went quiet" has several causes that look identical from outside: the
        # pump never started, it started and died, it is draining but a watermark is
        # swallowing the result, or the agent emitted nothing. These tell them apart in
        # one answer.
        self.ticks = 0
        self.journaled = 0
        self.fanned_out = 0
        self.pump_errors = 0
        self.last_error: str = ""

    # ── Subscribers ───────────────────────────────────────────────────────────

    def subscribe(self) -> Subscription:
        sub = Subscription(self)
        self._subs.append(sub)
        self.ever_attached = True
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        try:
            self._subs.remove(sub)
        except ValueError:
            pass

    def attached(self, *, excluding: Subscription | None = None) -> int:
        """How many clients are listening. Zero is the detached case.

        *excluding* leaves one subscription out, for the question a window asks about
        its own departure: it is itself an attachment, so counting it answers "yes,
        somebody is watching — you".
        """
        if excluding is None:
            return len(self._subs)
        return sum(1 for sub in self._subs if sub is not excluding)

    def unattended_for(self) -> float | None:
        """Seconds since the last client left, or None while one is here.

        None is "somebody is watching". A number is how long nobody has been — which
        is what decides whether a server nobody asked to keep has any reason to live.
        """
        since = self._unattended_since
        return None if since is None else max(0.0, time.monotonic() - since)

    def diagnostics(self) -> list[dict]:
        """What each link of the chain has actually done, as {label, detail} rows.

        For the one question that is hard to answer from the outside: the chat has gone
        quiet, and the pump never starting, the pump dying, a watermark swallowing
        everything and the agent emitting nothing all look the same from a chat window.
        """
        running = self._task is not None and not self._task.done()
        rows = [
            {"label": "pump", "detail":
                f"{'running' if running else 'NOT RUNNING'} — {self.ticks} tick(s)"},
            {"label": "journaled", "detail": f"{self.journaled} event(s) stamped"},
            {"label": "fanned out", "detail": f"{self.fanned_out} delivery attempt(s)"},
            {"label": "subscriptions", "detail": str(len(self._subs))},
            {"label": "unattended for",
             "detail": "attached" if self._unattended_since is None
                       else f"{time.monotonic() - self._unattended_since:.0f}s"},
        ]
        if self.pump_errors:
            rows.append({"label": "pump errors",
                         "detail": f"{self.pump_errors} — last: {self.last_error}"})
        for index, sub in enumerate(self._subs, start=1):
            rows.append({"label": f"subscription {index}", "detail":
                         f"watermarks {sub._rendered or '{}'}, "
                         f"{sub.filtered} filtered, "
                         f"{sub.dropped} dropped, {sub.queue.qsize()} queued"})
        for session_id, log in self._logs.items():
            rows.append({"label": f"journal {session_id[:8]}",
                         "detail": f"seq {log.seq}"})
        return rows

    # ── What counts as finished ───────────────────────────────────────────────

    def concluded_at(self, session_id: str) -> float | None:
        """When this session last delivered a final answer, or None (every other state is working)."""
        return self._concluded.get(session_id)

    # ── The journal ───────────────────────────────────────────────────────────

    def _log_for(self, session_id: str) -> TranscriptLog:
        """This session's writer, kept so its ``seq`` is not re-read from disk per event.

        ``TranscriptLog.bind`` scans the file for the highest ``seq`` already written,
        which is right once per session and ruinous per event.
        """
        log = self._logs.get(session_id)
        if log is None:
            log = TranscriptLog()
            log.bind(session_id)
            self._logs[session_id] = log
        return log

    def record_client_event(self, session_id: str, ev: dict) -> dict:
        """Journal something the *client* said (a query, a steer) under the same seq run.

        The journal has one writer per session; a second one interleaves the numbering
        and breaks every watermark derived from it. So a line the session layer wants
        recorded comes through here rather than being appended directly.
        """
        if not session_id:
            return ev
        try:
            return self._log_for(session_id).append_and_stamp(ev)
        except Exception:
            logger.warning("bus: could not journal a client event for %s", session_id,
                           exc_info=True)
            return ev

    def last_seq(self, session_id: str) -> int:
        """The highest ``seq`` written for this session."""
        if not session_id:
            return 0
        try:
            return self._log_for(session_id).seq
        except Exception:
            logger.debug("last_seq: a best-effort step failed and was skipped", exc_info=True)
            return 0

    # ── The pump ──────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.get_running_loop().create_task(self._pump_loop())

    async def aclose(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    def nudge(self) -> None:
        """Ask the pump to look now rather than at the next tick. On the loop only — a
        worker thread goes through ``call_soon_threadsafe`` (see ``_Outbox``)."""
        try:
            self._wake.set()
        except Exception:
            logger.debug("nudge: a best-effort step failed and was skipped", exc_info=True)

    async def _pump_loop(self) -> None:
        while True:
            # Cleared before the tick, not after the wait: a nudge that arrives while
            # this tick runs is then the next wake-up rather than a lost one.
            self._wake.clear()
            try:
                self.pump_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A pump that dies stops recording every session at once, which is the
                # one failure this module exists to prevent. Log and keep going.
                self.pump_errors += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("bus: pump tick failed", exc_info=True)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise

    def _publish_attachment(self) -> None:
        """Push to every worker, each tick, how long the process has been without a client."""
        if self._subs:
            self._unattended_since = None
        elif self._unattended_since is None:
            self._unattended_since = time.monotonic()
        try:
            workers = list(self._pool.items())
        except Exception:
            logger.debug("_publish_attachment: a best-effort step failed and was skipped", exc_info=True)
            return
        for _sid, worker in workers:
            try:
                worker.human.unattended_since = self._unattended_since
            except Exception:
                logger.debug("_publish_attachment: a best-effort step failed and was skipped", exc_info=True)

    def pump_once(self) -> int:
        """Drain, journal and fan out one round. Returns how many events moved.

        Separate from the loop so a test can run exactly one tick, and so the shutdown
        path can flush what is still queued before the process goes.
        """
        self.ticks += 1
        self._publish_attachment()
        moved = 0
        for ev in self._collect():
            owner = ev.get("session_id") or ""
            extras = pop_answer_extras(ev)
            if owner:
                try:
                    ev = self._log_for(owner).append_and_stamp(ev)
                except Exception:
                    logger.warning("bus: could not journal an event for %s", owner,
                                   exc_info=True)
            etype = ev.get("type")
            if owner:
                if etype in CONCLUSIVE_EVENTS:
                    self._concluded[owner] = time.time()
                else:
                    # It is producing again, so whatever it concluded before is history.
                    self._concluded.pop(owner, None)
            # After the journal, so what the pool acts on is the stamped event, and
            # before the fan-out, so what a socket renders is already written: the
            # conversation holds the answer, the run's turn has started. What the pool
            # did travels to the sockets in the extras.
            self._hand_over(ev, extras)
            if isinstance(ev.get("seq"), int):
                self.journaled += 1
            if etype in REPLAY_ONLY_EVENTS:
                continue   # journaled above; the live client had the deltas
            for sub in list(self._subs):
                sub.offer(ev, extras)
                self.fanned_out += 1
            moved += 1
        return moved

    def _hand_over(self, ev: dict, extras: dict) -> None:
        """Let the pool act on *ev*, putting what it did in *extras*. Never raises: one
        conversation that cannot be written must not stop the tick draining the rest."""
        etype = ev.get("type")
        try:
            if etype == "answer" and self._commit is not None:
                extras["_committed"] = self._commit(ev, extras)
            elif etype in DURABLE_EVENTS and self._durable is not None:
                extras["_started"] = bool(self._durable(ev))
            elif etype == "steer_injected" and self._steered is not None:
                self._steered(ev.get("session_id"), str(ev.get("text") or ""))
        except Exception:
            logger.warning("bus: handling %s for %s failed", etype, ev.get("session_id"),
                           exc_info=True)

    def _collect(self) -> Iterable[dict]:
        """Every pending event, across every live worker.

        Per-conversation order comes free — each worker owns its own FIFO — and the
        interleaving between conversations is harmless because every event carries the
        session it was produced for.
        """
        events: list[dict] = []
        try:
            workers = list(self._pool.items())
        except Exception:
            logger.debug("_collect: a best-effort step failed and was skipped", exc_info=True)
            return events
        for _sid, worker in workers:
            try:
                events.extend(worker.drain())
            except Exception:
                logger.warning("bus: could not drain a worker", exc_info=True)
        return events
