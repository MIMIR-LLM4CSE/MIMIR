"""Coming back to a run that kept going: every event once, in order, with no gap.

The subscription opens before the handshake, the journal replays from the watermark,
then the gate rises to the replay's end, collapsing events seen twice.
"""
import json
import tempfile
import unittest
from unittest import mock

import os

from mimir.shared.processes import proc_starttime
from mimir.client.session import jobs_on_disk
from mimir.client.ui.ws.worker.worker import AgentWorker
from mimir.tests.support.pools import FakePool
from mimir.tests.support.connections import bare_session
from mimir.tests.support.state import pin_state_dir


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))


def _bare_worker(session_id: str = "s1") -> AgentWorker:
    w = AgentWorker("test-model", start=False)
    w.session_id = session_id
    return w


class _ReplayCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        pin_state_dir(self, self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

        self.worker = _bare_worker("s1")
        self.pool = FakePool(self.worker, active="s1")
        self.sess = bare_session(self.pool, ws=_FakeWS())

    def _produce(self, *texts: str) -> None:
        """Let the agent emit, with nobody attached, and the pump record it."""
        for text in texts:
            self.worker.out_q.put({"type": "output", "text": text})
        self.pool.bus.pump_once()

    def _attach(self) -> None:
        self.sess.view.sub = self.pool.bus.subscribe()

    def _frames(self) -> list[dict]:
        return [m for m in self.sess.ws.sent if m.get("type") == "replay"]

    def _replayed(self) -> list[str]:
        return [e["text"] for f in self._frames() for e in f["events"]]


class WatermarkTests(_ReplayCase):
    async def test_everything_is_replayed_to_a_client_that_has_seen_nothing(self):
        self._produce("a", "b", "c")
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self._replayed(), ["a", "b", "c"])
        self.assertEqual(self._frames()[-1]["through_seq"], 3)

    async def test_only_what_came_after_the_watermark_is_replayed(self):
        self._produce("a", "b", "c", "d")
        self.sess.view.rendered_seq = 2
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self._replayed(), ["c", "d"])

    async def test_a_client_that_has_seen_everything_is_sent_nothing(self):
        self._produce("a", "b")
        self.sess.view.rendered_seq = 2
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self._frames(), [])

    async def test_a_session_with_no_journal_replays_nothing(self):
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self._frames(), [])

    async def test_the_gate_moves_even_when_there_is_nothing_to_replay(self):
        # Otherwise a live event this connection was already handed is sent twice.
        self._produce("a", "b")
        self.sess.view.rendered_seq = 2
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self.sess.view.sub._rendered.get("s1", 0), 2)


class NoDuplicateNoGapTests(_ReplayCase):
    async def test_the_gate_lands_where_the_replay_ended(self):
        self._produce("a", "b", "c")
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self.sess.view.sub._rendered.get("s1", 0), 3)

    async def test_an_already_replayed_event_is_not_delivered_live_as_well(self):
        # The overlap: the subscription was open while the journal was being read, so
        # it holds the same events the replay just sent.
        self._attach()
        self._produce("a", "b")           # queued on the subscription AND journaled
        await self.sess.send_replay()
        delivered = []
        while not self.sess.view.sub.queue.empty():
            ev, _extras = self.sess.view.sub.queue.get_nowait()
            if self.sess.view.sub.wants(ev):
                delivered.append(ev["text"])
        self.assertEqual(self._replayed(), ["a", "b"])
        self.assertEqual(delivered, [], "an event was both replayed and delivered live")

    async def test_an_event_produced_after_the_replay_still_arrives_live(self):
        self._produce("a")
        self._attach()
        await self.sess.send_replay()
        self._produce("b")
        live = [ev["text"] for ev, _x in
                [self.sess.view.sub.queue.get_nowait()
                 for _ in range(self.sess.view.sub.queue.qsize())]
                if self.sess.view.sub.wants(ev)]
        self.assertEqual(live, ["b"])

    async def test_nothing_produced_between_subscribing_and_reading_is_lost(self):
        # The gap the ordering rules out: subscribe first, so output in this window is
        # held by the subscription even though the journal read has not happened yet.
        self._attach()
        self._produce("during")
        await self.sess.send_replay()
        self.assertIn("during", self._replayed())


class TheTurnIsGoneTests(_ReplayCase):
    """A server that stopped mid-turn leaves a journal with no ending."""

    def _idle(self) -> list[dict]:
        return [m for m in self.sess.ws.sent if m.get("type") == "turn_idle"]

    def _call(self, call_id: str = "c1") -> None:
        self.worker.out_q.put({"type": "tool_call", "id": call_id, "name": "bash",
                               "divertible": True})
        self.pool.bus.pump_once()

    async def test_the_client_is_told_after_the_replay(self):
        self._call()
        self._attach()
        await self.sess.send_replay()
        self.assertEqual([m["type"] for m in self.sess.ws.sent], ["replay", "turn_idle"])

    async def test_a_card_still_owed_an_answer_comes_back_after_it(self):
        self._call()
        self._attach()
        self.sess.view.conv.pending_interaction = {"prompt": {"type": "approval", "id": "a1"}}
        await self.sess.send_replay()
        self.assertEqual([m["type"] for m in self.sess.ws.sent],
                         ["replay", "turn_idle", "approval"])

    async def test_a_turn_still_at_work_is_left_alone(self):
        self._call()
        self._attach()
        with mock.patch.object(self.worker, "has_work_pending", return_value=True):
            await self.sess.send_replay()
        self.assertEqual(self._idle(), [])

    async def test_a_stop_or_an_answer_that_reaches_nothing_says_so(self):
        for msg in ({"type": "command", "text": "/cancel"},
                    {"type": "approval_response", "id": "gone", "choice": "y",
                     "session_id": "s1"}):
            self.sess.ws.sent.clear()
            await self.sess.handle(json.dumps(msg))
            self.assertEqual(len(self._idle()), 1, msg["type"])

    async def test_a_running_call_can_be_moved_after_a_reconnect(self):
        self._call("done")
        self.worker.out_q.put({"type": "tool_result", "id": "done", "ok": True})
        self._call("c2")
        with mock.patch.object(self.pool, "is_busy", return_value=True):
            self.sess.screen.restore_live_rows()
        self.assertEqual(self.sess.view.rows_for("s1"), {"c2": "bash"})
        self.sess.screen.restore_live_rows()
        self.assertEqual(self.sess.view.rows_for("s1"), {})


class FramingTests(_ReplayCase):
    async def test_a_long_run_is_sent_in_several_frames(self):
        with mock.patch("mimir.client.ui.ws.connection.connection._REPLAY_CHUNK", 2):
            self._produce("a", "b", "c", "d", "e")
            self._attach()
            await self.sess.send_replay()
        frames = self._frames()
        self.assertEqual([len(f["events"]) for f in frames], [2, 2, 1])
        self.assertEqual([f["more"] for f in frames], [True, True, False])
        self.assertEqual([f["through_seq"] for f in frames], [2, 4, 5])
        self.assertEqual(self._replayed(), ["a", "b", "c", "d", "e"])

    async def test_a_capped_replay_keeps_the_end_and_says_it_truncated(self):
        # What a returning user needs is the end of the run; an unbounded replay into
        # the webview's reducer is how a twelve-hour absence wedges the panel.
        with mock.patch("mimir.client.ui.ws.connection.connection._REPLAY_MAX_EVENTS", 3):
            self._produce("a", "b", "c", "d", "e")
            self._attach()
            await self.sess.send_replay()
        self.assertEqual(self._replayed(), ["c", "d", "e"])
        self.assertTrue(self._frames()[0]["truncated"])

    async def test_every_frame_names_its_session(self):
        self._produce("a")
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self._frames()[0]["session_id"], "s1")

    async def test_a_socket_that_dies_mid_replay_leaves_the_gate_alone(self):
        # The gate must not advance past what the client actually received, or the rest
        # is lost to both the replay and the live stream.
        self._produce("a", "b")
        self._attach()

        async def _boom(_payload):
            raise ConnectionResetError("gone")

        self.sess.ws.send = _boom
        await self.sess.send_replay()        # must not raise
        self.assertEqual(self.sess.view.sub._rendered.get("s1", 0), 0)


class TheGateCannotSilenceAStreamTests(_ReplayCase):
    """A watermark above the journal never swallows the conversation: neither a new
    conversation's inherited mark nor a stored mark outliving its log.
    """

    async def test_a_watermark_above_the_journal_is_not_honoured(self):
        self._produce("a")                      # the journal holds seq 1
        self.sess.view.rendered_seq = 9000          # inherited from somewhere else
        self._attach()
        await self.sess.send_replay()
        self.assertLessEqual(self.sess.view.sub._rendered.get("s1", 0), 1)

    async def test_the_stream_still_arrives_after_such_a_watermark(self):
        self.sess.view.rendered_seq = 9000
        self._attach()
        await self.sess.send_replay()
        self._produce("the tool row", "the answer")
        delivered = []
        while not self.sess.view.sub.queue.empty():
            ev, _x = self.sess.view.sub.queue.get_nowait()
            if self.sess.view.sub.wants(ev):
                delivered.append(ev["text"])
        self.assertEqual(delivered, ["the tool row", "the answer"],
                         "the gate silenced the conversation")

    async def test_a_filtered_event_is_counted_rather_than_vanishing(self):
        self._produce("a", "b")
        self._attach()
        self.sess.view.sub.rendered_through("s1", 5)
        self.assertFalse(self.sess.view.sub.wants(
            {"type": "answer", "seq": 2, "session_id": "s1"}))
        self.assertEqual(self.sess.view.sub.filtered, 1)

    async def test_a_stream_delta_bypasses_the_gate(self):
        # Which is exactly why the failure looks like a half-working chat.
        self._attach()
        self.sess.view.sub.rendered_through("s1", 9000)
        self.assertTrue(self.sess.view.sub.wants(
            {"type": "token", "text": "tok", "session_id": "s1"}))
        self.assertFalse(self.sess.view.sub.wants(
            {"type": "tool_call", "seq": 1, "session_id": "s1"}))


class OneGatePerConversationTests(_ReplayCase):
    """``seq`` is counted per conversation, so the watermark is too."""

    async def test_a_second_conversation_is_not_gated_by_the_first(self):
        self._produce("a", "b", "c")          # s1's journal reaches seq 3
        self.sess.view.rendered_seq = 3
        self._attach()
        await self.sess.send_replay()
        self.assertEqual(self.sess.view.sub._rendered.get("s1", 0), 3)

        # A conversation this client has rendered nothing of. Its own journal starts
        # again at 1, which is under the gate the first chat raised.
        fresh = [{"type": "tool_call", "seq": 1, "session_id": "s2"},
                 {"type": "tool_result", "seq": 2, "session_id": "s2"},
                 {"type": "answer", "seq": 3, "session_id": "s2"}]
        self.assertTrue(all(self.sess.view.sub.wants(ev) for ev in fresh),
                        "the gate of one conversation silenced another")
        self.assertEqual(self.sess.view.sub._rendered.get("s2", 0), 0)

    async def test_the_gate_of_one_conversation_still_holds_for_its_own(self):
        self._produce("a", "b", "c")
        self.sess.view.rendered_seq = 3
        self._attach()
        await self.sess.send_replay()
        self.assertFalse(self.sess.view.sub.wants(
            {"type": "answer", "seq": 2, "session_id": "s1"}))


class ANewConversationRendersNothingYetTests(unittest.IsolatedAsyncioTestCase):
    """A new conversation starts with no watermark of its own."""

    def setUp(self) -> None:
        self.sess = bare_session(FakePool(_bare_worker("s1"), active="s1"))
        self.sess.view.rendered_seq = 1234          # the conversation being left
        self.sess.screen.publish_title = lambda *a, **k: None
        self.sess.screen.send_sessions_list = _noop
        self.sess.screen.emit_context_usage = _noop
        self.sess._push_todos = lambda *a, **k: None

    async def test_creating_one_clears_the_watermark(self):
        await self.sess.conversations.create_new_session()
        self.assertEqual(self.sess.view.rendered_seq, 0,
                         "a new conversation inherited another's rendered watermark")


async def _noop(*_args, **_kwargs):
    return None


class WhatIsNotReplayedTests(_ReplayCase):
    async def test_streamed_deltas_are_absent_but_their_aggregate_is_not(self):
        self.worker.out_q.put({"type": "token", "text": "tok"})
        self.worker.out_q.put({"type": "thinking_end", "tokens": 12})
        self.worker.out_q.put({"type": "answer", "text": "done"})
        self.pool.bus.pump_once()
        self._attach()
        await self.sess.send_replay()
        kinds = [e["type"] for f in self._frames() for e in f["events"]]
        self.assertEqual(kinds, ["thinking_end", "answer"])


class EndedJobsAreReportedOnAttachTests(unittest.IsolatedAsyncioTestCase):
    """Coming back is enough — nobody has to ask where the build got to.

    The run survived; the promise to report it did not. A connection arriving scans the
    descriptors and hands what ended to the ordinary wake routing, so a run reported
    late is indistinguishable from one reported on time.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        pin_state_dir(self, self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

        self.handled: list[dict] = []
        pool = FakePool(_bare_worker("s1"), active="s1")
        self.sess = bare_session(pool)

        def _consume(ev):
            self.handled.append(ev)
            return False

        pool.wakes.consume = _consume

    def _baseline(self, session_id: str) -> None:
        """This session has been looked at before — the ordinary state.

        Only the very first scan establishes a baseline rather than reporting, and that
        case has its own tests below.
        """
        # Beside the session's other sidecars, not inside ``jobs/``: that directory is
        # read as a list of job handles, and a stray file there reads as a live run.
        path = os.path.join(self._tmp.name, "sessions", session_id)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, ".wake_baseline"), "w") as fh:
            fh.write("0")

    def _ended_job(self, session_id: str, job_key: str, exit_code: int) -> None:
        job_dir = os.path.join(self._tmp.name, "sessions", session_id, "jobs", job_key)
        os.makedirs(job_dir, exist_ok=True)
        with open(os.path.join(job_dir, "meta.json"), "w") as fh:
            json.dump({"job_key": job_key, "command": "make -j8", "pid": 1,
                       "pid_starttime": 1}, fh)
        with open(os.path.join(job_dir, "exit_code"), "w") as fh:
            fh.write(str(exit_code))
        self._baseline(session_id)

    def _live_job(self, session_id: str, job_key: str) -> None:
        job_dir = os.path.join(self._tmp.name, "sessions", session_id, "jobs", job_key)
        os.makedirs(job_dir)
        with open(os.path.join(job_dir, "meta.json"), "w") as fh:
            json.dump({"job_key": job_key, "command": "sleep 9999",
                       "pid": os.getpid(),
                       "pid_starttime": proc_starttime(os.getpid())}, fh)

    async def test_a_run_that_ended_while_away_is_handed_to_the_wake_routing(self):
        self._ended_job("s1", "j1", 0)
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(len(self.handled), 1)
        ev = self.handled[0]
        self.assertEqual(ev["type"], "job_complete")
        self.assertEqual(ev["state"], "done")
        self.assertEqual(ev["session_id"], "s1")

    async def test_a_run_of_another_conversation_is_reported_to_that_conversation(self):
        # A two-hour build outlives the conversation on screen, and its result belongs
        # to the one that asked for it.
        self._ended_job("s2", "theirs", 0)
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled[0]["session_id"], "s2")

    async def test_a_run_still_going_is_left_to_the_worker_that_will_watch_it(self):
        self._live_job("s1", "j1")
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled, [])

    async def test_a_second_connection_reports_it_again_until_it_is_taken_in(self):
        # The routing is stubbed here, so nothing has folded this wake into a turn. A
        # second connection must therefore hand it over again: settling a run on the
        # strength of having *announced* it is how a conversation ends up waiting for
        # ever on a job that finished while its window was shut.
        self._ended_job("s1", "j1", 0)
        await self.sess.detach.report_ended_jobs()
        self.handled.clear()
        await self.sess.detach.report_ended_jobs()
        self.assertEqual([ev["job_key"] for ev in self.handled], ["j1"])

    async def test_a_run_whose_wake_reached_a_turn_is_not_reported_again(self):
        self._ended_job("s1", "j1", 0)
        await self.sess.detach.report_ended_jobs()
        # What a consumer does once the turn carrying the wake is submitted.
        jobs_on_disk.mark_wakes_reported(self.handled)
        self.handled.clear()
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled, [])

    async def test_a_late_report_is_shaped_like_an_on_time_one(self):
        # The wake text names the job's kind, which only the descriptor knows. A run
        # reported late with that missing reads as a different job to the model.
        self._ended_job("s1", "j1", 0)
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled[0]["server"], "bash")
        self.assertEqual(self.handled[0]["kind"], "shell-command")

    async def test_a_crash_keeps_its_exit_code_in_the_summary(self):
        self._ended_job("s1", "j1", 3)
        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled[0]["state"], "crashed")
        self.assertEqual(self.handled[0]["summary"]["exit_code"], 3)

    async def test_the_first_look_at_a_session_reports_nothing(self):
        # An existing workspace has every build it ever ran on disk with no marker —
        # job directories are never swept. Reporting that history would wake a
        # conversation per historical build on the first attach after upgrading.
        for i in range(4):
            job_dir = os.path.join(self._tmp.name, "sessions", "s1", "jobs", f"old-{i}")
            os.makedirs(job_dir)
            with open(os.path.join(job_dir, "meta.json"), "w") as fh:
                json.dump({"job_key": f"old-{i}", "command": "make", "pid": 1,
                           "pid_starttime": 1}, fh)
            with open(os.path.join(job_dir, "exit_code"), "w") as fh:
                fh.write("0")

        await self.sess.detach.report_ended_jobs()
        self.assertEqual(self.handled, [])
        self.assertTrue(jobs_on_disk.has_baseline("s1"))

    async def test_a_job_that_ends_after_the_first_look_is_reported(self):
        await self.sess.detach.report_ended_jobs()      # establishes the baseline
        self._ended_job("s1", "j1", 0)
        await self.sess.detach.report_ended_jobs()
        self.assertEqual([e["job_key"] for e in self.handled], ["j1"])

    async def test_an_unreadable_state_dir_is_not_fatal(self):
        with mock.patch.object(jobs_on_disk, "scan_all_sessions",
                               side_effect=OSError("gone")):
            await self.sess.detach.report_ended_jobs()   # must not raise
        self.assertEqual(self.handled, [])


class TheStoredWatermarkTests(unittest.IsolatedAsyncioTestCase):
    """The client's statement of what it has rendered, kept across connections."""

    def setUp(self) -> None:
        self.sess = bare_session(FakePool(_bare_worker("s1"), active="s1"))
        self.sess.screen.save = lambda: None

    async def test_the_transcript_carries_the_watermark_forward(self):
        await self.sess.turns.on_transcript(
            {"session_id": "s1", "messages": [{"role": "user", "text": "hi"}],
             "through_seq": 7})
        self.assertEqual(self.sess.view.rendered_seq, 7)

    async def test_the_watermark_only_ever_moves_forward(self):
        # A webview that reopened on less than we hold must not shorten it either.
        self.sess.view.rendered_seq = 9
        await self.sess.turns.on_transcript(
            {"session_id": "s1", "messages": [{"role": "user", "text": "hi"}],
             "through_seq": 3})
        self.assertEqual(self.sess.view.rendered_seq, 9)

    async def test_a_transcript_without_a_watermark_is_still_accepted(self):
        # An older client sends none; the watermark simply does not advance, and the
        # next attach replays more than it needed to.
        await self.sess.turns.on_transcript(
            {"session_id": "s1", "messages": [{"role": "user", "text": "hi"}]})
        self.assertEqual(self.sess.view.rendered_seq, 0)
        self.assertEqual(len(self.sess.view.conv.display), 1)


if __name__ == "__main__":
    unittest.main()
