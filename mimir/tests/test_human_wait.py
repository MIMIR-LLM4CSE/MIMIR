"""Waiting on the person: the agent's loop goes on while a card is up, and the wait is
human time, never charged to a tool's budget."""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time
import types
import unittest

from mimir.client.core.ports import AgentHost
from mimir.client.guardrails.policy import engine
from mimir.client.guardrails.policy.asking import ask_person
from mimir.client.protocol import human_pause


def _agent(off_loop: bool):
    return types.SimpleNamespace(
        host=AgentHost(human=types.SimpleNamespace(answers_off_loop=off_loop)))


class AskPersonTests(unittest.TestCase):
    def test_the_loop_goes_on_while_a_card_waits(self) -> None:
        # The answer comes from a coroutine of the same loop: a wait held on the loop
        # thread could never see it.
        answered = threading.Event()

        def ask() -> str:
            return "answered" if answered.wait(timeout=5) else "the loop was held"

        async def main() -> str:
            async def other() -> None:
                await asyncio.sleep(0.05)
                answered.set()
            result, _ = await asyncio.gather(ask_person(_agent(True), ask), other())
            return result

        self.assertEqual(asyncio.run(main()), "answered")

    def test_the_wait_is_human_time_on_the_loop_thread(self) -> None:
        async def main() -> float:
            before = human_pause.elapsed()
            await ask_person(_agent(True), time.sleep, 0.1)
            return human_pause.elapsed() - before

        self.assertGreaterEqual(asyncio.run(main()), 0.09)

    def test_the_callers_context_travels(self) -> None:
        # Deferring a card reads which tool call asked it from a context variable.
        call_id = contextvars.ContextVar("call_id", default="")

        async def main() -> str:
            call_id.set("call-7")
            return await ask_person(_agent(True), call_id.get)

        self.assertEqual(asyncio.run(main()), "call-7")

    def test_a_terminal_is_asked_in_place(self) -> None:
        threads: list[int] = []
        asyncio.run(ask_person(_agent(False), lambda: threads.append(threading.get_ident())))
        self.assertEqual(threads, [threading.get_ident()])


class ApprovalGateTests(unittest.TestCase):
    def test_a_call_waiting_on_its_card_leaves_the_others_running(self) -> None:
        from mimir.tests.test_policy_manager import _FakeAgent, _fake_approvals

        answered = threading.Event()
        agent = _FakeAgent()
        agent.approvals = _fake_approvals(lambda tool, args: True)
        agent.host = AgentHost(human=types.SimpleNamespace(answers_off_loop=True))
        agent.request_tool_approval = (
            lambda tool, args: (answered.wait(timeout=5), "approved once"))

        async def main():
            async def other() -> None:
                await asyncio.sleep(0.05)
                answered.set()
            evaluation, _ = await asyncio.gather(
                engine.evaluate_tool_preconditions(
                    agent=agent, tool_name="replace_in_file",
                    arguments={"path": "a.py", "old_text": "x", "new_text": "y"}),
                other())
            return evaluation

        # Approved only if the answer came while the card waited: a held loop times out.
        self.assertIsNone(asyncio.run(main()).violation)


class PauseTests(unittest.TestCase):
    def _on_a_fresh_thread(self, body) -> object:
        out: list[object] = []
        worker = threading.Thread(target=lambda: out.append(body()))
        worker.start()
        worker.join()
        return out[0]

    def test_two_waits_ending_out_of_order_count_their_union(self) -> None:
        # Two coroutines of one loop, each waiting on a card, the first to start the
        # first to finish: the pause runs from the first entry to the last exit.
        def body() -> tuple[float, float]:
            first, second = human_pause.human_pause(), human_pause.human_pause()
            first.__enter__()
            time.sleep(0.05)
            second.__enter__()
            first.__exit__(None, None, None)
            time.sleep(0.05)
            second.__exit__(None, None, None)
            paused = human_pause.elapsed()
            time.sleep(0.05)
            return paused, human_pause.elapsed()

        paused, later = self._on_a_fresh_thread(body)
        self.assertGreaterEqual(paused, 0.09)
        self.assertEqual(paused, later)  # over: no pause left running


if __name__ == "__main__":
    unittest.main()
