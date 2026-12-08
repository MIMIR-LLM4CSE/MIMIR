"""Tests for the Copilot backend: history import, the step reader and session reuse (no SDK)."""

import asyncio
import os
import queue
import threading
import types
import unittest
from unittest.mock import patch

from mimir.client.llm.base import ChatTurn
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

    def send(self, prompt: str, *, as_application: bool = False) -> None:
        self.sent.append((prompt, as_application))
        self._play()

    def answer(self, request_id: str, text: str, images: list) -> bool:
        self.answered.append((request_id, text))
        if self.accepts:
            self._play()
        return self.accepts

    def close(self) -> None:
        self.closed = True


class Harness:
    def __init__(self, *scripts: list) -> None:
        self.sessions: list[FakeSession] = []
        self.scripts = list(scripts)
        self.backend = CopilotBackend(open_session=self.open, list_models=lambda: [])

    def open(self, model, system, tools, effort) -> FakeSession:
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
        self.assertEqual(session.sent, [("add 1 and 2", False), ("hi", False)])
        self.assertEqual(session.answered, [("r1", "3")])

    def test_a_rewritten_history_gets_a_fresh_session_that_imports_it(self) -> None:
        h = Harness([tool_step("c1"), tool_step("c2", "r2")], [text_step("Again.")])
        history = [SYSTEM, {"role": "user", "content": "add"}]
        history += tool_turn(h.chat(history), result="3" * 50)
        history += tool_turn(h.chat(history))
        history[3] = {**history[3], "content": "3… (trimmed)"}
        self.assertEqual(h.chat(history)["content"], "Again.")
        first, second = h.sessions
        self.assertTrue(first.closed)
        self.assertEqual([e["type"] for e in second.imported], ["user.message"] + [
            "assistant.message", "tool.execution_start", "tool.execution_complete"] * 2)
        self.assertEqual(second.sent, [(CONTINUE_PROMPT, True)])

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
