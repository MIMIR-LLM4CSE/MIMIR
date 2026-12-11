"""What each kind of unanswered prompt does to a parked agent.

An approval waits until answered or cancelled; a clarification has a deadline and goes
on with its recommended option. Each card has its own answer slot, matched by id.
"""

import threading
import time
import unittest

from mimir.client.ui.ws.worker.human import TIMED_OUT
from mimir.client.ui.ws.worker.worker import AgentWorker
from mimir.client.core.turn_state import TurnState


class _StubAgent:
    def __init__(self) -> None:
        self.turn = TurnState()
        self.turn.cancel_flag = threading.Event()


def _make_worker() -> AgentWorker:
    w = AgentWorker("test-model", start=False)
    w._agent = _StubAgent()
    w.session_id = None
    return w


def _card(req_id: str, kind: str = "approval") -> dict:
    return {"type": kind, "id": req_id, "tool": "bash_run"}


class AwaitResponseTests(unittest.TestCase):
    def test_returns_response_when_answered(self) -> None:
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        w.human.resolve_approval("y", None, "c1")
        self.assertEqual(w.human.await_response("c1"), {"choice": "y", "approved_files": None})

    def test_blocks_until_answered_does_not_time_out(self) -> None:
        """No response, no cancel → the call stays blocked (never returns on its own)."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        result: list = []

        def _run() -> None:
            result.append(w.human.await_response("c1"))

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        # Give it well past a poll slice; it must still be waiting (not proceeded).
        t.join(timeout=1.0)
        self.assertTrue(t.is_alive(), "shim should stay parked while unanswered")
        self.assertEqual(result, [])
        # A late answer unblocks it.
        w.human.resolve_approval("n", None, "c1")
        t.join(timeout=2.0)
        self.assertEqual(result, [{"choice": "n", "approved_files": None}])

    def test_cancel_flag_interrupts_wait(self) -> None:
        """Pressing Stop (cancel flag) unblocks the wait with None (cancelled)."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        result: list = []

        def _run() -> None:
            result.append(w.human.await_response("c1"))

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        time.sleep(0.05)
        w.agent.turn.cancel_flag.set()
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(result, [None])


class TwoCardsAtOnceTests(unittest.TestCase):
    """Two cards raised from two threads (a detached sub-agent) queue; neither erases the
    other or takes its answer.
    """

    def _park(self, w, req_id, results):
        def _run():
            results[req_id] = w.human.await_response(req_id)
        t = threading.Thread(target=_run, daemon=True)
        t.start()
        return t

    def test_an_answer_goes_to_the_card_it_names(self) -> None:
        w = _make_worker()
        results: dict = {}
        w.human.emit_prompt(_card("c1"))
        w.human.emit_prompt(_card("c2"))
        first = self._park(w, "c1", results)
        second = self._park(w, "c2", results)
        time.sleep(0.05)

        w.human.resolve_approval("y", None, "c2")
        second.join(timeout=2.0)
        self.assertEqual(results.get("c2"), {"choice": "y", "approved_files": None})
        # The other card is untouched: its user has not answered yet.
        self.assertTrue(first.is_alive(), "the wrong card was settled")
        self.assertNotIn("c1", results)

        w.human.resolve_approval("n", None, "c1")
        first.join(timeout=2.0)
        self.assertEqual(results.get("c1"), {"choice": "n", "approved_files": None})

    def test_only_one_card_is_on_screen_at_a_time(self) -> None:
        """Serialised, so the user answers one question at a time and the answers
        cannot be attributed to the wrong one."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        w.human.emit_prompt(_card("c2"))
        self.assertEqual([ev["id"] for ev in list(w.out_q.queue)], ["c1"])

        results: dict = {}
        self._park(w, "c1", results)
        time.sleep(0.05)
        w.human.resolve_approval("y", None, "c1")
        time.sleep(0.1)
        # The first is answered and gone; the next one takes its place.
        self.assertEqual([(ev["type"], ev["id"]) for ev in list(w.out_q.queue)],
                         [("approval", "c1"), ("card_answered", "c1"), ("approval", "c2")])
        self.assertEqual((w.human._pending_prompt or {}).get("id"), "c2")

    def test_an_answer_to_a_card_that_is_gone_settles_nothing(self) -> None:
        """The hazard Connection._answer_deferred already guards for a stale card: an
        answer nobody is waiting on would otherwise settle the next prompt."""
        w = _make_worker()
        results: dict = {}
        w.human.emit_prompt(_card("c1"))
        t = self._park(w, "c1", results)
        time.sleep(0.05)
        w.human.resolve_approval("y", None, "card-that-was-dismissed")
        t.join(timeout=0.5)
        self.assertTrue(t.is_alive(), "a stale answer settled a live card")
        w.human.resolve_approval("n", None, "c1")
        t.join(timeout=2.0)
        self.assertEqual(results.get("c1"), {"choice": "n", "approved_files": None})

    def test_an_answer_with_no_id_goes_to_the_card_on_screen(self) -> None:
        """A client that sends none can only have meant the one it was shown."""
        w = _make_worker()
        results: dict = {}
        w.human.emit_prompt(_card("c1"))
        w.human.emit_prompt(_card("c2"))
        t = self._park(w, "c1", results)
        time.sleep(0.05)
        w.human.resolve_approval("y", None, "")
        t.join(timeout=2.0)
        self.assertEqual(results.get("c1"), {"choice": "y", "approved_files": None})

    def test_a_question_and_an_approval_do_not_answer_each_other(self) -> None:
        w = _make_worker()
        results: dict = {}
        w.human.emit_prompt(_card("c1", kind="user_question"), questions=[{"question": "q?"}])
        t = self._park(w, "c1", results)
        time.sleep(0.05)
        w.human.resolve_approval("y", None, "")     # no id, and the wrong kind
        t.join(timeout=0.5)
        self.assertTrue(t.is_alive(), "an approval answered a question card")
        w.human.resolve_question([{"selected": ["a"]}], "c1")
        t.join(timeout=2.0)
        self.assertEqual(results.get("c1"), {"answers": [{"selected": ["a"]}]})


class DeadlineTests(unittest.TestCase):
    """A clarification gives up on the user; an approval never does."""

    def test_a_card_with_a_deadline_gives_up_on_its_own(self) -> None:
        """And says so with TIMED_OUT, which is not the cancelled None: the caller has
        a card on screen to take back down, and the two endings read differently to
        the model."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1", kind="user_question"))
        started = time.monotonic()
        self.assertIs(w.human.await_response("c1", timeout_secs=0.3), TIMED_OUT)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_a_card_without_one_keeps_waiting(self) -> None:
        """The default, and what every approval uses."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        result: list = []
        t = threading.Thread(target=lambda: result.append(w.human.await_response("c1")),
                             daemon=True)
        t.start()
        t.join(timeout=1.0)
        self.assertTrue(t.is_alive(), "an approval gave up on the user")
        w.human.resolve_approval("n", None, "c1")
        t.join(timeout=2.0)
        self.assertEqual(result, [{"choice": "n", "approved_files": None}])

    def test_an_answer_that_arrives_before_the_deadline_still_wins(self) -> None:
        w = _make_worker()
        w.human.emit_prompt(_card("c1", kind="user_question"))
        w.human.resolve_question([{"selected": ["a"]}], "c1")
        self.assertEqual(w.human.await_response("c1", timeout_secs=5),
                         {"answers": [{"selected": ["a"]}]})

    def test_the_expired_card_is_dropped_so_the_next_one_shows(self) -> None:
        """Otherwise a card nobody is waiting on holds the queue behind it."""
        w = _make_worker()
        w.human.emit_prompt(_card("c1", kind="user_question"))
        w.human.emit_prompt(_card("c2"))
        w.human.await_response("c1", timeout_secs=0.2)
        self.assertEqual((w.human._pending_prompt or {}).get("id"), "c2")


class ExpiryIsNotRefusalTests(unittest.TestCase):
    """What the shim reports back, which is what the two cases turn on."""

    def test_running_out_of_time_is_flagged_as_such(self) -> None:
        w = _make_worker()
        out = w.human.ask(w.agent, [{"question": "which?"}], None, 0.2)
        # The wall it ran out of travels with the verdict: the card says so on screen.
        self.assertEqual(out, {"answers": [], "timed_out": True, "timeout_secs": 0.2})

    def test_being_cancelled_is_not(self) -> None:
        """Stop means the person is gone, not that they delegated the choice."""
        w = _make_worker()
        w.agent.turn.cancel_flag.set()
        out = w.human.ask(w.agent, [{"question": "which?"}], None, 30)
        self.assertEqual(out, {"answers": []})

    def test_a_shim_with_no_deadline_never_reports_a_timeout(self) -> None:
        w = _make_worker()
        w.agent.turn.cancel_flag.set()
        self.assertEqual(w.human.ask(w.agent, [{"question": "which?"}]), {"answers": []})


class AnswerIsRecordedTests(unittest.TestCase):
    """What the person answered goes in the transcript: the tool's row only says it ran."""

    def _record(self, w, answer) -> dict:
        out: list = []
        t = threading.Thread(
            target=lambda: out.append(w.human.ask(w.agent, [{"question": "Which DB?"}])),
            daemon=True)
        t.start()
        card = w.out_q.get(timeout=2.0)
        answer(card["id"])
        t.join(timeout=2.0)
        return w.out_q.get_nowait()

    def test_a_question_s_answer_names_its_card_and_what_was_chosen(self) -> None:
        w = _make_worker()
        w.session_id = "s1"
        answers = [{"selected": ["Postgres"], "otherText": "with replicas"}]
        record = self._record(w, lambda card: w.human.resolve_question(answers, card))
        self.assertEqual((record["type"], record["kind"], record["session_id"]),
                         ("card_answered", "user_question", "s1"))
        self.assertEqual(record["answers"], answers)

    def test_an_approval_records_the_choice(self) -> None:
        w = _make_worker()
        w.human.emit_prompt(_card("c1"))
        w.human.resolve_approval("a", None, "c1")
        w.human.await_response("c1")
        self.assertEqual(
            {k: v for k, v in list(w.out_q.queue)[-1].items() if k != "session_id"},
            {"type": "card_answered", "id": "c1", "kind": "approval", "choice": "a"})

    def test_it_is_kept_for_the_record_and_not_sent_live(self) -> None:
        from mimir.client.protocol.events import REPLAY_ONLY_EVENTS
        from mimir.client.session.journal import _SKIPPED_TYPES
        self.assertIn("card_answered", REPLAY_ONLY_EVENTS)
        self.assertNotIn("card_answered", _SKIPPED_TYPES)


class ExpiryClosesTheCardTests(unittest.TestCase):
    """The wall's other half: the card goes away, addressed to whoever asked."""

    def _events(self, w) -> list:
        out = []
        while not w.out_q.empty():
            out.append(w.out_q.get_nowait())
        return out

    def test_an_expired_question_closes_its_card_and_reports_it(self) -> None:
        w = _make_worker()
        w.session_id = "s1"
        w.session_title = "Picking a database"
        result = w.human.ask(w.agent, [{"question": "Which DB?", "header": "Database"}],
                                  timeout_secs=0.05)

        self.assertEqual(result["answers"], [])
        self.assertTrue(result["timed_out"])

        card, expiry = self._events(w)
        self.assertEqual(card["type"], "user_question")
        self.assertEqual(expiry["type"], "prompt_expired")
        # Addressed to the conversation that asked: the card may be showing in the
        # foreign-prompt strip of whatever the user is reading instead.
        self.assertEqual(expiry["id"], card["id"])
        self.assertEqual(expiry["session_id"], "s1")

    def test_a_late_answer_cannot_settle_the_next_question(self) -> None:
        """The card was dropped on the way out, so its id names nothing to settle."""
        w = _make_worker()
        w.human.ask(w.agent, [{"question": "Which DB?", "header": "Database"}],
                         timeout_secs=0.05)
        expired_id = self._events(w)[0]["id"]

        results: dict = {}
        w.human.emit_prompt(_card("next", kind="user_question"))
        t = threading.Thread(
            target=lambda: results.update(next=w.human.await_response("next")), daemon=True)
        t.start()
        time.sleep(0.05)
        w.human.resolve_question([{"selected": ["Postgres"]}], expired_id)
        t.join(timeout=0.5)
        self.assertTrue(t.is_alive(), "a late answer settled the card behind it")
        w.human.resolve_question([{"selected": ["SQLite"]}], "next")
        t.join(timeout=2.0)
        self.assertEqual(results["next"], {"answers": [{"selected": ["SQLite"]}]})

    def test_a_question_with_no_wall_stays_parked(self) -> None:
        """Plan approval passes no timeout: reading a plan takes as long as it takes."""
        w = _make_worker()
        done: list = []

        t = threading.Thread(
            target=lambda: done.append(w.human.ask(w.agent, [{"header": "Plan approval"}])),
            daemon=True,
        )
        t.start()
        t.join(timeout=1.0)
        self.assertTrue(t.is_alive())
        self.assertEqual(done, [])
        card_id = self._events(w)[0]["id"]
        w.human.resolve_question([{"selected": ["Accept"]}], card_id)
        t.join(timeout=2.0)
        self.assertEqual(done, [{"answers": [{"selected": ["Accept"],
                                              "other_text": None}]}])


class CardSubjectTests(unittest.TestCase):
    def test_the_card_carries_what_the_tool_says_the_call_is_about(self) -> None:
        import types
        from mimir.client.tools.capabilities import ToolCaps

        class _Held(Exception):
            pass

        w = _make_worker()
        agent = types.SimpleNamespace(
            tool_owner={"bench_decide": "bench"},
            tool_caps={"bench_decide": ToolCaps(name="bench_decide", arg_roles={"subject": ("name",)})},
            approvals=types.SimpleNamespace(describe_risk=lambda tool: "",
                                            _approval_scope_label=lambda tool, server, args: ""))
        cards: list[dict] = []
        w.human.emit_prompt = lambda payload, **_kw: cards.append(payload)

        def _stop(_req_id):
            raise _Held
        w.human.await_response = _stop
        with self.assertRaises(_Held):
            w.human.approve_tool(agent, "bench_decide", {"name": "wave", "action": "revert"})
        self.assertEqual(cards[0]["subject"], ["name"])


if __name__ == "__main__":
    unittest.main()
