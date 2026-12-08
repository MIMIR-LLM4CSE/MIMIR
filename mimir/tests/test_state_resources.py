"""MIMIR's state as resources: servers publish data, the harness carries it unread.

What a server publishes for a frontend is a resource of a versioned schema, never a tool
the model is sent; its data holds no word for the screen; the harness reads every one
and passes it on as it came, and a message cannot attach one as context.
"""
from __future__ import annotations

import asyncio
import json
import types

from pydantic import AnyUrl

from mimir.shared import state
from mimir.tests.support.agents import fake_agent

# Words of a view: a state that holds one is laying out a screen.
VIEW_KEYS = {"lines", "label", "title", "detail", "confirm", "prompt_label", "groups", "table"}


def assert_neutral(data, where: str = "") -> None:
    """No key of *data*, at any depth, is a word of a view."""
    if isinstance(data, dict):
        for key, value in data.items():
            assert key not in VIEW_KEYS, f"{where}.{key} is a view's word"
            assert_neutral(value, f"{where}.{key}")
    elif isinstance(data, list):
        for i, value in enumerate(data):
            assert_neutral(value, f"{where}[{i}]")


async def _read(mcp, uri: str) -> dict:
    contents = list(await mcp.read_resource(AnyUrl(uri)))
    return json.loads(contents[0].content)


class TestStateUri:
    def test_args_round_trip_through_one_path_segment(self):
        uri = state.uri("code_map", root="/home/x y/p&q=1", proxies=["a", "b"], combined=True)
        segment = uri.split("://", 1)[1].split("/", 1)[1]
        assert "/" not in segment
        assert state.args_of(segment) == {"root": "/home/x y/p&q=1", "proxies": ["a", "b"],
                                          "combined": "1"}
        assert state.name_of(uri) == "code_map"

    def test_no_args_is_the_plain_uri(self):
        assert state.uri("machine", refresh=False, pick="", proxies=[]) == "mimir://machine"

    def test_one_value_of_a_list_is_still_a_list(self):
        args = state.args_of(state.uri("x", proxies=["a"]).rsplit("/", 1)[1])
        assert state.many(args, "proxies") == ["a"] and state.many({}, "proxies") == []


class TestTheMachine:
    def test_it_is_a_resource_of_its_schema_and_no_longer_a_tool(self):
        from mimir.servers.hpc import server_platform as platform
        tools = {t.name for t in asyncio.run(platform.mcp.list_tools())}
        assert "platform_panel_report" not in tools
        listed = {str(r.uri): r for r in asyncio.run(platform.mcp.list_resources())}
        assert listed["mimir://machine"].meta == {"schema": "mimir.machine/1"}
        assert listed["mimir://machine"].annotations.audience == ["user"]

    def test_it_says_the_host_as_data(self):
        from unittest import mock
        from mimir.servers.hpc import server_platform as platform
        profile = {"timestamp": "2026-12-08T10:00:00Z", "hostname": "login01",
                   "cpu": {"model": "EPYC", "arch": "x86_64", "logical_cpus": 128,
                           "sockets": "2", "cores_per_socket": "32", "threads_per_core": "2",
                           "simd": {"avx2": True, "avx512f": False}},
                   "memory": {"total_gb": 512.0},
                   "gpu": {"available": True, "vendors": ["nvidia"],
                           "devices": [{"name": "A100", "memory": "81920 MiB", "driver": "550"}]},
                   "scheduler": {"available": True, "kind": "slurm"}}
        with mock.patch.object(platform, "_panel_profile", return_value=profile):
            data = asyncio.run(_read(platform.mcp, "mimir://machine"))
        assert data["schema"] == "mimir.machine/1"
        assert data["host"] == "login01" and data["cpu"]["cores_per_socket"] == 32
        assert data["cpu"]["simd"] == ["avx2"]
        assert data["gpu"]["devices"] == [{"name": "A100", "memory": "81920 MiB"}]
        assert data["scheduler"] == {"here": True, "kind": "slurm"}
        assert_neutral(data)

    def test_a_refresh_probes_again(self):
        from unittest import mock
        from mimir.servers.hpc import server_platform as platform
        with mock.patch.object(platform, "_panel_profile", return_value={}) as probe:
            data = asyncio.run(_read(platform.mcp, state.uri("machine", refresh=True)))
        probe.assert_called_once_with(force=True)
        assert data == {"schema": "mimir.machine/1", "probed": False}


class TestTheCluster:
    def test_it_is_a_resource_of_its_schema_and_no_longer_a_tool(self):
        from mimir.servers.hpc import server_hpc as hpc
        tools = {t.name for t in asyncio.run(hpc.mcp.list_tools())}
        assert "hpc_panel_report" not in tools
        listed = {str(r.uri): r for r in asyncio.run(hpc.mcp.list_resources())}
        assert listed["mimir://cluster"].meta == {"schema": "mimir.cluster/1"}

    def test_it_says_the_clusters_as_data_with_their_actions(self):
        from unittest import mock
        from mimir.servers.hpc import panel, server_hpc as hpc
        digest = {"source": "scontrol", "degraded": "", "partitions": [{"partition": "gpu"}],
                  "left_out": {"nodes": 0, "partitions": {}},
                  "node_types": [{"arch": "x86_64", "cpus": 64, "mem_mb": 256000,
                                  "gres": "gpu:h100:4", "sockets": 2, "cores_per_socket": 32,
                                  "threads_per_core": 1, "features": "",
                                  "partitions": ["gpu"], "example_nodes": ["g1"],
                                  "nodes_total": 1}]}
        panel.forget()
        with mock.patch.object(panel, "scheduler_hosts", return_value=["far"]), \
             mock.patch.object(panel, "cluster_digest", return_value=digest), \
             mock.patch.object(panel, "cluster_load", return_value=None), \
             mock.patch.object(panel, "hardware_of", return_value={"hardware": "x86_64"}), \
             mock.patch.object(panel, "read_node_profile", return_value=None), \
             mock.patch.object(panel, "_jobs", return_value=None):
            data = asyncio.run(_read(hpc.mcp, "mimir://cluster"))
        panel.forget()
        assert data["schema"] == "mimir.cluster/1"
        [far] = data["schedulers"]
        assert far["actions"][0]["tool"] == "cluster_schedulers"
        assert far["kinds"][0]["actions"][0]["id"] == "probe"
        assert_neutral(data)


class TestTheCode:
    def test_its_architecture_and_its_map_are_states_and_no_longer_a_tool(self):
        from mimir.servers.workspace import server_code_intel as code
        tools = {t.name for t in asyncio.run(code.mcp.list_tools())}
        assert "code_map_panel_report" not in tools and "code_map" in tools
        listed = {str(r.uri): r.meta for r in asyncio.run(code.mcp.list_resources())}
        assert listed["mimir://architecture"] == {"schema": "mimir.architecture/1"}
        assert listed["mimir://code_map"] == {"schema": "mimir.code_map/1"}

    def test_another_tree_is_read_as_data(self, tmp_path):
        from mimir.servers.workspace import server_code_intel as code
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "a.py").write_text("import os\n")
        found = asyncio.run(_read(code.mcp, state.uri("architecture", root=str(tmp_path), refresh=True)))
        assert found["schema"] == "mimir.architecture/1" and found["root"] == str(tmp_path)
        assert found["files"] == 1 and found["languages"] == [{"lang": "python", "files": 1}]
        assert_neutral(found)
        whole = asyncio.run(_read(code.mcp, state.uri("code_map", root=str(tmp_path))))
        assert [f["id"] for f in whole["files"]] == ["pkg/a.py"]

    def test_a_tree_that_is_not_there_is_said_unmapped(self, tmp_path):
        from mimir.servers.workspace import server_code_intel as code
        gone = str(tmp_path / "gone")
        for name in ("architecture", "code_map"):
            found = asyncio.run(_read(code.mcp, state.uri(name, root=gone)))
            assert found == {"schema": f"mimir.{name}/1", "unmapped": gone}


class TestTheOptimisation:
    def test_its_state_and_its_steps_are_resources_and_no_longer_tools(self):
        from mimir.servers.proxy import server_proxy as proxy
        tools = {t.name for t in asyncio.run(proxy.mcp.list_tools())}
        assert not tools & {"proxy_panel_report", "proxy_code_map_steps"}
        listed = {str(r.uri): r.meta for r in asyncio.run(proxy.mcp.list_resources())}
        assert listed["mimir://optimisation"] == {"schema": "mimir.optimisation/1"}
        assert listed["mimir://optimisation.steps"] == {"schema": "mimir.optimisation.steps/1"}

    def test_a_store_s_sessions_are_read_as_data(self, tmp_path):
        from mimir.servers.proxy import server_proxy as proxy
        from mimir.servers.proxy._lib.store import Store
        from mimir.shared.atomic import write_json
        st = Store.at(str(tmp_path))
        for name in ("a", "b"):
            write_json(st.opt_config_file(name), {"proxy_name": name, "benchmark_name": "bench"})
        found = asyncio.run(_read(proxy.mcp, state.uri("optimisation", root=str(tmp_path), pick="b")))
        assert found["schema"] == "mimir.optimisation/1"
        assert [x["name"] for x in found["sessions"] if x["here"]] == ["a", "b"]
        assert (found["selected"], found["session"]["name"], found["session"]["benchmark"]) == ("b", "b", "bench")
        assert_neutral(found)


class _Session:
    """A server's session as the harness reads it: by URI, one failing on demand."""

    def __init__(self, payload: dict | None = None, boom: bool = False):
        self.payload, self.boom, self.asked = payload, boom, []

    async def read_resource(self, uri):
        self.asked.append(str(uri))
        if self.boom:
            raise RuntimeError("that server is gone")
        return types.SimpleNamespace(contents=[types.SimpleNamespace(text=json.dumps(self.payload))])


def _drain(loop, future):
    while not future.done():
        loop.run_until_complete(asyncio.sleep(0))


def _states(agent, **kwargs) -> list[dict]:
    from mimir.client.ui.ws.worker.worker import AgentWorker
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent, worker._loop = agent, loop
    future = worker.panel.state(**kwargs)
    _drain(loop, future)
    loop.close()
    return future.result(timeout=5)


class TestTheHarnessCarriesIt:
    def _agent(self, **sessions):
        resources = {
            "mimir://machine": {"name": "machine", "session": "platform", "state": "mimir.machine/1"},
            "mimir://machine/{args}": {"name": "machine", "session": "platform",
                                       "state": "mimir.machine/1", "template": True},
            "mimir://optimisation": {"name": "optimisation", "session": "proxy",
                                     "state": "mimir.optimisation/1"},
            "proxy://{name}": {"name": "session", "session": "proxy", "template": True},
        }
        return fake_agent(resources=resources, sessions=sessions)

    def test_every_state_is_read_once_and_passed_on_as_it_came(self):
        platform = _Session({"schema": "mimir.machine/1", "host": "h"})
        proxy = _Session({"schema": "mimir.optimisation/1", "sessions": []})
        found = _states(self._agent(platform=platform, proxy=proxy))
        assert platform.asked == ["mimir://machine"] and proxy.asked == ["mimir://optimisation"]
        assert sorted(found, key=lambda e: e["name"]) == [
            {"uri": "mimir://machine", "name": "machine", "schema": "mimir.machine/1",
             "data": {"schema": "mimir.machine/1", "host": "h"}},
            {"uri": "mimir://optimisation", "name": "optimisation", "schema": "mimir.optimisation/1",
             "data": {"schema": "mimir.optimisation/1", "sessions": []}}]

    def test_the_frontends_args_and_a_refresh_go_into_the_uri(self):
        platform, proxy = _Session({}), _Session({})
        _states(self._agent(platform=platform, proxy=proxy), force=True,
                reads={"optimisation": {"pick": "tiny@/scratch/p"}})
        assert platform.asked == [state.uri("machine", refresh=True)]
        assert proxy.asked == [state.uri("optimisation", pick="tiny@/scratch/p", refresh=True)]

    def test_the_servers_are_all_asked_before_any_of_them_answers(self):
        """Together, not in turn: each state is another process's, and the slow one waits on
        a scheduler. Asked one after another the drawer cost the sum of those waits."""
        from mimir.client.ui.ws.worker.worker import AgentWorker
        loop = asyncio.new_event_loop()
        release = loop.create_future()
        started: list[str] = []

        class Held(_Session):
            async def read_resource(self, uri):
                started.append(str(uri))
                await release             # nobody answers until everyone has asked
                return await super().read_resource(uri)

        worker = AgentWorker("test-model", start=False)
        worker._agent = self._agent(platform=Held({}), proxy=Held({}))
        worker._loop = loop
        future = worker.panel.state()
        while len(started) < 2:
            loop.run_until_complete(asyncio.sleep(0))
        release.set_result(None)
        _drain(loop, future)
        loop.close()
        assert len(future.result(timeout=5)) == 2

    def test_a_server_that_cannot_answer_costs_its_own_state(self):
        found = _states(self._agent(platform=_Session(boom=True), proxy=_Session({"a": 1})))
        assert [e["name"] for e in found] == ["optimisation"]

    def test_a_state_the_frontend_draws_elsewhere_is_not_read_for_the_drawer(self):
        platform, proxy = _Session({}), _Session({})
        found = _states(self._agent(platform=platform, proxy=proxy), skip=["optimisation"])
        assert [e["name"] for e in found] == ["machine"] and proxy.asked == []

    def test_a_message_cannot_attach_a_state(self):
        from mimir.client.context.resource_context import attachable
        assert list(attachable(self._agent().resources)) == ["proxy://{name}"]

    def test_registration_marks_a_state_by_its_schema(self):
        from mimir.client.integration.server_manager import register_resources
        from mimir.servers.hpc import server_platform as platform

        class Listing:
            async def list_resources(self):
                return types.SimpleNamespace(resources=await platform.mcp.list_resources())

            async def list_resource_templates(self):
                return types.SimpleNamespace(resourceTemplates=await platform.mcp.list_resource_templates())

        agent = fake_agent(resources={})
        asyncio.run(register_resources(agent=agent, name="platform", session=Listing()))
        assert agent.resources["mimir://machine"]["state"] == "mimir.machine/1"
        assert agent.resources["mimir://machine/{args}"]["state"] == "mimir.machine/1"
