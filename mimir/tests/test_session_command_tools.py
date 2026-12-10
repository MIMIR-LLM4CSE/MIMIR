"""A slash command runs directly (``call_tool_directly``), outside the policy pipeline
meant for the model's calls; both surfaces share one command set.
"""

from __future__ import annotations

import asyncio
import os
import types
import unittest

from mimir.client.ui.ws.worker.worker import AgentWorker
from mimir.client.core.turn_state import TurnState
from mimir.tests.support.agents import fake_agent

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeSession:
    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, tool: str, args: dict):
        self.calls.append((tool, dict(args)))
        # As an MCP session answers: one text block carrying the payload.
        return types.SimpleNamespace(content=[types.SimpleNamespace(text=self.payload)])


def _worker_stub(session: _FakeSession, loop) -> types.SimpleNamespace:
    """The minimum of ``AgentWorker`` that ``call_session_tool`` touches."""

    def _boom(*_a, **_k):
        raise AssertionError(
            "the guardrail pipeline was entered for a user-typed command")

    agent = fake_agent(
        tool_owner={"memory_list_all": "memory"},
        sessions={"memory": session},
        run_tool=_boom,turn=TurnState())
    return types.SimpleNamespace(_agent=agent, _loop=loop)


class CallSessionToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread_done = None

    def tearDown(self) -> None:
        self.loop.close()

    def _run(self, worker, tool: str, args: dict) -> dict:
        """Drive the worker's loop until the scheduled coroutine resolves."""
        fut = AgentWorker.call_session_tool(worker, tool, args)
        # run_coroutine_threadsafe needs the loop to actually turn; this test owns it.
        while not fut.done():
            self.loop.call_soon(self.loop.stop)
            self.loop.run_forever()
        return fut.result()

    def test_it_calls_the_owning_server_directly(self) -> None:
        session = _FakeSession('{"status": "ok", "memory": [], "count": 0}')
        worker = _worker_stub(session, self.loop)

        payload = self._run(worker, "memory_list_all", {})

        # run_tool would have raised; the call went straight to the MCP session.
        self.assertEqual(session.calls, [("memory_list_all", {})])
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["count"], 0)

    def test_an_unconnected_server_is_named_rather_than_raised(self) -> None:
        session = _FakeSession("{}")
        worker = _worker_stub(session, self.loop)

        payload = self._run(worker, "bench_status", {})

        self.assertEqual(session.calls, [])
        self.assertEqual(payload["status"], "error")
        self.assertIn("bench_status", payload["error"])

    def test_a_failing_call_becomes_an_error_payload(self) -> None:
        session = _FakeSession("not json")
        worker = _worker_stub(session, self.loop)

        payload = self._run(worker, "memory_list_all", {})

        self.assertEqual(payload["status"], "error")

    def test_no_agent_means_no_crash(self) -> None:
        worker = types.SimpleNamespace(_agent=None, _loop=None)
        fut = AgentWorker.call_session_tool(worker, "memory_list_all", {})
        self.assertEqual(fut.result()["status"], "error")


class BenchCommandTests(unittest.TestCase):
    """`/bench` reads the benches through the bench tools, never through the model."""

    _LISTING = ('{"status": "ok", "dir": "/state/bench", "benches": [{"bench": "kern", '
                '"goal": {"metric": "time_s"}, "campaign": {"status": "active"}, "baseline": 2.0, '
                '"best": {"trial": 3, "value": 1.25}, "trials": 4, "running": 5}]}')

    def test_list_reads_bench_status(self) -> None:
        from mimir.tests.support.commands import cli
        session = _FakeSession(self._LISTING)
        agent = fake_agent(tool_owner={"bench_status": "bench"}, sessions={"bench": session}, turn=TurnState())
        out = cli("/bench list", agent)
        self.assertIn("kern", out)
        self.assertIn("time_s 1.25 (trial 3), baseline 2, 4 trials, trial 5 running", out)
        self.assertEqual(session.calls, [("bench_status", {})])

    def test_end_closes_through_bench_decide(self) -> None:
        from mimir.tests.support.commands import cli
        session = _FakeSession('{"status": "ok", "baseline": 2.0, "best": {"trial": 3, "value": 1.25}, '
                               '"gain_pct": 37.5}')
        agent = fake_agent(tool_owner={"bench_decide": "bench"}, sessions={"bench": session}, turn=TurnState())
        self.assertIn("37.5 %", cli("/bench end kern", agent))
        self.assertEqual(session.calls, [("bench_decide", {"name": "kern", "action": "end"})])

    def test_clean_and_delete_go_through_bench_decide(self) -> None:
        from mimir.tests.support.commands import cli
        session = _FakeSession('{"status": "ok", "removed": ["c1"], "kept": ["c2"], "freed_bytes": 2097152}')
        agent = fake_agent(tool_owner={"bench_decide": "bench"}, sessions={"bench": session}, turn=TurnState())
        out = cli("/bench clean kern", agent)
        self.assertIn("c1", out)
        self.assertIn("2.0 MB", out)
        cli("/bench delete kern", agent)
        self.assertEqual(session.calls, [("bench_decide", {"name": "kern", "action": "clean"}),
                                         ("bench_decide", {"name": "kern", "action": "delete"})])

    def test_doctor_names_each_check_and_the_failing_ones(self) -> None:
        from mimir.tests.support.commands import cli
        session = _FakeSession('{"status": "ok", "ok": false, "checks": [{"check": "paths", "ok": true, "detail": '
                               '"3 files under code.paths"}, {"check": "login", "ok": false, "detail": "a login node"}]}')
        agent = fake_agent(tool_owner={"bench_status": "bench"}, sessions={"bench": session}, turn=TurnState())
        out = cli("/bench doctor kern", agent)
        self.assertIn("1 check(s) failing", out)
        self.assertIn("failing: a login node", out)
        self.assertEqual(session.calls, [("bench_status", {"name": "kern", "what": "doctor"})])

    def test_import_lists_what_each_proxy_becomes(self) -> None:
        from mimir.tests.support.commands import cli
        session = _FakeSession('{"status": "ok", "store": "/w/proxy_bench", "bytes": 1048576, "proxies": '
                               '[{"proxy": "wave", "bench": "wave", "session_runs": 2, "untranslated": ["x"]}]}')
        agent = fake_agent(tool_owner={"bench_status": "bench"}, sessions={"bench": session}, turn=TurnState())
        out = cli("/bench import /w", agent)
        self.assertIn("bench wave, 2 runs kept in lab/history; to complete: x", out)
        self.assertEqual(session.calls, [("bench_status", {"what": "import", "path": "/w"})])

    def test_the_usage_line_names_every_subcommand(self) -> None:
        from mimir.tests.support.commands import cli
        usage = cli("/bench", object())
        for sub in ("/bench list", "/bench status <name>", "/bench usage", "/bench end <name>", "/bench clean <name>",
                    "/bench delete <name>", "/bench doctor <name>", "/bench import [path]"):
            self.assertIn(sub, usage)


if __name__ == "__main__":
    unittest.main()
