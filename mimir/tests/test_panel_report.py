"""The scientific-computing panel: what the servers publish for it, and how the client asks.

The panel shows what is specific to this work — the optimisation in progress, the
machine, the clusters, the code, the sub-agents, the runs still going. The servers that
own the facts publish them as states (``mimir://<name>``); the client reads them, runs
only the calls they offer, and the frontend draws them.
"""
from __future__ import annotations

from mimir.tests.support.modules import spec_for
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


def _report(hpc, refresh: bool = False) -> dict:
    return hpc.cluster_state({"refresh": "1"} if refresh else {})

from mimir.shared.cluster import commands as cluster_commands
from mimir.shared.cluster import site as cluster_site
from mimir.servers.hpc import panel

from mimir.client.core.turn_state import TurnState


def _drain(loop, future):
    """Turn the loop until the panel's coroutine is done: it asks every server at once,
    so a single tick of the loop would read a half-filled answer."""
    import asyncio
    while not future.done():
        loop.run_until_complete(asyncio.sleep(0))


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
         mock.patch.object(panel, "_jobs", return_value=None):
        with mock.patch.object(panel, "_schedulers", return_value=[{"name": "stale"}]):
            _report(hpc)
        with mock.patch.object(panel, "_schedulers", return_value=[{"name": "fresh"}]):
            held = _report(hpc)
            assert held["schedulers"] == [{"name": "stale"}]     # the timer's answer
            asked = _report(hpc, refresh=True)

    assert asked["schedulers"] == [{"name": "fresh"}]
    assert forgotten == [()]                                  # every host, not one


def test_a_profile_landing_shows_without_a_refresh(tmp_path):
    """A node profiled during a turn reaches the timer's answer, not only ⟳'s."""
    hpc = _load("server_hpc_profile_lands", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    host_dir = tmp_path / "local"
    host_dir.mkdir()

    with mock.patch.object(panel, "scheduler_hosts", return_value=[""]), \
         mock.patch.object(panel, "profile_host_dir", return_value=str(host_dir)), \
         mock.patch.object(panel, "_jobs", return_value=None):
        with mock.patch.object(panel, "_schedulers", return_value=[{"name": "before"}]):
            assert _report(hpc)["schedulers"] == [{"name": "before"}]
        (host_dir / "n01.json").write_text("{}")
        os.utime(host_dir, ns=(0, os.stat(host_dir).st_mtime_ns + 10**9))
        with mock.patch.object(panel, "_schedulers", return_value=[{"name": "after"}]):
            assert _report(hpc)["schedulers"] == [{"name": "after"}]


def test_a_host_that_did_not_answer_is_asked_again_soon():
    hpc = _load("server_hpc_retry", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    with mock.patch.object(panel, "scheduler_hosts", return_value=[]), \
         mock.patch.object(panel, "_jobs", return_value=None):
        with mock.patch.object(panel, "_schedulers",
                               return_value=[{"name": "h", "load": None}]):
            _report(hpc)
        panel._CACHE["hosts"]["at"] -= panel._LOAD_TTL_SECS + 1
        with mock.patch.object(panel, "_schedulers", return_value=[{"name": "h"}]):
            assert _report(hpc)["schedulers"] == [{"name": "h"}]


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
    """The schedulers against canned digests, loads and profiles — no scheduler is asked."""
    panel.forget()
    with mock.patch.object(panel, "scheduler_hosts", return_value=hosts), \
         mock.patch.object(panel, "cluster_digest", side_effect=lambda h: digests[h]), \
         mock.patch.object(panel, "cluster_load",
                           side_effect=lambda h, usable=None: (loads or {}).get(h, _LOAD)), \
         mock.patch.object(panel, "read_node_profile",
                           side_effect=lambda node, host: (profiles or {}).get(node)):
        return panel._schedulers()


def _kind(*args, **kwargs) -> dict:
    return _tree(*args, **kwargs)[0]["kinds"][0]


def test_every_scheduler_that_answered_is_in_the_tree():
    tree = _tree(["", "hpc1"], {"": _DIGEST, "hpc1": _DIGEST})
    assert [s["name"] for s in tree] == ["local", "hpc1"]
    assert [s["local"] for s in tree] == [True, False]
    assert [s["ssh"] for s in tree] == [None, "hpc1"]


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
        tree = panel._schedulers()
    assert [s["name"] for s in tree] == hosts


def test_a_host_that_could_not_be_read_is_left_out():
    """A name that never answered may not be a cluster at all: it is not in the state."""
    tree = _tree(["hpc1", "hpc2"], {"hpc1": _DIGEST, "hpc2": _SILENT_DIGEST})
    assert [s["name"] for s in tree] == ["hpc1"]


def test_a_remote_cluster_offers_to_be_forgotten_and_the_local_one_does_not():
    local, remote = _tree(["", "hpc1"], {"": _DIGEST, "hpc1": _DIGEST})
    assert local["actions"] == []
    assert remote["actions"] == [{"id": "forget", "tool": "cluster_schedulers",
                                  "args": {"forget": "hpc1"}}]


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


def test_a_node_kind_says_its_hardware_and_where_it_is():
    """The scheduler's own fields, the GPUs read out of the gres, the sample of nodes."""
    kind = _kind(["hpc1"], {"hpc1": _DIGEST})
    assert kind["gpus"] == [{"model": "a100", "count": 4}]
    assert (kind["cpus"], kind["mem_mb"], kind["features"]) == (64, 515000, "avx512,ib")
    assert kind["nodes"] == ["gpu001", "gpu002"] and kind["nodes_total"] == 10
    assert kind["partitions"] == ["gpu"]


def test_a_kind_says_what_is_free_on_it_now():
    """Drained nodes are counted, never offered; a full node's cores are not room."""
    room = _kind(["hpc1"], {"hpc1": _DIGEST})["room"]
    assert (room["idle"], room["nodes"], room["out"]) == (2, 9, 1)
    assert (room["cpus_free"], room["gpus_free"]) == (160, 10)


def test_a_cluster_says_the_room_on_each_partition():
    """One entry per usable partition, crossed with what squeue says waits for it."""
    load = _tree(["hpc1"], {"hpc1": _DIGEST})[0]["load"]
    assert load["read_at"] == "2026-10-13T09:41:00Z" and load["queue_read"]
    assert load["room"]["cpus_free"] == 160
    # "cpu" has no node of its own here, so it is not there.
    [gpu] = load["partitions"]
    assert gpu["name"] == "gpu" and gpu["waiting"] == 3
    assert (gpu["room"]["idle"], gpu["room"]["nodes"]) == (2, 9)


def test_a_queue_that_did_not_answer_is_unknown_not_zero():
    load = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": {**_LOAD, "queue": None}})[0]["load"]
    assert load["queue_read"] is False
    assert load["partitions"][0]["waiting"] is None


def test_what_the_scheduler_leaves_out_is_said():
    """A node missing from the state reads as left out, not as unseen."""
    host = _tree(["hpc1"], {"hpc1": _DIGEST})[0]
    assert host["left_out"] == {"nodes": 3, "partitions": {"admin": "root only"}}


def test_a_site_that_hides_other_users_jobs_says_so():
    private = {**_DIGEST, "private_jobs": True}
    assert _tree(["hpc1"], {"hpc1": private})[0]["private_jobs"] is True
    assert _tree(["hpc1"], {"hpc1": _DIGEST})[0]["private_jobs"] is False


def test_a_kind_with_no_node_in_service_says_so_in_its_room():
    down = {**_LOAD, "nodes": [_gpu_node("gpu001", "DOWN*"), _gpu_node("gpu002", "DRAINED")]}
    host = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": down})[0]
    assert host["kinds"][0]["room"]["nodes"] == 0
    assert host["kinds"][0]["room"]["out"] == 2
    assert host["load"]["partitions"][0]["waiting"] == 3


def test_a_load_that_did_not_answer_keeps_the_hardware():
    with mock.patch.object(panel, "hardware_of", return_value={"hardware": "x86_64 · a100"}):
        host = _tree(["hpc1"], {"hpc1": _DIGEST}, loads={"hpc1": None})[0]
    assert host["load"] is None
    assert host["hardware"] == "x86_64 · a100"
    assert host["kinds"][0]["room"] is None
    assert host["kinds"][0]["gpus"] == [{"model": "a100", "count": 4}]


def test_an_unprofiled_kind_offers_the_request_that_would_fix_it():
    """The request is text for the model, worded by the end that knows the scheduler."""
    kind = _kind(["hpc1"], {"hpc1": _DIGEST})
    assert kind["profile"] is None
    [probe] = kind["actions"]
    assert probe["id"] == "probe" and "tool" not in probe
    assert "'hpc1'" in probe["ask"] and "'gpu'" in probe["ask"]


def test_a_profiled_kind_carries_what_only_the_node_could_say():
    """Slurm reports cores and memory but never the CPU model, the vector ISA or the
    name -march=native resolves to. That is the whole reason a probe exists."""
    profile = {"node": "gpu001", "probed_at": "2026-10-02", "partial": False,
               "profile": {"cpu": {"model": "AMD EPYC 7763",
                                   "simd": {"avx2": True, "avx512f": True, "sve": False}},
                           "march": {"native": "znver3"},
                           "os": {"id": "rhel", "version": "8.10", "glibc": "2.28"},
                           "gpu": {"devices": [{"name": "A100", "memory": "81920 MiB",
                                                "compute_cap": "8.0"}]}}}
    kind = _kind(["hpc1"], {"hpc1": _DIGEST}, {"gpu001": profile})
    assert kind["profile"] == {
        "node": "gpu001", "probed_at": "2026-10-02", "partial": False, "partial_reason": "",
        "cpu_model": "AMD EPYC 7763", "simd": ["avx2", "avx512f"], "march": "znver3",
        "os": {"id": "rhel", "version": "8.10", "glibc": "2.28"},
        "gpu_memory": "81920 MiB", "compute_cap": "8.0"}
    assert kind["actions"] == []          # nothing left to ask for


def test_a_kinds_id_is_the_same_on_the_next_refresh():
    """A reader keys its open rows on it. A state that re-identified its kinds every
    poll would collapse under whoever was reading it."""
    first = _kind(["hpc1"], {"hpc1": _DIGEST})["id"]
    shuffled = {**_DIGEST, "node_types": [dict(reversed(list(
        _DIGEST["node_types"][0].items())))]}
    assert _kind(["hpc1"], {"hpc1": shuffled})["id"] == first
    assert first.startswith("host:hpc1/kind:")


def test_the_panel_runs_only_the_calls_offered():
    """A state's actions at any depth; an ``ask`` is no call."""
    from mimir.client.ui.ws.connection.panel_actions import call_key, offered_calls
    state = {"schedulers": [{"actions": [{"id": "forget", "tool": "cluster_schedulers",
                                          "args": {"forget": "hpc1"}}],
                             "kinds": [{"actions": [{"id": "probe", "ask": "Probe one"}]}]}]}
    assert offered_calls([state]) == {call_key("cluster_schedulers", {"forget": "hpc1"})}
    # A row's own ``call`` is the frontend's wording of an action, never an offer.
    assert offered_calls([{"groups": [{"call": {"tool": "t", "args": {}}}]}]) == set()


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


def test_a_host_without_a_scheduler_reports_no_cluster_at_all():
    """Not an error and not a scheduler saying "unavailable" — nothing.

    The frontend draws no section for it, so a laptop does not grow an empty cluster panel.
    """
    hpc = _load("server_hpc_panel", SERVERS_DIR / "hpc" / "server_hpc.py")
    panel.forget()
    # Both halves have to be silent for the section to be. The scheduler inventory is
    # its own question — a workspace can have registered a cluster over ssh while the
    # machine the panel runs on has no Slurm at all — so it is emptied explicitly
    # rather than left to whatever this test host happens to have installed.
    with mock.patch.object(cluster_commands, "run_bash",
                           return_value={"status": "error", "error": "no sinfo here"}), \
         mock.patch.object(panel, "scheduler_hosts", return_value=[]):
        out = _report(hpc)
    assert out == {"jobs": None, "schedulers": []}


def test_the_user_s_own_jobs_are_counted_by_state():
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

    with mock.patch.object(cluster_commands, "run_bash", _bash), \
            mock.patch.object(cluster_site, "_LOCAL_KIND", "slurm"), \
            mock.patch.object(hpc.cluster_site, "recorded_jobs", return_value={}), \
            mock.patch.object(panel, "_schedulers", return_value=[]):
        out = _report(hpc)
    assert out["jobs"] == {"by_state": {"RUNNING": 1, "PENDING": 1}, "running": 1}
    assert out["schedulers"] == []


def _proxy():
    from mimir.servers.proxy._ops import panel as proxy_panel
    return proxy_panel


def test_a_session_pinned_elsewhere_says_so_before_the_run_not_after():
    """The "incomparable" verdict arrives after the build, the measurement and the
    wait. The same comparison costs nothing before any of it."""
    proxy = _proxy()
    with mock.patch.object(proxy, "_this_machine",
                           return_value={"machine_signature": "here", "host": "login01"}):
        found = proxy.machine_of({"primary_metric": "time_s",
                                  "machine": {"machine_signature": "elsewhere", "host": "node042"}})
    assert found == {"host": "node042", "here": "different"}


def test_a_session_pinned_here_is_said_to_be_here():
    proxy = _proxy()
    with mock.patch.object(proxy, "_this_machine",
                           return_value={"machine_signature": "here", "host": "node042"}):
        found = proxy.machine_of({"machine": {"machine_signature": "here", "host": "node042"}})
    assert found == {"host": "node042", "here": "same"}


def test_a_metric_that_does_not_depend_on_the_machine_is_never_pinned():
    """An accuracy is reproducible anywhere; warning about the host would be noise."""
    proxy = _proxy()
    assert proxy.machine_of({"primary_metric": "l2_error",
                             "machine": {"machine_signature": "elsewhere", "host": "node042"}}) is None


def test_nothing_is_said_until_a_baseline_has_pinned_a_machine():
    assert _proxy().machine_of({}) is None


def test_the_architecture_says_what_the_code_is_made_of(tmp_path):
    """Files, languages, the rule breaks and the cycles, and the components, as data."""
    from mimir.servers.workspace import code_map_report
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "a.py").write_text("from . import b\n")
    (tmp_path / "pkg" / "b.py").write_text("from . import a\n")
    found = code_map_report.architecture(str(tmp_path), refresh=True)
    assert (found["files"], found["modules"]) == (3, 1)
    assert found["languages"] == [{"lang": "python", "files": 3}]
    assert found["rule_breaks"] == 0 and found["first_break"] == ""
    assert found["components"] == [
        {"id": "pkg", "name": "pkg", "tier": 0, "files": 3, "breaks": 0, "cycles": 0}]


def test_the_small_map_stacks_the_components_and_leaves_the_tests_out(tmp_path):
    from mimir.servers.workspace import code_map_report
    for rel, text in {"src/core/types.h": "", "src/mesh/mesh.h": '#include "types.h"\n',
                      "tests/test_mesh.cc": '#include "mesh.h"\n'}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    found = code_map_report.architecture(str(tmp_path), refresh=True)
    assert [c["name"] for c in found["components"]] == ["mesh", "core"]
    assert found["links"] == [{"from": "src/mesh", "to": "src/core", "n": 1, "breaks": 0}]


def test_a_workspace_without_code_has_no_file(tmp_path):
    from mimir.servers.workspace import code_map_report
    found = code_map_report.architecture(str(tmp_path), refresh=True)
    assert found["files"] == 0 and found["components"] == []


class _Server:
    """A server as the map tab reads it: one state, by URI."""

    def __init__(self, state=None):
        self.state, self.asked = state, []

    async def read_resource(self, uri):
        self.asked.append(str(uri))
        return types.SimpleNamespace(contents=[types.SimpleNamespace(text=json.dumps(self.state))])


def _worker_with(agent):
    import asyncio
    from mimir.client.ui.ws.worker.worker import AgentWorker
    loop = asyncio.new_event_loop()
    worker = AgentWorker("test-model", start=False)
    worker._agent = agent
    worker._loop = loop
    return worker, loop


def _code_map_agent(code, proxy=None):
    resources = {"mimir://code_map": {"name": "code_map", "session": "code", "state": "mimir.code_map/1"}}
    if proxy:
        resources["mimir://optimisation.steps"] = {"name": "optimisation.steps", "session": "proxy",
                                                   "state": "mimir.optimisation.steps/1"}
    return fake_agent(resources=resources, sessions={"code": code, **({"proxy": proxy} if proxy else {})},
                      turn=TurnState())


def test_the_code_map_is_the_state_of_whoever_publishes_it():
    """Read whole from the state; nothing when no server publishes it."""
    code = _Server({"schema": "mimir.code_map/1", "root": "/w", "files": [], "edges": []})
    agent = _code_map_agent(code)
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5)["map"]["files"] == []
    assert code.asked == ["mimir://code_map"]

    agent.resources = {}
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5) == {}
    loop.close()


def test_the_session_s_steps_ride_with_the_map_when_a_server_answers_them():
    """The map and the steps are asked together; a workspace without a session still gets
    what the steps' state offers (a request), and one whose server cannot answer, the map alone."""
    code = _Server({"files": [], "edges": []})
    proxy = _Server({"schema": "mimir.optimisation.steps/1", "proxy": "solver", "steps": [{"n": 1, "axis": "tiling"}]})
    agent = _code_map_agent(code, proxy)
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5)["session"]["steps"] == [{"n": 1, "axis": "tiling"}]

    offers = [{"id": "request", "prompt": "open_request"}]
    proxy.state = {"schema": "mimir.optimisation.steps/1", "actions": offers}
    future = worker.panel.code_map()
    _drain(loop, future)
    assert future.result(timeout=5)["session"]["actions"] == offers

    agent.resources = {k: v for k, v in agent.resources.items() if "optimisation" not in k}
    future = worker.panel.code_map()
    _drain(loop, future)
    assert "session" not in future.result(timeout=5)
    loop.close()


def test_another_tree_is_asked_of_both_the_map_and_the_steps():
    """The tab moved to a tree where proxies live: its code and its steps; one that cannot
    be mapped is said apart from no map at all."""
    from mimir.shared import state
    code = _Server({"files": [], "edges": []})
    proxy = _Server({"steps": []})
    agent = _code_map_agent(code, proxy)
    worker, loop = _worker_with(agent)
    future = worker.panel.code_map({"proxy_name": "solver"}, "/far")
    _drain(loop, future)
    assert "map" in future.result(timeout=5)
    assert code.asked == [state.uri("code_map", root="/far")]
    assert proxy.asked == [state.uri("optimisation.steps", proxy_name="solver", root="/far")]

    code.state = {"schema": "mimir.code_map/1", "unmapped": "/far"}
    future = worker.panel.code_map({}, "/far")
    _drain(loop, future)
    assert future.result(timeout=5) == {"unmapped": "/far"}
    loop.close()
