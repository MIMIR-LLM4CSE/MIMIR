"""A state says when it changed: the server that wrote it sends ``resources/updated``, the
harness passes the name on, and whatever draws the state reads it again."""
from __future__ import annotations

import asyncio
import os
import inspect
import types

from mcp import types as mcp_types
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connected

from mimir.client.integration.server_manager import _make_message_handler
from mimir.shared import state
from mimir.shared.responses import err, ok


def _told(server: FastMCP, calls: list[tuple[str, dict]]) -> list[list[str]]:
    """The states *server* said changed after each of *calls*, by a bare MCP client."""
    heard: list[str] = []

    async def hear(message) -> None:
        root = getattr(message, "root", None)
        if isinstance(root, mcp_types.ResourceUpdatedNotification):
            heard.append(state.name_of(str(root.params.uri)))

    async def run() -> list[list[str]]:
        out = []
        async with connected(server._mcp_server, message_handler=hear) as client:
            for tool, args in calls:
                await client.call_tool(tool, args)
                await asyncio.sleep(0.05)
                out.append(sorted(heard))
                heard.clear()
        return out
    return asyncio.run(run())


def _server() -> FastMCP:
    mcp = FastMCP("t")

    @mcp.tool()
    @state.announces(mcp, "steps", when={"op": ["open"]})
    def write(op: str = "list", fail: bool = False) -> dict:
        return err("no") if fail else ok(op=op)
    return mcp


def test_a_write_is_announced_and_a_read_or_a_failure_is_not():
    told = _told(_server(), [("write", {"op": "open"}), ("write", {}), ("write", {"op": "open", "fail": True})])
    assert told == [["steps"], [], []]


def test_a_tool_stays_as_it_was_for_its_callers():
    from mimir.servers.lab import server_lab
    assert inspect.iscoroutinefunction(server_lab.lab_map)
    assert not inspect.iscoroutinefunction(server_lab.map_state)
    # Outside a call there is no one to tell, and nothing breaks.
    assert _server()._tool_manager.get_tool("write").fn(op="open")["status"] == "ok"


def test_the_lab_says_a_request_recorded_changed_the_map(tmp_path, monkeypatch):
    from mimir.shared.bench.store import BenchStore
    monkeypatch.setenv("MCP_FILES_ROOT", str(tmp_path))
    monkeypatch.setenv("MIMIR_BENCH_DIR", str(tmp_path / "benches"))
    (tmp_path / "k.py").write_text("x = 1\n")
    config = BenchStore.at().config_path("kern")
    os.makedirs(os.path.dirname(config))
    with open(config, "w") as fh:
        fh.write('name = "kern"\n[code]\npaths = ["k.py"]\n[run]\ncmd = "python k.py"\n'
                 '[goal]\nminimize = "time_s"\n')
    from mimir.servers.lab.server_lab import mcp
    opened = {"op": "open", "name": "kern", "mode": "study", "kind": "method", "idea": "fft",
              "targets": [{"all": True}]}
    told = _told(mcp, [("lab_map", {"op": "list", "name": "kern"}), ("lab_map", opened),
                       ("lab_map", {**opened, "name": "nope"})])
    # A list writes nothing; an open on a bench that is not there fails and says nothing.
    assert told == [[], ["bench.map"], []]


def test_the_harness_passes_the_name_on_unread():
    seen: list = []
    agent = types.SimpleNamespace(host=types.SimpleNamespace(states_changed=seen.append))
    handler = _make_message_handler(agent)

    def updated(uri: str):
        return mcp_types.ServerNotification(mcp_types.ResourceUpdatedNotification(
            method="notifications/resources/updated", params=mcp_types.ResourceUpdatedNotificationParams(uri=uri)))
    asyncio.run(handler(updated("mimir://bench.map")))
    asyncio.run(handler(updated("file:///tmp/x")))
    asyncio.run(handler(RuntimeError("a transport error")))
    assert seen == [["bench.map"]]
    # A front-end that draws nothing lends no hook.
    asyncio.run(_make_message_handler(types.SimpleNamespace(host=types.SimpleNamespace(states_changed=None)))(
        updated("mimir://bench")))
