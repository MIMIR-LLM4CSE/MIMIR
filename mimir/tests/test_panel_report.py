"""The scientific-computing panel: who fills it, and how the client asks.

The panel shows what is specific to this work — the optimisation in progress, the
machine, the sub-agents, the runs still going. Two of those sections are the client's
own; the rest are filled by the servers that own the facts, asked by capability so a
plugin server's section appears without a client edit.
"""
from __future__ import annotations

from mimir.tests.support.modules import spec_for
import asyncio
import importlib.util
import os
import json
import types
from pathlib import Path
from unittest import mock
from mimir.tests.support.agents import fake_agent


SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"


def _load(name: str, path: Path):
    """Load one server module by path, as its own subprocess would."""
    spec = spec_for(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(hpc, **kwargs) -> dict:
    return asyncio.run(hpc.hpc_panel_report(**kwargs))

from mimir.shared.cluster import site as cluster_site
from mimir.servers.hpc import panel

from mimir.client.tools.capabilities import PANEL_REPORT, ToolCaps, panel_sections
from mimir.client.core.turn_state import TurnState


def _mcp(payload: dict) -> types.SimpleNamespace:
    """A tool result as an MCP session returns it: one text block carrying the JSON."""
    return types.SimpleNamespace(content=[types.SimpleNamespace(text=json.dumps(payload))])


def _caps(**specs) -> dict[str, ToolCaps]:
    return {
        name: ToolCaps(name=name, capabilities=frozenset({PANEL_REPORT}), panel=spec)
        for name, spec in specs.items()
    }


class TestDeclaredSections:
    def test_sections_come_back_in_the_order_they_declared(self):
        caps = _caps(
            machine={"section": "Machine", "order": 40},
            optimisation={"section": "Optimisation", "order": 20},
        )
        assert [name for name, _ in panel_sections(caps)] == ["optimisation", "machine"]

    def test_a_tool_without_the_capability_fills_nothing(self):
        caps = {"other": ToolCaps(name="other", panel={"section": "Machine"})}
        assert panel_sections(caps) == []

    def test_a_declaration_without_a_section_is_ignored(self):
        caps = _caps(vague={"order": 10})
        assert panel_sections(caps) == []

    def test_the_call_arguments_travel_with_the_section(self):
        caps = _caps(status={"section": "Optimisation", "args": {"op": "status"}})
        assert panel_sections(caps)[0][1]["args"] == {"op": "status"}

    def test_a_caching_tool_names_the_argument_that_bypasses_its_cache(self):
        """So the client can tell a reader's press apart from a timer's tick."""
        caps = _caps(cluster={"section": "Cluster", "refresh_arg": "refresh"})
        assert panel_sections(caps)[0][1]["refresh_arg"] == "refresh"


class TestTheServersThatFillIt:
    """The two first-party sections, read off the real declarations."""

    def _declared(self):
        from mimir.tests.support import golden_caps as golden
        return golden.build_declared_registry()

    def test_the_proxy_and_the_platform_each_own_a_section(self):
        sections = dict(panel_sections(self._declared()))
        by_section = {spec["section"] for spec in sections.values()}
        assert {"Optimisation", "Machine"} <= by_section

    def test_the_optimisation_section_takes_the_readers_pick_of_proxy(self):
        sections = dict(panel_sections(self._declared()))
        spec = next(s for s in sections.values() if s["section"] == "Optimisation")
        assert spec["choice_arg"] == "pick"

    def test_every_panel_tool_is_read_only(self):
        """The panel is a drawer the user opens, not a step the agent takes."""
        declared = self._declared()
        for name, _ in panel_sections(declared):
            caps = declared[name].capabilities
            assert "plan_blocked" not in caps and "code_exec" not in caps, name


def _drain(loop, future):
    """Turn the loop until the panel's coroutine is done.

    It asks every server at once, so it yields once per section rather than once in
    total; a single tick of the loop would read a half-filled list.
    """
    import asyncio
    while not future.done():
        loop.run_until_complete(asyncio.sleep(0))


def test_the_worker_asks_by_capability_and_survives_a_silent_server(monkeypatch):
    """One server that cannot answer costs its own section, never the panel."""
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    class Connection:
        def __init__(self, payload=None, boom=False):
            self.payload, self.boom = payload, boom

        async def call_tool(self, tool, args):
            if self.boom:
                raise RuntimeError("that server is gone")
            return _mcp({"title": "Optimisation",
                         "lines": [{"label": "state", "value": "running"}]})

    agent = fake_agent(
        tool_caps=_caps(good={"section": "Optimisation", "order": 10},
                        bad={"section": "Machine", "order": 20}),
        tool_owner={"good": "proxy", "bad": "platform"},
        sessions={"proxy": Connection(payload="x"), "platform": Connection(boom=True)},turn=TurnState())
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop

    future = worker.panel.sections()
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()

    assert [s["section"] for s in sections] == ["Optimisation"]
    assert sections[0]["lines"] == [{"label": "state", "value": "running"}]


def test_the_servers_are_all_asked_before_any_of_them_answers():
    """Together, not in turn — and still in the declared order on the way out.

    Each section is owned by a different process, and the slow ones are slow because
    they are waiting on a scheduler. Asked one after another the drawer cost the sum
    of those waits; asked at once it costs the longest of them.
    """
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    started: list[str] = []
    release = []

    class Connection:
        async def call_tool(self, tool, args):
            started.append(tool)
            await release[0]          # nobody answers until everyone has asked
            return _mcp({"lines": [{"label": "l", "value": "v"}]})

    agent = fake_agent(
        tool_caps=_caps(machine={"section": "Machine", "order": 10},
                        cluster={"section": "Cluster", "order": 20},
                        proxy={"section": "Optimisation", "order": 30}),
        tool_owner={"machine": "platform", "cluster": "hpc", "proxy": "proxy"},
        sessions={"platform": Connection(), "hpc": Connection(), "proxy": Connection()},turn=TurnState())
    loop = asyncio.new_event_loop()
    release.append(loop.create_future())
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop

    future = worker.panel.sections()
    while len(started) < 3:
        loop.run_until_complete(asyncio.sleep(0))
    release[0].set_result(None)
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()

    assert started == ["machine", "cluster", "proxy"]
    assert [s["section"] for s in sections] == ["Machine", "Cluster", "Optimisation"]


def test_only_the_readers_own_refresh_reaches_past_a_servers_cache(monkeypatch):
    """A section that costs an ``sinfo`` is served from a cache, which is what makes a
    panel on a timer affordable — and what made pressing ⟳ hand back the page just
    read. The tool that caches names the argument meaning "read it again"; the client
    sets it for that press and for nothing else.
    """
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    seen: list[dict] = []

    class Connection:
        async def call_tool(self, tool, args):
            seen.append({"tool": tool, **args})
            return _mcp({"lines": [{"label": "l", "value": "v"}]})

    agent = fake_agent(
        tool_caps=_caps(cluster={"section": "Cluster", "order": 10,
                                 "refresh_arg": "refresh"},
                        machine={"section": "Machine", "order": 20}),
        tool_owner={"cluster": "hpc", "machine": "platform"},
        sessions={"hpc": Connection(), "platform": Connection()},turn=TurnState())
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop

    for force in (False, True):
        future = worker.panel.sections(force=force)
        _drain(loop, future)
        future.result(timeout=5)
    loop.close()

    assert seen == [
        {"tool": "cluster"},
        {"tool": "machine"},
        {"tool": "cluster", "refresh": True},
        # Never invented for a tool that did not declare it: an unexpected argument
        # costs that server its whole section.
        {"tool": "machine"},
    ]


def test_the_readers_pick_reaches_only_the_section_that_offers_one():
    """Which proxy the Optimisation section shows is the reader's: the pick travels as the
    argument the tool declared, to that section alone, and the choice comes back unread."""
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    seen: list[dict] = []
    choice = {"label": "proxy", "value": "b", "options": [{"value": "", "label": "follow"}]}

    class Connection:
        async def call_tool(self, tool, args):
            seen.append({"tool": tool, **args})
            return _mcp({"lines": [{"label": "l", "value": "v"}], "choice": choice})

    agent = fake_agent(
        tool_caps=_caps(optim={"section": "Optimisation", "order": 10, "choice_arg": "proxy_name"},
                        machine={"section": "Machine", "order": 20, "choice_arg": "x"}),
        tool_owner={"optim": "proxy", "machine": "platform"},
        sessions={"proxy": Connection(), "platform": Connection()}, turn=TurnState())
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop

    sections = []
    for choices in (None, {"Optimisation": "b"}):
        future = worker.panel.sections(choices=choices)
        _drain(loop, future)
        sections = future.result(timeout=5)
    loop.close()

    assert seen == [{"tool": "optim"}, {"tool": "machine"},
                    {"tool": "optim", "proxy_name": "b"}, {"tool": "machine"}]
    assert sections[0]["choice"] == choice


def test_a_refresh_drops_the_digest_that_outlives_every_other_cache():
    """The one cache a timer can never clear.

    A scheduler's digest is memoised for the life of the server process, so a cluster
    that was unreachable at startup — or a partition added since — stays invisible
    until something drops it. That is what the reader's ⟳ is for.
    """
    hpc = _load("server_hpc_refresh", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    forgotten: list = []

    with mock.patch.object(panel, "forget_cluster_digest",
                           side_effect=lambda *a: forgotten.append(a)), \
         mock.patch.object(panel, "scheduler_hosts", return_value=[]), \
         mock.patch.object(panel, "_queue_line", return_value=None):
        with mock.patch.object(panel, "_host_tree", return_value=[{"id": "host:stale"}]):
            _report(hpc)
        with mock.patch.object(panel, "_host_tree", return_value=[{"id": "host:fresh"}]):
            held = _report(hpc)
            assert held["groups"] == [{"id": "host:stale"}]      # the timer's answer
            asked = _report(hpc, refresh=True)

    assert asked["groups"] == [{"id": "host:fresh"}]
    assert forgotten == [()]                                  # every host, not one


def test_a_profile_landing_shows_without_a_refresh(tmp_path):
    """A node profiled during a turn reaches the timer's answer, not only ⟳'s."""
    hpc = _load("server_hpc_profile_lands", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    host_dir = tmp_path / "local"
    host_dir.mkdir()

    with mock.patch.object(panel, "scheduler_hosts", return_value=[""]), \
         mock.patch.object(panel, "profile_host_dir", return_value=str(host_dir)), \
         mock.patch.object(panel, "_queue_line", return_value=None):
        with mock.patch.object(panel, "_host_tree", return_value=[{"id": "before"}]):
            assert _report(hpc)["groups"] == [{"id": "before"}]
        (host_dir / "n01.json").write_text("{}")
        os.utime(host_dir, ns=(0, os.stat(host_dir).st_mtime_ns + 10**9))
        with mock.patch.object(panel, "_host_tree", return_value=[{"id": "after"}]):
            assert _report(hpc)["groups"] == [{"id": "after"}]


def test_a_host_that_did_not_answer_is_asked_again_soon():
    hpc = _load("server_hpc_retry", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    with mock.patch.object(panel, "scheduler_hosts", return_value=[]), \
         mock.patch.object(panel, "_queue_line", return_value=None):
        with mock.patch.object(panel, "_host_tree",
                               return_value=[{"id": "h", "state": "warn"}]):
            _report(hpc)
        panel._CACHE["hosts"]["at"] -= panel._LOAD_TTL_SECS + 1
        with mock.patch.object(panel, "_host_tree", return_value=[{"id": "h"}]):
            assert _report(hpc)["groups"] == [{"id": "h"}]


def test_a_server_with_nothing_to_say_gets_no_heading():
    """A section with neither lines nor detail gets no heading; one that says it has nothing
    (in ``detail``) still appears.
    """
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    payloads = {
        "empty": {"title": "Cluster", "lines": []},
        "spoken_for": {"title": "Optimisation", "lines": [],
                       "detail": "No optimisation session in this workspace."},
    }

    class Connection:
        def __init__(self, tool):
            self.tool = tool

        async def call_tool(self, tool, args):
            return _mcp(payloads[self.tool])

    agent = fake_agent(
        tool_caps=_caps(empty={"section": "Cluster", "order": 10},
                        spoken_for={"section": "Optimisation", "order": 20}),
        tool_owner={"empty": "hpc", "spoken_for": "proxy"},
        sessions={"hpc": Connection("empty"), "proxy": Connection("spoken_for")},turn=TurnState())
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop

    future = worker.panel.sections()
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()

    assert [s["section"] for s in sections] == ["Optimisation"]


def test_a_section_that_only_has_groups_is_kept():
    """A tree is something to say, even with no lines beside it.

    The drop rule exists so a facility this machine does not have grows no heading; a
    server answering with a nested shape and nothing flat is the opposite case.
    """
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker

    payload = {"title": "Cluster", "lines": [],
               "groups": [{"id": "host:local", "label": "local"}]}

    class Connection:
        async def call_tool(self, tool, args):
            return _mcp(payload)

    agent = fake_agent(
        tool_caps=_caps(tree={"section": "Cluster", "order": 10}),
        tool_owner={"tree": "hpc"},
        sessions={"hpc": Connection()},turn=TurnState())
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop
    future = worker.panel.sections()
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()

    assert [s["section"] for s in sections] == ["Cluster"]
    # Passed through unread: this end renders what the server chose to say.
    assert sections[0]["groups"] == payload["groups"]


_DIGEST = {
    "scheduler": "hpc1", "built_at": "2026-10-13T00:00:00Z", "source": "scontrol",
    "signature": "abc", "degraded": "",
    "partitions": [{"partition": "gpu"}, {"partition": "cpu"}],
    "left_out": {"nodes": 3, "partitions": {"admin": "root only"}},
    "node_types": [{"arch": "x86_64", "cpus": 64, "mem_mb": 515000,
                    "gres": "gpu:a100:4", "sockets": 2, "cores_per_socket": 32,
                    "threads_per_core": 1, "features": "avx512,ib",
                    "partitions": ["gpu"], "example_nodes": ["gpu001", "gpu002"],
                    "nodes_total": 10}],
}

_SILENT_DIGEST = {"scheduler": "hpc2", "built_at": "", "source": "", "signature": "",
                  "degraded": "", "partitions": [], "node_types": [],
                  "left_out": {"nodes": 0, "partitions": {}}}


def _gpu_node(name, state="IDLE", cpus_alloc=0, gpus_alloc=0):
    kind = _DIGEST["node_types"][0]
    return {**{k: kind[k] for k in ("arch", "cpus", "mem_mb", "gres", "sockets",
                                     "cores_per_socket", "threads_per_core", "features")},
            "node": name, "state": state, "partitions": ["gpu"],
            "cpus_allocated": cpus_alloc, "mem_alloc_mb": 0,
            "gpus": 4, "gpus_allocated": gpus_alloc}


# Ten nodes of the kind: two idle, six full, one half used, one drained.
_LOAD = {"source": "scontrol", "read_at": "2026-10-13T09:41:00Z",
         "nodes": ([_gpu_node(f"gpu00{i}") for i in (1, 2)]
                   + [_gpu_node(f"gpu0{i:02d}", "ALLOCATED", 64, 4) for i in range(3, 9)]
                   + [_gpu_node("gpu009", "MIXED", 32, 2),
                      _gpu_node("gpu010", "IDLE+DRAIN")]),
         "queue": {"gpu": {"running": 7, "waiting": 3, "waiting_cpus": 96,
                           "waiting_gpus": 6, "held": 1}}}


def _tree(hosts, digests, profiles=None, loads=None):
    """Build the host tree against canned digests, loads and profiles — no scheduler is asked."""
    panel.forget()
    with mock.patch.object(panel, "scheduler_hosts", return_value=hosts), \
         mock.patch.object(panel, "cluster_digest", side_effect=lambda h: digests[h]), \
         mock.patch.object(panel, "cluster_load",
                           side_effect=lambda h, usable=None: (loads or {}).get(h, _LOAD)), \
         mock.patch.object(panel, "read_node_profile",
                           side_effect=lambda node, host: (profiles or {}).get(node)):
        return panel._host_tree()


def test_every_scheduler_that_answered_is_in_the_tree():
    tree = _tree(["", "hpc1"], {"": _DIGEST, "hpc1": _DIGEST})
    assert [g["label"] for g in tree] == ["local", "hpc1"]
    assert [g["local"] for g in tree] == [True, False]


def test_the_schedulers_are_all_reached_at_once():
    """A digest this workspace does not hold yet is an ssh away, and the wait is the
    cluster's, not this process's. Three of them one after another is three waits for
    a reader who asked one question."""
    import threading
    panel.forget()
    hosts = ["hpc1", "hpc2", "hpc3"]
    barrier = threading.Barrier(len(hosts), timeout=5)
    probed: set[str] = set()

    def _slow(host):
        if host not in probed:        # the first ask per host is the one that reaches
            barrier.wait()            # raises unless all three are inside at once
            probed.add(host)
        return _DIGEST

    with mock.patch.object(panel, "scheduler_hosts", return_value=hosts), \
         mock.patch.object(panel, "cluster_digest", side_effect=_slow), \
         mock.patch.object(panel, "cluster_load", return_value=None), \
         mock.patch.object(panel, "read_node_profile", return_value=None):
        tree = panel._host_tree()
    assert [g["label"] for g in tree] == hosts


def test_a_host_that_could_not_be_read_is_left_out():
    """A name that never answered may not be a cluster at all: it gets no row."""
    tree = _tree(["hpc1", "hpc2"], {"hpc1": _DIGEST, "hpc2": _SILENT_DIGEST})
    assert [g["label"] for g in tree] == ["hpc1"]


def test_a_remote_cluster_offers_to_be_forgotten_and_the_local_one_does_not():
    local, remote = _tree(["", "hpc1"], {"": _DIGEST, "hpc1": _DIGEST})
    assert "call" not in local
    assert remote["call"]["tool"] == "cluster_schedulers"
    assert remote["call"]["args"] == {"forget": "hpc1"}
    assert "node profiles" in remote["call"]["confirm"]


def test_forgetting_a_cluster_drops_its_record_its_digest_and_its_profiles(tmp_path):
    hpc = _load("server_hpc_forget", SERVERS_DIR / "hpc" / "server_hpc.py")
    host_dir = tmp_path / "hpc1"
    host_dir.mkdir()
    (host_dir / "n01.json").write_text("{}")
    panel._CACHE["load:hpc1"] = {"at": 0, "value": {}}
    panel._CACHE["load:hpc2"] = {"at": 0, "value": {}}
    with mock.patch.object(hpc.cluster_site, "forget_host", return_value=True) as dropped, \
         mock.patch.object(hpc.cluster_reads, "forget_cluster_digest") as digest, \
         mock.patch.object(hpc.cluster_site, "hosts", return_value=[]), \
         mock.patch.object(hpc.node_profiles, "profile_host_dir",
                           return_value=str(host_dir)):
        payload = hpc.cluster_schedulers(forget="hpc1")
    assert payload["dropped"]["note"] == "hpc1 dropped."
    dropped.assert_called_once_with("hpc1")
    digest.assert_called_once_with("hpc1")
    assert not host_dir.exists()
    assert "load:hpc1" not in panel._CACHE and "load:hpc2" in panel._CACHE
    panel.forget()


def test_a_node_kind_is_named_by_what_it_is_and_lists_its_specs():
    """A kind is picked by its GPUs and its size; the node names are a line inside."""
    kind = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["groups"][0]["groups"][0]
    assert kind["label"] == "gpu — 4× a100 · 64 CPUs · 503 GB"
    assert kind["nodes"] == ["gpu001", "gpu002"]
    values = {line["label"]: line["value"] for line in kind["lines"]}
    assert values["nodes"] == "gpu001, gpu002 +8"
    assert values["cpu"] == "x86_64 · 2 × 32 cores"
    assert values["gpu memory"] == "unknown until a node is profiled"
    assert values["partitions"] == "gpu"
    assert values["features"] == "avx512,ib"


def test_a_kind_says_what_is_free_on_it_now():
    """Drained nodes are counted, never offered; a full node's cores are not room."""
    kind = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["groups"][0]["groups"][0]
    assert kind["value"] == "2 / 9 idle"
    values = {line["label"]: line["value"] for line in kind["lines"]}
    assert values["free"] == "2 / 9 nodes · 160 CPUs · 10 GPUs · 1 down"


def test_a_cluster_lays_its_partitions_out_as_a_table():
    """One row per usable partition, crossed with what squeue says waits for it."""
    host = _tree(["hpc1"], {"hpc1": _DIGEST})[0]
    assert host["value"] == "160 CPUs · 10 GPUs free"
    assert host["table"] == {
        "columns": ["Partition", "Idle nodes", "Free CPUs", "Free GPUs", "Waiting"],
        # "cpu" has no node of its own here, so it has no row.
        "rows": [["gpu", "2 / 9", "160", "10", "3"]]}
    assert "09:41" in host["detail"] and "all users" in host["detail"]


def test_the_kinds_sit_under_a_heading_of_their_own():
    """The hardware is not more of the table: it is said to be the machine types."""
    [heading] = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["groups"]
    assert heading["label"] == "Machine types"
    assert heading["value"] == "1 kind"
    assert heading["id"] == "host:hpc1/kinds"


def test_a_kind_spread_over_many_partitions_names_the_first_two():
    many = {**_DIGEST, "node_types": [{**_DIGEST["node_types"][0],
                                       "partitions": ["gpu", "cpu", "a", "b"]}]}
    kind = _tree(["hpc1"], {"hpc1": many})[0]["groups"][0]["groups"][0]
    assert kind["label"].startswith("gpu, cpu +2 — ")


def test_a_queue_that_did_not_answer_is_a_question_mark_not_a_zero():
    host = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": {**_LOAD, "queue": None}})[0]
    assert host["table"]["rows"][0][-1] == "?"
    assert "The queue did not answer" in host["detail"]


def test_what_the_tree_leaves_out_is_said():
    """A node missing from the drawer reads as left out, not as unseen."""
    host = _tree(["hpc1"], {"hpc1": _DIGEST})[0]
    values = {line["label"]: line["value"] for line in host["lines"]}
    assert values["hidden"] == ("3 nodes outside your partitions (admin: root only) · "
                                "1 node down, drained or reserved")


def test_a_site_that_hides_other_users_jobs_says_the_queue_is_only_yours():
    private = {**_DIGEST, "private_jobs": True}
    host = _tree(["hpc1"], {"hpc1": private})[0]
    [line] = [line for line in host["lines"] if line["label"] == "waiting"]
    assert line["state"] == "warn"
    assert "your own jobs only" in line["value"] and "PrivateData=jobs" in line["value"]
    assert "your jobs" in host["detail"]
    assert all(line["label"] != "waiting"
               for line in _tree(["hpc1"], {"hpc1": _DIGEST})[0]["lines"])


def test_a_kind_with_no_node_in_service_is_left_out():
    down = {**_LOAD, "nodes": [_gpu_node("gpu001", "DOWN*"), _gpu_node("gpu002", "DRAINED")]}
    host = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": down})[0]
    assert "groups" not in host
    assert host["value"] == "out of service"
    assert host["table"]["rows"] == [["gpu", "0 / 0", "0", "–", "3"]]


def test_a_load_that_did_not_answer_keeps_the_hardware():
    host = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": None})[0]
    kind = host["groups"][0]["groups"][0]
    assert kind["label"] == "gpu — 4× a100 · 64 CPUs · 503 GB"
    assert "value" not in kind
    assert "table" not in host
    assert any(line["label"] == "free" and line["state"] == "warn" for line in host["lines"])


def test_an_unprofiled_kind_offers_the_request_that_would_fix_it_and_says_nothing_else():
    """An unprofiled kind shows the server-written request in its row, and no badge."""
    kind = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["groups"][0]["groups"][0]
    assert "state" not in kind
    assert kind["action"]["kind"] == "probe"
    assert "'hpc1'" in kind["action"]["prompt"]
    assert "'gpu'" in kind["action"]["prompt"]


def test_a_profiled_kind_carries_what_only_the_node_could_say():
    """Slurm reports cores and memory but never the CPU model, the vector ISA or the
    name -march=native resolves to. That is the whole reason a probe exists."""
    profile = {"node": "gpu001", "probed_at": "2026-10-02", "partial": False,
               "profile": {"cpu": {"model": "AMD EPYC 7763",
                                   "simd": {"avx2": True, "avx512f": True}},
                           "march": {"native": "znver3"},
                           "os": {"id": "rhel", "version": "8.10", "glibc": "2.28"},
                           "gpu": {"devices": [{"name": "A100", "memory": "81920 MiB",
                                                "compute_cap": "8.0"}]}}}
    kind = _tree(["hpc1"], {"hpc1": _DIGEST}, {"gpu001": profile})[0]["groups"][0]["groups"][0]
    values = {line["label"]: line["value"] for line in kind["lines"]}
    assert values["cpu model"] == "AMD EPYC 7763"
    assert values["-march=native"] == "znver3"
    assert values["os"] == "rhel 8.10 · glibc 2.28"
    assert values["compute capability"] == "8.0"
    assert values["gpu memory"] == "80 GB per GPU"
    assert "Profiled on gpu001, 2026-10-02" in kind["detail"]
    assert "action" not in kind          # nothing left to ask for
    assert kind.get("state") != "warn"


def test_a_kinds_id_is_the_same_on_the_next_refresh():
    """The panel's open rows are keyed on it. A tree that re-identified its rows every
    poll would collapse under whoever was reading it."""
    first = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["groups"][0]["groups"][0]["id"]
    shuffled = {**_DIGEST, "node_types": [dict(reversed(list(
        _DIGEST["node_types"][0].items())))]}
    second = _tree(["hpc1"], {"hpc1": shuffled})[0]["groups"][0]["groups"][0]["id"]
    assert first == second


def _sections_with_hosts():
    return [{"section": "Cluster", "title": "Cluster", "lines": [], "detail": "",
             "groups": [
                 {"id": "host:local", "label": "local", "host": "local", "local": True,
                  "groups": [{"id": "host:local/kind:aa", "label": "64 cpus",
                              "nodes": ["cpu001", "cpu002"]}]},
                 {"id": "host:hpc1", "label": "hpc1", "host": "hpc1", "local": False,
                  "groups": [{"id": "host:hpc1/kind:bb", "label": "4× a100",
                              "nodes": ["gpu001", "gpu007"]}]},
             ]}]


def test_the_panel_runs_only_the_calls_its_rows_offered():
    from mimir.client.ui.ws.connection.panel_runs import offered_calls
    call = {"label": "Forget", "tool": "cluster_schedulers", "args": {"forget": "hpc1"}}
    sections = [{"groups": [{"id": "host:hpc1", "call": call,
                             "groups": [{"id": "k", "call": {"tool": "t", "args": {}}}]}]}]
    assert offered_calls(sections) == {
        json.dumps(["cluster_schedulers", {"forget": "hpc1"}], sort_keys=True),
        json.dumps(["t", {}], sort_keys=True),
    }
    assert offered_calls([{"groups": [{"id": "x"}]}]) == set()


def test_a_shell_run_lands_on_this_machine():
    """It has no scheduler to name, which is exactly what says it is here."""
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    run = {"job_key": "k1", "kind": "shell-command", "state": "running",
           "pid": 4242, "command": "make -j64", "origin": {"kind": "main"}}
    sections, unplaced = attach_runs(_sections_with_hosts(), [run])
    hosts = {g["label"]: g for g in sections[0]["groups"]}
    assert [b["job_key"] for b in hosts["local"]["badges"]] == ["k1"]
    assert "badges" not in hosts["hpc1"]
    assert hosts["local"]["badges"][0]["pid"] == 4242
    assert unplaced == []


def test_a_cluster_run_lands_on_its_host_and_on_its_node():
    """Two questions, two places: which cluster is busy, and which machine is."""
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    run = {"job_key": "15306620", "kind": "batch-job", "state": "running",
           "scheduler": "hpc1", "nodes": ["gpu007"], "job_id": "15306620"}
    sections, unplaced = attach_runs(_sections_with_hosts(), [run])
    hosts = {g["label"]: g for g in sections[0]["groups"]}
    assert [b["job_key"] for b in hosts["hpc1"]["badges"]] == ["15306620"]
    assert [b["job_key"] for b in hosts["hpc1"]["groups"][0]["badges"]] == ["15306620"]
    assert "badges" not in hosts["local"]
    assert unplaced == []


def test_a_run_lands_on_a_kind_under_a_heading():
    """The tree is the server's: a kind one level further down still gets its badge."""
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    sections = _sections_with_hosts()
    hpc1 = sections[0]["groups"][1]
    hpc1["groups"] = [{"id": "host:hpc1/kinds", "label": "Machine types",
                       "groups": hpc1["groups"]}]
    run = {"job_key": "j1", "state": "running", "scheduler": "hpc1", "nodes": ["gpu007"]}
    attach_runs(sections, [run])
    assert [b["job_key"] for b in hpc1["groups"][0]["groups"][0]["badges"]] == ["j1"]
    assert "badges" not in hpc1["groups"][0]


def test_a_run_on_a_node_outside_the_sample_still_lands_on_its_host():
    """A node kind lists an example of its nodes, not all of them.

    The host row is the one that must never miss a run; which kind of machine it got is
    a detail the run itself carries.
    """
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    run = {"job_key": "j9", "state": "running", "scheduler": "hpc1",
           "nodes": ["gpu042"]}
    sections, _ = attach_runs(_sections_with_hosts(), [run])
    hpc1 = sections[0]["groups"][1]
    assert [b["job_key"] for b in hpc1["badges"]] == ["j9"]
    assert "badges" not in hpc1["groups"][0]


def test_a_run_on_an_unknown_scheduler_is_still_shown_somewhere():
    """Unplaced, not dropped: a run the user cannot see is the worse failure."""
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    run = {"job_key": "j7", "state": "running", "scheduler": "hpc9"}
    sections, unplaced = attach_runs(_sections_with_hosts(), [run])
    assert all("badges" not in g for g in sections[0]["groups"])
    assert [r["job_key"] for r in unplaced] == ["j7"]


def test_a_badge_says_on_which_partition_the_run_is():
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    run = {"job_key": "j1", "state": "pending", "scheduler": "hpc1",
           "partitions": ["gpu", "gpu_long"], "job_id": "j1"}
    sections, _ = attach_runs(_sections_with_hosts(), [run])
    assert sections[0]["groups"][1]["badges"][0]["partitions"] == ["gpu", "gpu_long"]


def test_a_badge_says_which_agent_launched_the_run():
    """A job on a node is worth little to read if it does not say whose."""
    from mimir.client.ui.ws.connection.panel_runs import attach_runs
    origin = {"kind": "subagent", "label": "port the solver to AVX-512",
              "session": "parent/subagents/sub-1a2b"}
    run = {"job_key": "k1", "state": "running", "origin": origin}
    sections, _ = attach_runs(_sections_with_hosts(), [run])
    assert sections[0]["groups"][0]["badges"][0]["origin"] == origin


def test_the_worker_reports_what_its_poll_learned():
    """``watched_runs`` keeps the status the watcher already held.

    Where a run is and how far it has got were read on every tick and then dropped on
    the way out, so the panel could only ever say that something was running.
    """
    from mimir.client.query_engine.jobs import Watch as _Watch
    from mimir.client.ui.ws.worker.worker import AgentWorker

    class _Task:
        @staticmethod
        def done():
            return False

    worker = AgentWorker("test-model", start=False)

    worker.jobs.watches = {"15306620": _Watch(
        _Task(),
        {"job_key": "15306620", "kind": "batch-job", "server": "hpc",
         "origin": {"kind": "main", "label": "", "session": "s1"}},
    )}
    worker.jobs.watches["15306620"].status = {
        "state": "running", "phase": "linking", "percent": 62,
        "scheduler": "hpc1", "nodes": ["gpu007"], "at": 1234.5,
    }
    run = worker.watched_runs()[0]
    assert run["nodes"] == ["gpu007"]
    assert run["scheduler"] == "hpc1"
    assert run["percent"] == 62
    assert run["origin"]["session"] == "s1"
    # A monotonic clock reading means nothing outside this process.
    assert "at" not in run


def test_the_sections_read_from_the_machine_outwards():
    """This host, the clusters it reaches, the code, then what is being optimised in it.

    Nearest first. The machine section is the one that is always there and always cheap,
    so the drawer says something true before any scheduler has been asked anything; the
    optimisation is last because it is the section a workspace most often has none of.
    """
    from mimir.tests.support import golden_caps as golden
    declared = panel_sections(golden.build_declared_registry())
    assert [spec["section"] for _, spec in declared] == [
        "Machine", "Cluster", "Architecture", "Optimisation"]


def test_a_host_without_a_scheduler_reports_no_cluster_at_all():
    """Not an error and not a row saying "unavailable" — nothing.

    The client drops a section with neither lines nor detail, so a laptop does not grow
    an empty cluster panel.
    """
    hpc = _load("server_hpc_panel", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    # Both halves have to be silent for the section to be. The scheduler inventory is
    # its own question — a workspace can have registered a cluster over ssh while the
    # machine the panel runs on has no Slurm at all — so it is emptied explicitly
    # rather than left to whatever this test host happens to have installed.
    with mock.patch.object(hpc.cli, "run_bash",
                           return_value={"status": "error", "error": "no sinfo here"}), \
         mock.patch.object(panel, "scheduler_hosts", return_value=[]):
        out = _report(hpc)
    assert out["status"] == "ok"
    assert out["lines"] == []
    assert not out.get("groups")
    assert not out.get("detail")


def test_the_section_s_own_line_is_the_user_s_queue():
    hpc = _load("server_hpc_panel2", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()

    # Every read names the scheduler it went to, so the stub takes the host and one
    # scheduler is forced: the probe is a fact about the developer's machine, and the
    # panel asks the real resolution, which with nothing reachable refuses.
    def _bash(cmd, timeout, stdin=None, *, host=""):
        if cmd.startswith("squeue"):
            return {"status": "ok", "stdout": "1|me|RUNNING|1:00|2:00|1|n1|a\n"
                                              "2|me|PENDING|0:00|2:00|1|(Prio)|b\n"}
        return {"status": "ok", "stdout": "gpu|up|1-00|4|idle|32|64000\n"
                                          "gpu|up|1-00|6|alloc|32|64000\n"}

    with mock.patch.object(hpc.cli, "run_bash", _bash), \
            mock.patch.object(cluster_site, "_LOCAL_KIND", "slurm"), \
            mock.patch.object(hpc.cluster_site, "recorded_jobs", return_value={}), \
            mock.patch.object(panel, "_host_tree", return_value=[]):
        out = _report(hpc)
    values = {line["label"]: line["value"] for line in out["lines"]}
    assert values["your jobs"] == "1 pending, 1 running"
    # The room is per scheduler, in its own row: none at the top of the section.
    assert list(values) == ["your jobs"]


def _proxy():
    from mimir.servers.proxy._ops import panel as proxy_panel
    return proxy_panel


def test_a_session_pinned_elsewhere_says_so_before_the_run_not_after():
    """The "incomparable" verdict arrives after the build, the measurement and the
    wait. The same comparison costs nothing before any of it."""
    proxy = _proxy()
    with mock.patch.object(proxy, "_this_machine",
                           return_value={"machine_signature": "here", "host": "login01"}):
        lines = proxy.comparability_lines(
            {"machine": {"machine_signature": "elsewhere", "host": "node042"}}, "time_s")
    assert lines[0] == {"label": "measured on", "value": "node042"}
    assert lines[1]["state"] == "warn"
    assert "incomparable" in lines[1]["value"]


def test_a_session_pinned_here_raises_nothing():
    proxy = _proxy()
    with mock.patch.object(proxy, "_this_machine",
                           return_value={"machine_signature": "here", "host": "node042"}):
        lines = proxy.comparability_lines(
            {"machine": {"machine_signature": "here", "host": "node042"}}, "time_s")
    assert len(lines) == 1
    assert "this machine" in lines[0]["value"]


def test_a_metric_that_does_not_depend_on_the_machine_is_never_pinned():
    """An accuracy is reproducible anywhere; warning about the host would be noise."""
    proxy = _proxy()
    assert proxy.comparability_lines(
        {"machine": {"machine_signature": "elsewhere", "host": "node042"}},
        "l2_error") == []


def test_nothing_is_said_until_a_baseline_has_pinned_a_machine():
    proxy = _proxy()
    assert proxy.comparability_lines({}, "time_s") == []


def _worker_with(agent):
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop
    return worker, loop


def test_the_architecture_section_says_what_the_code_is_made_of(tmp_path):
    """Files, languages, the rule breaks and the cycles, and a way to the map."""
    from mimir.servers.workspace import code_map_report
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "a.py").write_text("from . import b\n")
    (tmp_path / "pkg" / "b.py").write_text("from . import a\n")
    section = code_map_report.panel(str(tmp_path), refresh=True)
    lines = {line["label"]: line for line in section["lines"]}
    assert section["open"] == "code_map"
    assert lines["code"]["value"] == "3 files · 1 modules"
    assert lines["languages"]["value"] == "python 3"
    assert lines["rule breaks"]["value"] == "none"
    assert section["map"]["components"] == [
        {"id": "pkg", "name": "pkg", "tier": 0, "files": 3, "breaks": 0, "cycles": 0}]


def test_the_drawer_s_map_stacks_the_components_and_leaves_the_tests_out(tmp_path):
    from mimir.servers.workspace import code_map_report
    for rel, text in {"src/core/types.h": "", "src/mesh/mesh.h": '#include "types.h"\n',
                      "tests/test_mesh.cc": '#include "mesh.h"\n'}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    small = code_map_report.panel(str(tmp_path), refresh=True)["map"]
    assert [c["name"] for c in small["components"]] == ["mesh", "core"]
    assert small["links"] == [{"from": "src/mesh", "to": "src/core", "n": 1, "breaks": 0}]


def test_a_workspace_without_code_says_so_in_its_detail(tmp_path):
    from mimir.servers.workspace import code_map_report
    section = code_map_report.panel(str(tmp_path), refresh=True)
    assert section["lines"] == [] and "No Python, C/C++ or Fortran" in section["detail"]


def test_a_section_s_view_to_open_travels_to_the_drawer():
    class Connection:
        async def call_tool(self, tool, args):
            return _mcp({"title": "Architecture", "lines": [{"label": "code", "value": "3 files"}],
                         "open": "code_map"})

    worker, loop = _worker_with(fake_agent(
        tool_caps=_caps(arch={"section": "Architecture", "order": 40}),
        tool_owner={"arch": "code"}, sessions={"code": Connection()}, turn=TurnState()))
    future = worker.panel.sections()
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()
    assert sections[0]["open"] == "code_map"
    assert "map" not in sections[0]


def test_a_section_s_curve_travels_to_the_drawer_unread():
    chart = {"metric": "time_s", "goal": "min", "baseline": 10.0, "best": 8.0, "tried": 1, "kept": 1,
             "points": [{"n": 1, "run": "r1", "axis": "", "value": 8.0, "kind": "kept", "best": 8.0}]}

    class Connection:
        async def call_tool(self, tool, args):
            return _mcp({"title": "Optimisation", "lines": [{"label": "proxy", "value": "p"}],
                         "chart": chart})

    worker, loop = _worker_with(fake_agent(
        tool_caps=_caps(opt={"section": "Optimisation", "order": 20}),
        tool_owner={"opt": "proxy"}, sessions={"proxy": Connection()}, turn=TurnState()))
    future = worker.panel.sections()
    _drain(loop, future)
    sections = future.result(timeout=5)
    loop.close()
    assert sections[0]["chart"] == chart


def test_the_code_map_is_asked_whole_of_whoever_declares_it():
    """By capability, with the arguments the contract names; nothing when nobody answers."""
    from mimir.client.tools.capabilities import CODE_MAP
    from mimir.shared.code_map import FULL_ARGS
    asked = []

    class Connection:
        async def call_tool(self, tool, args):
            asked.append((tool, args))
            return _mcp({"status": "ok", "files": [], "edges": []})

    agent = fake_agent(
        tool_caps={"code_map": ToolCaps(name="code_map", capabilities=frozenset({CODE_MAP}))},
        tool_owner={"code_map": "code"}, sessions={"code": Connection()}, turn=TurnState())
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5)["map"]["files"] == []
    assert asked == [("code_map", FULL_ARGS)]

    agent.tool_caps = {}
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5) == {}
    loop.close()


def test_the_session_s_steps_ride_with_the_map_when_a_server_answers_them():
    """The map and the steps are asked together; a workspace without a session gets the map alone."""
    from mimir.client.tools.capabilities import CODE_MAP, CODE_MAP_STEPS

    class Connection:
        def __init__(self, payload):
            self.payload = payload

        async def call_tool(self, tool, args):
            return _mcp(self.payload)

    caps = {"code_map": ToolCaps(name="code_map", capabilities=frozenset({CODE_MAP})),
            "steps": ToolCaps(name="steps", capabilities=frozenset({CODE_MAP_STEPS}))}
    session = {"status": "ok", "proxy": "solver", "steps": [{"n": 1, "axis": "tiling"}]}
    agent = fake_agent(tool_caps=caps, tool_owner={"code_map": "code", "steps": "proxy"},
                       sessions={"code": Connection({"files": [], "edges": []}),
                                 "proxy": Connection(session)}, turn=TurnState())
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5)["session"]["steps"] == [{"n": 1, "axis": "tiling"}]

    agent.sessions["proxy"] = Connection({"status": "ok"})
    future = worker.panel.code_map()
    _drain(loop, future)
    assert "session" not in future.result(timeout=5)
    loop.close()


def test_another_tree_is_asked_of_both_the_map_and_the_steps():
    """The tab moved to a tree where proxies live: its code and its steps; one that cannot
    be mapped is said apart from no map at all."""
    from mimir.client.tools.capabilities import CODE_MAP, CODE_MAP_STEPS
    from mimir.shared.code_map import FULL_ARGS
    asked = []

    class Connection:
        def __init__(self, payload):
            self.payload = payload

        async def call_tool(self, tool, args):
            asked.append((tool, args))
            return _mcp(self.payload)

    caps = {"code_map": ToolCaps(name="code_map", capabilities=frozenset({CODE_MAP})),
            "steps": ToolCaps(name="steps", capabilities=frozenset({CODE_MAP_STEPS}))}
    agent = fake_agent(tool_caps=caps, tool_owner={"code_map": "code", "steps": "proxy"},
                       sessions={"code": Connection({"files": [], "edges": []}),
                                 "proxy": Connection({"status": "ok", "steps": []})}, turn=TurnState())
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map({"proxy_name": "solver"}, "/far")
    _drain(loop, future)
    assert "map" in future.result(timeout=5)
    assert sorted(asked) == [("code_map", {**FULL_ARGS, "root": "/far"}),
                             ("steps", {"proxy_name": "solver", "root": "/far"})]

    agent.sessions["code"] = Connection({"status": "error", "error": "/far is not a directory."})
    future = worker.panel.code_map({}, "/far")
    _drain(loop, future)
    assert future.result(timeout=5) == {"unmapped": "/far"}
    loop.close()
