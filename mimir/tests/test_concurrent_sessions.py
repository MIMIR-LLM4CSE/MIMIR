"""Several conversations working at once, and answers reaching the right one.

A card says which conversation raised it, its answer carries that back, and an
unattributed answer is dropped. Stub workers and a stub pool.
"""
from __future__ import annotations

import json
import tempfile
import unittest

from mimir.client.session.conversation import Conversations
from mimir.client.session.store import SessionStore
from mimir.client.ui.ws.pool.bus import EventBus
from mimir.client.ui.ws.connection.connection import Connection
from mimir.client.ui.ws.worker.worker import AgentWorker
from mimir.tests.support.connections import bare_session
from mimir.tests.support.state import pin_state_dir


def _watch(*, done: bool = False):
    """A watcher as ``watched_job_keys`` reads one: a task it can ask if it is finished."""
    class _Task:
        @staticmethod
        def done() -> bool:
            return done
    class _Watch:
        task = _Task()
    return _Watch()


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))


def _worker(session_id: str, title: str = "") -> AgentWorker:
    w = AgentWorker("test-model", start=False)
    w.session_id = session_id
    w.session_title = title
    w.answered: list = []
    w.human.resolve_approval = (
        lambda choice, files=None, req_id="": w.answered.append(("approval", choice))
    )
    w.human.resolve_question = (
        lambda answers, req_id="": w.answered.append(("question", answers))
    )
    return w


class _ManyPool:
    """A pool holding several real-ish workers, keyed by conversation."""

    def __init__(self, workers: dict) -> None:
        self._workers = dict(workers)
        self.active_session_id = None
        self.model = "test-model"
        self.cap = 3
        # The real bus over this stand-in: what carries a worker's output to a session
        # is the seam under test, so faking it would test the call and not the seam.
        self.bus = EventBus(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.conversations = Conversations(SessionStore(self._tmp.name))

    def get(self, session_id):
        return self._workers.get(session_id or "")

    def worker_or_detached(self, session_id):
        return self._workers.get(session_id or "") or next(iter(self._workers.values()))

    def items(self):
        return iter(list(self._workers.items()))

    def is_busy(self, session_id):
        w = self._workers.get(session_id or "")
        return w is not None and w.query_session_id is not None

    def is_parked(self, session_id):
        w = self._workers.get(session_id or "")
        return w is not None and w.human._pending_prompt is not None

    def queued_position(self, session_id):
        return None

    def set_active(self, session_id):
        self.active_session_id = session_id


def _session(pool: _ManyPool, active: str) -> Connection:
    sess = bare_session(pool, active=active, ws=_FakeWS())
    pool.set_active(active)
    return sess


class TwoConversationsParkedAtOnceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.a = _worker("s1", "Install the toolchain")
        self.b = _worker("s2", "Port the solver")
        self.pool = _ManyPool({"s1": self.a, "s2": self.b})
        self.sess = _session(self.pool, active="s1")

    def _park(self, worker: AgentWorker, card_id: str) -> dict:
        worker.query_session_id = worker.session_id
        worker.human.emit_prompt({"type": "approval", "id": card_id, "tool": "bash_run"})
        return worker.out_q.get_nowait()

    def test_each_card_names_the_conversation_that_raised_it(self) -> None:
        first = self._park(self.a, "card-a")
        second = self._park(self.b, "card-b")
        self.assertEqual(first["session_id"], "s1")
        self.assertEqual(first["session_title"], "Install the toolchain")
        self.assertEqual(second["session_id"], "s2")
        self.assertEqual(second["session_title"], "Port the solver")

    async def test_an_answer_reaches_only_the_conversation_that_asked(self) -> None:
        self._park(self.a, "card-a")
        self._park(self.b, "card-b")
        await self.sess.cards.on_approval_response(
            {"id": "card-b", "choice": "y", "session_id": "s2"})
        self.assertEqual(self.b.answered, [("approval", "y")])
        self.assertEqual(self.a.answered, [], "answered a question another conversation asked")

    async def test_an_answer_naming_no_conversation_is_dropped(self) -> None:
        """Never defaulted to whoever is on screen: that is exactly the mistake the
        attribution exists to prevent, and it attaches the user's approval to a call
        they never saw."""
        self._park(self.a, "card-a")
        await self.sess.cards.on_approval_response({"id": "card-a", "choice": "y"})
        self.assertEqual(self.a.answered, [])

    async def test_an_answer_for_an_unknown_conversation_is_dropped(self) -> None:
        self._park(self.a, "card-a")
        await self.sess.cards.on_approval_response(
            {"id": "card-a", "choice": "y", "session_id": "never-existed"})
        self.assertEqual(self.a.answered, [])

    async def test_a_question_answer_routes_the_same_way(self) -> None:
        self.b.query_session_id = "s2"
        self.b.human.emit_prompt({"type": "user_question", "id": "q1", "questions": []},
                            questions=[])
        await self.sess.cards.on_user_question_response(
            {"id": "q1", "answers": [{"selected": ["yes"]}], "session_id": "s2"})
        self.assertEqual(self.b.answered, [("question", [{"selected": ["yes"]}])])
        self.assertEqual(self.a.answered, [])

    async def test_every_parked_card_comes_back_on_reconnect(self) -> None:
        """One left out is a conversation parked for ever: the wait has no timeout."""
        self._park(self.a, "card-a")
        self._park(self.b, "card-b")
        self.a.out_q.get_nowait() if not self.a.out_q.empty() else None
        await self.sess.cards.resend_parked_prompt()
        ids = {m["id"] for m in self.sess.ws.sent}
        self.assertEqual(ids, {"card-a", "card-b"})


class WhatIsRunningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.a = _worker("s1")
        self.b = _worker("s2")
        self.pool = _ManyPool({"s1": self.a, "s2": self.b})
        self.sess = _session(self.pool, active="s1")

    def test_busy_is_asked_of_the_conversation_on_screen(self) -> None:
        self.b.query_session_id = "s2"          # the other one is working
        self.assertFalse(self.sess.screen.running_turn_is_ours())
        self.a.query_session_id = "s1"
        self.assertTrue(self.sess.screen.running_turn_is_ours())

    def test_the_panel_says_which_conversations_are_live(self) -> None:
        self.a.query_session_id = "s1"
        self.b.human._pending_prompt = {"id": "card-b"}
        self.assertEqual(self.sess.screen.session_activity("s1"),
                         {"running": True, "parked": False, "queued": False,
                          "runs": 0})
        self.assertEqual(self.sess.screen.session_activity("s2"),
                         {"running": False, "parked": True, "queued": False,
                          "runs": 0})

    def test_a_sleeping_conversation_with_a_run_going_is_not_reported_idle(self) -> None:
        """A conversation asleep with a background run going is not idle, so the panel asks
        before closing.
        """
        self.a.query_session_id = None                  # nothing is answering
        self.a.jobs.watches = {"j1": _watch(), "j2": _watch()}
        activity = self.sess.screen.session_activity("s1")
        self.assertFalse(activity["running"], "no turn is in flight")
        self.assertEqual(activity["runs"], 2)

    def test_a_run_that_has_ended_stops_being_counted(self) -> None:
        # Otherwise the row goes on claiming it and every later disconnect asks about
        # work that finished hours ago.
        self.a.query_session_id = None
        self.a.jobs.watches = {"j1": _watch(done=True)}
        self.assertEqual(self.sess.screen.session_activity("s1")["runs"], 0)

    def test_every_conversations_output_is_drained_busy_or_not(self) -> None:
        """The pump drains them all, and the journal keeps what it drained.

        Both are drained, busy or not: neither needs its queue to be its record, and a
        sweep that spared one and emptied the other was guarding output that the journal
        already holds.
        """
        self.a.query_session_id = "s1"          # busy
        self.a.out_q.put({"type": "output", "text": "mid-run"})
        self.b.out_q.put({"type": "output", "text": "idle"})
        moved = self.sess.pool.bus.pump_once()
        self.assertEqual(moved, 2)
        self.assertTrue(self.a.out_q.empty())
        self.assertTrue(self.b.out_q.empty())


class DeletingAConversationTests(unittest.IsolatedAsyncioTestCase):
    """Deleting closes the agent, so a turn in flight is cut short — and said first."""

    def setUp(self) -> None:
        # The job dirs are read off disk: a real state dir with an "s1" of its own leaks in.
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pin_state_dir(self, tmp.name)

    def _session(self) -> Connection:
        self.a = _worker("s1")
        pool = _ManyPool({"s1": self.a})
        sess = _session(pool, active="s2")
        sess.view.delete_refused = set()
        return sess

    def test_a_turn_in_progress_is_reported(self) -> None:
        sess = self._session()
        self.a.query_session_id = "s1"
        self.assertEqual(sess.conversations._live_work_of("s1"), ["a turn in progress"])

    def test_a_turn_waiting_on_the_user_is_reported_as_such(self) -> None:
        """Parked is work waiting to continue, not work that has stopped."""
        sess = self._session()
        self.a.query_session_id = "s1"
        self.a.human._pending_prompt = {"id": "card-a"}
        self.assertEqual(sess.conversations._live_work_of("s1"), ["a turn waiting for your answer"])

    def test_an_idle_conversation_has_nothing_to_report(self) -> None:
        sess = self._session()
        self.assertEqual(sess.conversations._live_work_of("s1"), [])

    def test_a_sidecar_among_the_job_dirs_is_not_a_live_run(self) -> None:
        """``jobs/`` is read as a list of job handles, and a job is a directory.

        Anything else in there is a run with no exit code to whoever enumerates it,
        which is to say a live one — and then deleting the conversation asks about work
        that does not exist, one extra click for nothing.
        """
        import os
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("mimir.client.config.paths.STATE_DIR", tmp):
                jobs = os.path.join(tmp, "sessions", "s1", "jobs")
                os.makedirs(jobs)
                with open(os.path.join(jobs, ".some-marker"), "w") as fh:
                    fh.write("x")
                sess = self._session()
                self.assertEqual(sess.conversations._live_jobs_of("s1"), [])

                # And a job whose process still runs counts, named by its command.
                import json
                from mimir.shared.processes import proc_starttime
                os.makedirs(os.path.join(jobs, "j1"))
                with open(os.path.join(jobs, "j1", "meta.json"), "w") as fh:
                    json.dump({"job_key": "j1", "command": "make all", "pid": os.getpid(),
                               "pid_starttime": proc_starttime(os.getpid())}, fh)
                self.assertEqual(sess.conversations._live_jobs_of("s1"), [("j1", "make all")])

    async def test_the_first_delete_of_a_working_conversation_is_refused(self) -> None:
        sess = self._session()
        self.a.query_session_id = "s1"
        sess.store = type("S", (), {"delete_session": lambda self, sid: 1 / 0})()
        sess.screen.send_sessions_list = lambda: _noop()
        await sess.conversations.on_delete_session({"session_id": "s1"})
        # On the rendered channel: the transcript drops status text as transient tool
        # chatter, so a refusal sent there is a click that does nothing visible.
        reply = sess.ws.sent[0]
        self.assertEqual(reply["type"], "command_output")
        self.assertIn("still has work running", reply["title"])
        self.assertEqual(reply["tone"], "warn")
        self.assertIn("delete again", reply["note"])
        # And asking again goes through: the warning is to be read, not to make the
        # conversation undeletable.
        self.assertIn("s1", sess.view.delete_refused)


async def _noop() -> None:
    pass


class UntrackedRunsTests(unittest.IsolatedAsyncioTestCase):
    """Opening a conversation names the runs going there that no watcher holds, and only those."""

    def setUp(self) -> None:
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pin_state_dir(self, tmp.name)
        self.state = tmp.name

    def _live_job(self, key: str, command: str) -> None:
        import os
        from mimir.shared.processes import proc_starttime
        job_dir = os.path.join(self.state, "sessions", "s1", "jobs", key)
        os.makedirs(job_dir)
        with open(os.path.join(job_dir, "meta.json"), "w") as fh:
            json.dump({"job_key": key, "command": command, "pid": os.getpid(),
                       "pid_starttime": proc_starttime(os.getpid())}, fh)

    async def _remind(self, held: list[str]) -> list:
        from unittest import mock
        worker = _worker("s1")
        worker.watched_job_keys = lambda: list(held)
        sess = _session(_ManyPool({"s1": worker}), active="s1")
        sess.conversations.out.notify = mock.AsyncMock()
        await sess.conversations._remind_untracked_jobs("s1")
        return [c.args[0] for c in sess.conversations.out.notify.await_args_list]

    async def test_a_run_a_watcher_holds_is_left_out(self) -> None:
        self._live_job("j1", "make all")
        self._live_job("j2", "make check")
        sent, = await self._remind(["j1"])
        self.assertEqual((sent["notice"], sent["count"], sent["runs"]),
                         ("untracked_runs", 1, ["make check"]))

    async def test_nothing_is_said_when_every_run_is_held(self) -> None:
        self._live_job("j1", "make all")
        self.assertEqual(await self._remind(["j1"]), [])


class LeavingAConversationTests(unittest.IsolatedAsyncioTestCase):
    def test_divertible_rows_are_kept_per_conversation(self) -> None:
        """Two conversations can each have a blocking run; a divert must reach its own."""
        pool = _ManyPool({"s1": _worker("s1"), "s2": _worker("s2")})
        sess = _session(pool, active="s1")
        sess.view.rows_for("s1")["call-1"] = "bash_run"
        sess.view.rows_for("s2")["call-2"] = "bash_run"
        self.assertEqual(sess.view.rows_for("s1"), {"call-1": "bash_run"})
        self.assertEqual(sess.view.rows_for("s2"), {"call-2": "bash_run"})
        sess.view.forget_row("call-1", "s1")
        self.assertEqual(sess.view.rows_for("s1"), {})
        self.assertEqual(sess.view.rows_for("s2"), {"call-2": "bash_run"},
                         "clearing one conversation's rows cleared another's")


if __name__ == "__main__":
    unittest.main()
