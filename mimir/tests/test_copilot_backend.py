"""Tests for the Copilot backend: history import, the step reader and session reuse (no SDK)."""

import asyncio
import os
import queue
import threading
import types
import unittest
from unittest.mock import patch

from mimir.client.llm.base import ChatTurn, side_call
from mimir.client.llm.copilot_backend import (
    CONTINUE_PROMPT,
    CopilotBackend,
    CopilotError,
    Runtime,
    effort_for,
    import_events,
    read_step,
)
from mimir.client.query_engine.streaming import _is_retryable

NS = types.SimpleNamespace
TOOLS = [{"type": "function", "function": {"name": "add", "description": "Add",
                                           "parameters": {"type": "object"}}}]


def tool_step(call_id: str, request_id: str = "req") -> list:
    return [("assistant.turn_start", NS()),
            ("assistant.message_delta", NS(delta_content="Adding. ")),
            ("assistant.message", NS(content="Adding. ", reasoning_text=None, tool_requests=[
                NS(name="add", tool_call_id=call_id, arguments='{"a": 1, "b": 2}')])),
            ("assistant.usage", NS(input_tokens=120, output_tokens=9, cache_read_tokens=100,
                                   finish_reason="tool_calls")),
            ("external_tool.requested", NS(tool_call_id=call_id, request_id=request_id))]


def text_step(text: str) -> list:
    return [("assistant.turn_start", NS()),
            ("assistant.message_delta", NS(delta_content=text)),
            ("assistant.message", NS(content=text, reasoning_text=None, tool_requests=None)),
            ("session.idle", NS(aborted=False))]


class FakeSession:
    """Plays the next scripted step each time the runtime is asked for one."""

    def __init__(self, steps: list) -> None:
        self.events: queue.Queue = queue.Queue()
        self.steps = list(steps)
        self.imported: list = []
        self.sent: list = []
        self.answered: list = []
        self.closed = False
        self.accepts = True

    def _play(self) -> None:
        for event in self.steps.pop(0) if self.steps else []:
            self.events.put(event)

    def import_history(self, events: list) -> None:
        self.imported = events
        for e in events:  # the runtime replays what it imports
            self.events.put((e["type"], NS()))

    def send(self, prompt: str, *, as_application: bool = False, mid_turn: bool = False) -> None:
        self.sent.append((prompt, "application" if as_application else "mid-turn" if mid_turn else "user"))
        if not mid_turn:  # mid-turn, the runtime waits for the pending results
            self._play()

    def answer(self, request_id: str, text: str, images: list) -> bool:
        self.answered.append((request_id, text))
        if self.accepts:
            self._play()
        return self.accepts

    def close(self) -> None:
        self.closed = True


class Harness:
    def __init__(self, *scripts: list, models: list | None = None) -> None:
        self.sessions: list[FakeSession] = []
        self.scripts = list(scripts)
        self.models: list[str] = []
        self.backend = CopilotBackend(open_session=self.open, list_models=lambda: models or [])

    def open(self, model, system, tools, effort) -> FakeSession:
        self.models.append(model)
        session = FakeSession(self.scripts.pop(0))
        self.sessions.append(session)
        return session

    def chat(self, messages: list, cancel_flag=None) -> dict:
        return self.backend.chat("gpt-x", messages, TOOLS, thinking=True, streaming=True,
                                 options={}, cancel_flag=cancel_flag, token_callback=lambda t: None)


def tool_turn(reply: dict, result: str = "3") -> list:
    return [{"role": "assistant", "content": reply["content"], "tool_calls": reply["tool_calls"]},
            {"role": "tool", "tool_call_id": reply["tool_calls"][0]["id"], "content": result}]


SYSTEM = {"role": "system", "content": "You are MIMIR."}


class ImportEventsTests(unittest.TestCase):
    def test_history_becomes_native_records(self) -> None:
        events = import_events([
            {"role": "user", "content": "add"},
            {"role": "assistant", "content": "ok", "tool_calls": [
                {"id": "c1", "function": {"name": "add", "arguments": '{"a": 1}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "1"},
        ])
        self.assertEqual([e["type"] for e in events], [
            "user.message", "assistant.message", "tool.execution_start", "tool.execution_complete"])
        self.assertEqual(events[1]["data"]["toolRequests"],
                         [{"name": "add", "toolCallId": "c1", "arguments": {"a": 1}}])
        self.assertTrue(events[1]["data"]["messageId"])
        self.assertEqual(events[3]["data"],
                         {"toolCallId": "c1", "success": True, "result": {"content": "1"}})


class ReadStepTests(unittest.TestCase):
    def read(self, events: list, names=frozenset({"add"})) -> tuple[ChatTurn, dict]:
        q: queue.Queue = queue.Queue()
        for e in events:
            q.put(e)
        turn = ChatTurn(streaming=True, token_callback=lambda t: None)
        return turn, read_step(q, turn, set(names), True)

    def test_a_tool_step_ends_when_every_call_is_pending(self) -> None:
        replayed = [("assistant.message", NS(content="old", reasoning_text=None, tool_requests=None))]
        turn, pending = self.read(replayed + tool_step("c1", "r1"))
        msg = turn.result()
        self.assertEqual(pending, {"c1": "r1"})
        self.assertEqual(msg["content"], "Adding. ")
        self.assertEqual(msg["tool_calls"],
                         [{"id": "c1", "function": {"name": "add", "arguments": {"a": 1, "b": 2}}}])
        self.assertEqual((msg["finish_reason"], msg["prompt_tokens"], msg["cached_tokens"]),
                         ("tool_calls", 120, 100))

    def test_a_tool_step_reads_its_usage_sent_after_the_requests(self) -> None:
        step = tool_step("c1", "r1")
        turn, pending = self.read(step[:3] + [step[4], step[3]])
        msg = turn.result()
        self.assertEqual(pending, {"c1": "r1"})
        self.assertEqual((msg["finish_reason"], msg["prompt_tokens"], msg["cached_tokens"]),
                         ("tool_calls", 120, 100))

    def test_a_tool_step_without_usage_ends_after_the_grace(self) -> None:
        step = tool_step("c1", "r1")
        with patch("mimir.client.llm.copilot_backend._USAGE_GRACE_SECS", 0.05):
            turn, pending = self.read(step[:3] + step[4:])
        self.assertEqual(pending, {"c1": "r1"})
        self.assertEqual(turn.result()["finish_reason"], "tool_calls")

    def test_a_call_to_a_tool_mimir_did_not_declare_is_left_to_the_runtime(self) -> None:
        events = tool_step("c1")[:3] + text_step("done")[1:]
        events[2] = ("assistant.message", NS(content="", reasoning_text=None, tool_requests=[
            NS(name="bash", tool_call_id="c1", arguments={})]))
        turn, pending = self.read(events)
        self.assertEqual(pending, {})
        self.assertNotIn("tool_calls", turn.result())

    def test_an_error_carries_its_status(self) -> None:
        with self.assertRaises(CopilotError) as caught:
            self.read([("assistant.turn_start", NS()),
                       ("session.error", NS(message="rate limited", status_code=429))])
        self.assertEqual(caught.exception.status_code, 429)


class SessionReuseTests(unittest.TestCase):
    def test_a_turn_runs_on_one_session_answering_its_pending_calls(self) -> None:
        h = Harness([tool_step("c1", "r1"), text_step("It is 3."), text_step("Hi.")])
        history = [SYSTEM, {"role": "user", "content": "add 1 and 2"}]
        reply = h.chat(history)
        history += tool_turn(reply)
        self.assertEqual(h.chat(history)["content"], "It is 3.")
        history += [{"role": "assistant", "content": "It is 3."}, {"role": "user", "content": "hi"}]
        self.assertEqual(h.chat(history)["content"], "Hi.")
        (session,) = h.sessions
        self.assertEqual(session.imported, [])
        self.assertEqual(session.sent, [("add 1 and 2", "user"), ("hi", "user")])
        self.assertEqual(session.answered, [("r1", "3")])

    def test_text_mimir_cut_keeps_the_session(self) -> None:
        """A trimmed result and a failed call's digested arguments change no shape."""
        h = Harness([tool_step("c1", "r1"), tool_step("c2", "r2"), text_step("Done.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history), result="3" * 50)
        history += tool_turn(h.chat(history))
        history[2] = {**history[2], "tool_calls": [{**history[2]["tool_calls"][0],
                                                    "function": {"name": "add", "arguments": "{}"}}]}
        history[3] = {**history[3], "content": "3… (trimmed)"}
        self.assertEqual(h.chat(history)["content"], "Done.")
        (session,) = h.sessions
        self.assertEqual(session.answered, [("r1", "3" * 50), ("r2", "3")])

    def test_drift_past_its_pressure_gets_a_fresh_session_with_mimirs_history(self) -> None:
        h = Harness([tool_step("c1"), tool_step("c2", "r2")], [text_step("Again.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history), result="3" * 50)
        history += tool_turn(h.chat(history))
        history[3] = {**history[3], "content": "3… (trimmed)"}
        with patch("mimir.client.llm.copilot_backend.DRIFT_PRESSURE", 1e-9):
            self.assertEqual(h.chat(history)["content"], "Again.")
        first, second = h.sessions
        self.assertTrue(first.closed)
        self.assertEqual([e["type"] for e in second.imported], ["user.message"] + [
            "assistant.message", "tool.execution_start", "tool.execution_complete"] * 2)
        self.assertEqual(second.imported[3]["data"]["result"]["content"], "3… (trimmed)")
        self.assertEqual(second.sent, [(CONTINUE_PROMPT, "application")])

    def test_a_compacted_history_gets_a_fresh_session(self) -> None:
        h = Harness([tool_step("c1"), text_step("Summed.")], [text_step("Next.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history))
        history += [{"role": "assistant", "content": h.chat(history)["content"]},
                    {"role": "user", "content": "and now?"}]
        compacted = [SYSTEM, {"role": "user", "content": "[summary] added 1 and 2"}, *history[-2:]]
        self.assertEqual(h.chat(compacted)["content"], "Next.")
        self.assertEqual(len(h.sessions), 2)
        self.assertEqual(h.sessions[1].imported[0]["data"]["content"], "[summary] added 1 and 2")
        self.assertEqual(h.sessions[1].sent, [("and now?", "user")])

    def test_a_reminder_after_the_results_goes_mid_turn_and_may_be_taken_back(self) -> None:
        h = Harness([tool_step("c1", "r1"), tool_step("c2", "r2"), text_step("Done.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history))
        reminder = {"role": "user", "content": "[reminder] verify it"}
        reply = h.chat(history + [reminder])
        history += tool_turn(reply)
        self.assertEqual(h.chat(history)["content"], "Done.")
        (session,) = h.sessions
        self.assertEqual(session.sent, [("add", "user"), ("[reminder] verify it", "mid-turn")])
        self.assertEqual([a[0] for a in session.answered], ["r1", "r2"])

    def test_a_session_that_no_longer_waits_is_replaced(self) -> None:
        h = Harness([tool_step("c1")], [text_step("Recovered.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history))
        h.sessions[0].accepts = False
        self.assertEqual(h.chat(history)["content"], "Recovered.")
        self.assertTrue(h.sessions[0].closed)
        self.assertEqual(len(h.sessions), 2)

    def test_stop_drops_the_session(self) -> None:
        h = Harness([[("assistant.turn_start", NS())]])
        stop = threading.Event()
        stop.set()
        with self.assertRaises(asyncio.CancelledError):
            h.chat([SYSTEM, {"role": "user", "content": "go"}], cancel_flag=stop)
        self.assertTrue(h.sessions[0].closed)


def model(mid: str, multiplier: float, state: str = "enabled", tools: bool = True) -> NS:
    return NS(id=mid, billing=NS(multiplier=multiplier), policy=NS(state=NS(value=state)),
              capabilities=NS(supports=NS(tool_calls=tools), limits=None))


class ModelTests(unittest.TestCase):
    MODELS = [model("opus", 15.0), model("blocked", 0.0, state="disabled"),
              model("no-tools", 0.0, tools=False), model("mini", 0.0)]

    def test_served_models_leave_out_what_policy_disables_or_takes_no_tools(self) -> None:
        self.assertEqual(Harness(models=self.MODELS).backend.served_models(), ["opus", "mini"])

    def test_a_title_runs_on_an_included_model_and_the_loop_on_its_own(self) -> None:
        h = Harness([text_step("A title.")], [text_step("Hi.")], models=self.MODELS)
        with patch.dict(os.environ, {"MIMIR_COPILOT_SIDE_MODEL": ""}):
            with side_call("summary"):
                h.backend.chat("opus", [{"role": "user", "content": "x"}], [], False, False, {})
            with side_call("compaction"):
                h.backend.chat("opus", [{"role": "user", "content": "y"}], [], False, False, {})
        self.assertEqual(h.models, ["mini", "opus"])


class SettingsTests(unittest.TestCase):
    def test_effort(self) -> None:
        with patch.dict(os.environ, {"MIMIR_COPILOT_EFFORT": "xhigh"}):
            self.assertEqual(effort_for(True), "xhigh")
            self.assertEqual(effort_for(False), "low")
        with patch.dict(os.environ, {"MIMIR_COPILOT_EFFORT": ""}):
            self.assertIsNone(effort_for(True))

    def test_not_being_signed_in_is_not_retried(self) -> None:
        async def refuse() -> None:
            raise RuntimeError("Not authenticated. Please authenticate first.")

        with self.assertRaises(CopilotError) as caught:
            Runtime().run(refuse(), 5)
        self.assertEqual(caught.exception.status_code, 401)
        self.assertIn("copilot login", str(caught.exception))
        self.assertFalse(_is_retryable(caught.exception))


if __name__ == "__main__":
    unittest.main()
