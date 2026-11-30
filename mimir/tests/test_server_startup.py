"""Connecting a whole server registry at once: the handshakes overlap, the tool order the
model sees is kept, and a server that fails to come up is tolerated.
"""

import asyncio
import time
import types
import unittest
from unittest.mock import patch

from mimir.client.integration import server_manager


def _run(coro):
    return asyncio.run(coro)


class _FakeTool:
    def __init__(self, name):
        self.name = name
        self.description = ""
        self.inputSchema = {"type": "object", "properties": {}}
        self.meta = None
        self.annotations = None


class _FakeSession:
    """A session whose handshake takes *delay* seconds, or fails."""

    def __init__(self, tool_name, delay=0.0, fail=False):
        self.tool_name = tool_name
        self.delay = delay
        self.fail = fail

    async def initialize(self):
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError(f"{self.tool_name}: handshake failed")

    async def list_tools(self):
        return types.SimpleNamespace(tools=[_FakeTool(self.tool_name)])

    async def list_resources(self):
        return types.SimpleNamespace(resources=[])


class _FakeAgent:
    def __init__(self):
        self.sessions = {}
        self.tools = []
        self.tool_owner = {}
        self.tool_caps = {}
        self.resources = {}


def _connect(agent, sessions, on_error=None):
    """Drive ``connect_servers`` over *sessions* — ``{server: _FakeSession}``."""
    async def fake_spawn(*, agent, name, script):
        session = sessions[name]
        if isinstance(session, BaseException):
            raise session
        return session

    with patch.object(server_manager, "_spawn_session", fake_spawn):
        return _run(server_manager.connect_servers(
            agent=agent,
            registry={name: f"{name}.py" for name in sessions},
            on_error=on_error,
        ))


class RegistryOrderTests(unittest.TestCase):
    """The tool schema is sent on every request, so its order is a cached prefix."""

    def test_tools_are_registered_in_registry_order_not_handshake_order(self):
        # Reverse-ordered delays: the last server in the registry answers first.
        sessions = {
            "alpha": _FakeSession("a_tool", delay=0.03),
            "beta": _FakeSession("b_tool", delay=0.02),
            "gamma": _FakeSession("c_tool", delay=0.01),
        }
        agent = _FakeAgent()
        _connect(agent, sessions)
        self.assertEqual([t["function"]["name"] for t in agent.tools],
                         ["a_tool", "b_tool", "c_tool"])
        self.assertEqual(list(agent.sessions), ["alpha", "beta", "gamma"])

    def test_a_tool_name_two_servers_provide_stays_with_the_first(self):
        # Re-registered, the name was routed to the second server while the model
        # was shown both schemas under one name.
        agent = _FakeAgent()
        _connect(agent, {"alpha": _FakeSession("shared"), "beta": _FakeSession("shared")})
        self.assertEqual([t["function"]["name"] for t in agent.tools], ["shared"])
        self.assertEqual(agent.tool_owner["shared"], "alpha")

    def test_the_handshakes_overlap(self):
        """The point of the exercise: the registry costs its slowest server."""
        sessions = {f"s{i}": _FakeSession(f"t{i}", delay=0.1) for i in range(8)}
        agent = _FakeAgent()
        started = time.monotonic()
        _connect(agent, sessions)
        elapsed = time.monotonic() - started
        self.assertEqual(len(agent.tools), 8)
        # Serialized this would be 0.8s. Generous, so a loaded machine cannot fail it
        # while still failing outright if the handshakes ever go back to sequential.
        self.assertLess(elapsed, 0.4)


class ToleratedFailureTests(unittest.TestCase):
    """A sub-agent connects a subset and must survive a server it does not need."""

    def test_a_failed_handshake_is_reported_and_the_others_still_connect(self):
        sessions = {
            "good": _FakeSession("good_tool"),
            "broken": _FakeSession("broken_tool", fail=True),
            "also_good": _FakeSession("also_good_tool"),
        }
        agent = _FakeAgent()
        seen = []
        _connect(agent, sessions, on_error=lambda n, e: seen.append((n, str(e))))
        self.assertEqual([t["function"]["name"] for t in agent.tools],
                         ["good_tool", "also_good_tool"])
        self.assertEqual([n for n, _ in seen], ["broken"])
        self.assertIn("handshake failed", seen[0][1])

    def test_a_failed_spawn_is_reported_and_the_others_still_connect(self):
        sessions = {
            "good": _FakeSession("good_tool"),
            "missing": ValueError("Server script must be a .py or .js file"),
        }
        agent = _FakeAgent()
        seen = []
        _connect(agent, sessions, on_error=lambda n, e: seen.append((n, str(e))))
        self.assertEqual([t["function"]["name"] for t in agent.tools], ["good_tool"])
        self.assertEqual([n for n, _ in seen], ["missing"])

    def test_without_a_handler_the_failure_reaches_the_caller(self):
        """The startup path: a half-built agent is closed, not run."""
        agent = _FakeAgent()
        with self.assertRaises(RuntimeError):
            _connect(agent, {"broken": _FakeSession("broken_tool", fail=True)})

        agent = _FakeAgent()
        with self.assertRaises(ValueError):
            _connect(agent, {"missing": ValueError("bad script")})


if __name__ == "__main__":
    unittest.main()


# A server of three tools, started for real: one answers, one kills its own process, one
# waits and leaves a mark when its request is cancelled.
_LIVE_SERVER = '''
import asyncio, os, sys
from mcp.server.fastmcp import FastMCP

if os.environ.get("SILENT_SERVER"):
    import time
    time.sleep(3600)

mcp = FastMCP("live")

@mcp.tool()
def echo(text: str) -> str:
    return text

@mcp.tool()
def die() -> str:
    os._exit(3)

@mcp.tool()
async def slow(mark: str) -> str:
    try:
        await asyncio.sleep(60)
    except asyncio.CancelledError:
        open(mark, "w").write("cancelled")
        raise
    return "done"

mcp.run()
'''


class _LiveAgent(_FakeAgent):
    def __init__(self, root):
        super().__init__()
        import contextlib
        self.exit_stack = contextlib.AsyncExitStack()
        self.workspace_root = root
        self.session_id = ""
        self.model = "m"
        self.backend = ""
        self.server_env = {}


class LiveServerTests(unittest.TestCase):
    """What becomes of a call when the server behind it stops answering."""

    def setUp(self):
        import tempfile
        self.root = tempfile.mkdtemp()
        self.script = f"{self.root}/live_server.py"
        with open(self.script, "w") as f:
            f.write(_LIVE_SERVER)

    def _with_agent(self, body):
        async def go():
            agent = _LiveAgent(self.root)
            async with agent.exit_stack:
                await server_manager.connect_server(agent=agent, name="live",
                                                    script=self.script)
                return await body(agent)
        return _run(go())

    def test_a_server_that_died_is_started_again(self):
        from mcp.shared.exceptions import McpError

        async def body(agent):
            with self.assertRaises(McpError):
                await agent.sessions["live"].call_tool("die", {})
            self.assertTrue(await server_manager.restart_server(agent=agent, name="live"))
            reply = await agent.sessions["live"].call_tool("echo", {"text": "back"})
            return reply.content[0].text, agent.sessions["live"].restarts

        self.assertEqual(self._with_agent(body), ("back", 1))

    def test_a_server_is_started_again_only_so_many_times(self):
        async def body(agent):
            agent.sessions["live"].restarts = server_manager.MCP_RESTARTS_MAX
            return await server_manager.restart_server(agent=agent, name="live")

        self.assertFalse(self._with_agent(body))

    def test_a_call_given_up_is_cancelled_on_the_server(self):
        import os
        mark = f"{self.root}/cancelled"

        async def body(agent):
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(
                    agent.sessions["live"].call_tool("slow", {"mark": mark}), 1.0)
            for _ in range(50):
                if os.path.exists(mark):
                    return True
                await asyncio.sleep(0.1)
            return False

        self.assertTrue(self._with_agent(body))

    def test_a_silent_server_is_left_out_after_its_handshake_timeout(self):
        import os
        failures = []

        async def go():
            agent = _LiveAgent(self.root)
            async with agent.exit_stack:
                with patch.dict(os.environ, {"SILENT_SERVER": "1"}), \
                     patch.object(server_manager, "MCP_HANDSHAKE_TIMEOUT_SECS", 1.0):
                    await server_manager.connect_servers(
                        agent=agent, registry={"live": self.script},
                        on_error=lambda name, exc: failures.append((name, exc)))
                return agent.sessions

        started = time.monotonic()
        sessions = _run(go())
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(sessions, {})
        self.assertEqual(failures[0][0], "live")
        self.assertIsInstance(failures[0][1], TimeoutError)


class DeadServerCallTests(unittest.TestCase):
    """A call whose server died is sent again only when running it twice is harmless."""

    def test_only_a_closed_connection_reads_as_a_dead_server(self):
        import anyio
        from mcp.shared.exceptions import McpError
        from mcp.types import CONNECTION_CLOSED, ErrorData
        from mimir.client.tool_execution.executor import server_gone as _server_gone

        self.assertTrue(_server_gone(McpError(ErrorData(code=CONNECTION_CLOSED, message="x"))))
        self.assertTrue(_server_gone(anyio.ClosedResourceError()))
        self.assertFalse(_server_gone(McpError(ErrorData(code=-32602, message="bad args"))))
        self.assertFalse(_server_gone(RuntimeError("tool failed")))

    def test_a_read_is_sent_again_and_a_write_or_a_run_is_not(self):
        from mimir.client.tools.capabilities import (
            EDIT, PLAN_BLOCKED, READ, SENSITIVE, ToolCaps)
        from mimir.client.tool_execution.executor import _safe_to_resend

        caps = {
            "read_file": ToolCaps(name="read_file", capabilities=frozenset({READ})),
            "edit_file": ToolCaps(name="edit_file", capabilities=frozenset({EDIT})),
            "proxy_eval": ToolCaps(name="proxy_eval",
                                   capabilities=frozenset({SENSITIVE, PLAN_BLOCKED})),
        }
        self.assertTrue(_safe_to_resend("read_file", {}, caps))
        self.assertFalse(_safe_to_resend("edit_file", {}, caps))
        self.assertFalse(_safe_to_resend("proxy_eval", {}, caps))
