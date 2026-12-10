"""A proxy lives in its root, wherever the agent is, and belongs to no session: every tool
takes ``root``, the proxy's tree with its ``proxy_bench/`` as its store; any session may
use, run and end an existing proxy."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

from mimir.client.guardrails.policy import gates
from mimir.servers.proxy._lib.store import Store
from mimir.tests.support.agents import FakeAgent
from mimir.client.tools.capabilities import CODE_EXEC, ToolCaps
from mimir.tests.support.proxy import _FakeSbatchTest, _TmpStorageTest, _eval, server_proxy


class _Elsewhere(_TmpStorageTest):
    """A workspace (the agent's) and another directory, the proxy's."""

    def setUp(self) -> None:
        super().setUp()
        far = tempfile.TemporaryDirectory()
        self.addCleanup(far.cleanup)
        self.far = os.path.realpath(far.name)
        self.harness = os.path.join(self.far, "harness.py")
        with open(self.harness, "w") as fh:
            fh.write("print('PROXY_METRICS_BEGIN')\nprint('time_s=0.01')\nprint('PROXY_METRICS_END')\n")
        self.tracked = os.path.join(self.far, "kernel.py")
        with open(self.tracked, "w") as fh:
            fh.write("K = 1\n")

    def _define(self, metadata: dict | None = None) -> None:
        """Registered, its suite defined and its session opened, all with root=far."""
        reg = server_proxy.proxy_manage(op="register", name="far", executable_path=self.harness,
                                        run_cmd_template=f"{sys.executable} {{executable}}",
                                        metadata=metadata, root=self.far, confirm=True)
        self.assertEqual(reg.get("status"), "ok", reg)
        server_proxy.proxy_manage(op="suite_define", name="farb", root=self.far, confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "far"}])
        res = _eval(op="init", proxy_name="far", benchmark_name="farb", root=self.far,
                    requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0}],
                    proxy_source_path=self.harness, optimize_paths=[self.tracked], confirm=True)
        self.assertEqual(res.get("status"), "ok", res)


class RootTests(_Elsewhere):
    def test_a_proxy_defined_elsewhere_lives_and_runs_there(self) -> None:
        self._define()
        res = _eval(op="run", proxy_name="far", root=self.far, confirm=True)
        self.assertEqual(res.get("verdict"), "accept", res)
        there = Store.at(self.far)
        # Its run, its session and its tree are the directory's; the workspace has none.
        self.assertTrue(res["run_dir"].startswith(there.opt_session_runs_dir("far")))
        self.assertEqual(there.load_opt_config("far")["root"], self.far)
        self.assertFalse(os.path.exists(self.st.registry_path()))
        self.assertNotIn("far", str(server_proxy.proxy_get(op="proxies")))

    def test_its_build_runs_in_its_root(self) -> None:
        """The build starts in the proxy's tree, and the check that it left the measured
        files alone reads them there."""
        self._define({"build_cmd": f"{sys.executable} -c \"open('built', 'w').write('x')\""})
        res = _eval(op="run", proxy_name="far", root=self.far, confirm=True)
        self.assertEqual(res.get("verdict"), "accept", res)
        self.assertTrue(os.path.isfile(os.path.join(self.far, "built")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "built")))

    def test_its_command_runs_in_its_root(self) -> None:
        """Locally as in a batch job: a path the command or the harness spells relative
        is the proxy's tree, wherever the agent is."""
        with open(self.harness, "w") as fh:
            fh.write("open('ran_here', 'w').close()\n"
                     "print('PROXY_METRICS_BEGIN')\nprint('time_s=0.01')\nprint('PROXY_METRICS_END')\n")
        self._define()
        res = _eval(op="run", proxy_name="far", root=self.far, confirm=True)
        self.assertEqual(res.get("verdict"), "accept", res)
        self.assertTrue(os.path.isfile(os.path.join(self.far, "ran_here")))
        self.assertFalse(os.path.exists(os.path.join(os.getcwd(), "ran_here")))

    def test_an_agent_opened_in_that_directory_finds_it_as_its_own(self) -> None:
        self._define()
        with mock.patch.dict(os.environ, {"MCP_FILES_ROOT": self.far}):
            os.environ.pop("MIMIR_PROXY_BENCH_DIR")
            self.assertIn("far", str(server_proxy.proxy_get(op="proxies")))
            res = server_proxy.proxy_eval_status(op="config", proxy_name="far")
        self.assertEqual(res["config"]["benchmark_name"], "farb")

    def test_what_a_reply_proposes_reaches_the_proxy_where_it_lives(self) -> None:
        self._define()
        res = server_proxy.proxy_eval_status(proxy_name="far", root=self.far)
        self.assertIn(f"proxy_name='far', root='{self.far}'", res["next_step"])

    def test_the_watcher_of_a_detached_run_polls_where_the_proxy_lives(self) -> None:
        self._define()
        res = _eval(op="run", proxy_name="far", root=self.far, background=True, confirm=True)
        self.addCleanup(_eval, op="stop", proxy_name="far", root=self.far, confirm=True)
        job = res["background_job"]
        self.assertEqual(job["status_op"]["args"], {"proxy_name": "far", "root": self.far})
        self.assertEqual(job["cancel_op"]["args"]["root"], self.far)

    def test_a_login_node_measures_only_when_asked(self) -> None:
        """A run there times a machine other users share: refused, unless on_login."""
        from mimir.servers.proxy._ops import eval_runs
        self._define()
        with mock.patch.object(eval_runs, "execution_context", return_value={"context": "login"}):
            refused = _eval(op="run", proxy_name="far", root=self.far, confirm=True)
            self.assertEqual(refused.get("status"), "error", refused)
            self.assertIn("login node", refused["error"])
            res = _eval(op="run", proxy_name="far", root=self.far, on_login=True, confirm=True)
        self.assertEqual(res.get("verdict"), "accept", res)


class FoundFromAnywhereTests(_Elsewhere):
    """A proxy living elsewhere is offered where proxies are offered: the stores the user
    has written in are kept under the global state."""

    def test_its_store_is_known_after_the_workspace_s(self) -> None:
        self._define()
        known = Store.known()
        self.assertEqual(known[0], self.st)
        self.assertIn(Store.at(self.far), known)

    def test_a_copy_sharing_a_store_does_not_take_its_place(self) -> None:
        self._define()
        copy = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, copy, ignore_errors=True)
        Store(copy, Store.at(self.far).dir).remember()
        far = [k for k in Store.known() if k.dir == Store.at(self.far).dir]
        self.assertEqual([k.root for k in far], [self.far])

    def test_a_store_gone_is_not_offered(self) -> None:
        self._define()
        shutil.rmtree(Store.at(self.far).dir)
        self.assertNotIn(Store.at(self.far), Store.known())

    def test_an_attachment_finds_it_by_name(self) -> None:
        self._define()
        _eval(op="run", proxy_name="far", root=self.far, confirm=True)
        found = json.loads(server_proxy._session_resource("far"))
        self.assertEqual((found["root"], found["proxy"]), (self.far, "far"))
        run_id = found["latest"][-1]["run_id"]
        self.assertEqual(json.loads(server_proxy._run_resource("far", run_id))["root"], self.far)

    def test_namesakes_in_two_trees_are_both_attached_with_their_root(self) -> None:
        self._define()
        harness, tracked = os.path.join(self.root, "harness.py"), os.path.join(self.root, "kernel.py")
        shutil.copy(self.harness, harness)
        shutil.copy(self.tracked, tracked)
        server_proxy.proxy_manage(op="register", name="far", executable_path=harness,
                                  run_cmd_template=f"{sys.executable} {{executable}}", confirm=True)
        server_proxy.proxy_manage(op="suite_define", name="farb", confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "far"}])
        res = _eval(op="init", proxy_name="far", benchmark_name="farb",
                    requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0}],
                    proxy_source_path=harness, optimize_paths=[tracked], confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        found = json.loads(server_proxy._session_resource("far"))["found"]
        self.assertEqual([f.get("root") for f in found], [None, self.far])

    def test_the_state_offers_it_and_follows_it_when_picked(self) -> None:
        self._define()
        res = server_proxy.optimisation_state({})
        self.assertEqual([s["pick"] for s in res["sessions"]], [f"far@{self.far}"])
        res = server_proxy.optimisation_state({"pick": f"far@{self.far}"})
        self.assertEqual((res["session"]["root"], res["session"]["here"]), (self.far, False))
        self.assertEqual((res["selected"], res["pinned"]), (f"far@{self.far}", True))

    def test_the_code_map_moves_to_its_tree_and_back(self) -> None:
        self._define()
        _eval(op="run", proxy_name="far", root=self.far, confirm=True)
        here = server_proxy.steps_state({})
        self.assertEqual(here["trees"], [{"root": self.far, "here": False, "proxies": ["far"]}])
        there = server_proxy.steps_state({"root": self.far})
        self.assertEqual((there["root"], there["here"], there["proxy"]), (self.far, False, "far"))
        self.assertEqual(there["trees"], [{"root": self.root, "here": True, "proxies": []}])


class ForkElsewhereTests(_Elsewhere):
    def test_an_axis_forks_in_a_copy_of_its_tree(self) -> None:
        """A sub-agent given ``root`` works a copy of the proxy's repository and shares its
        store: the fork finds the session there and moves its paths to the copy."""
        from mimir.servers.agent_state.subagent import worktree
        from mimir.shared.paths.work_root import work_root_env
        self._define()
        with open(os.path.join(self.far, ".gitignore"), "w") as fh:
            fh.write("proxy_bench/\n")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                     ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.far, check=True, capture_output=True)
        copies = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, copies, ignore_errors=True)
        with mock.patch.object(worktree, "WORKTREE_BASE", copies):
            wt, why = worktree.create_worktree("sub-axis", root=self.far)
        self.assertEqual(why, "")
        tree = worktree.work_tree(wt)
        with mock.patch.dict(os.environ, work_root_env(tree, wt["store"])):
            res = server_proxy.proxy_manage(op="fork", name="far", axis="tiling", confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        self.assertEqual(res["root"], tree)
        entry = Store.at(self.far).load_registry()["far-tiling"]
        self.assertEqual(entry["executable_path"], os.path.join(tree, "harness.py"))
        self.assertEqual(Store.at(self.far).load_opt_config("far-tiling")["root"], tree)


class AnySessionTests(_Elsewhere):
    """A proxy is anyone's: what one conversation opened, another runs, sees sealed and ends."""

    def _blocked(self) -> bool:
        agent = FakeAgent()
        agent.tool_caps = {"bash_run": ToolCaps(
            "bash_run", frozenset({CODE_EXEC}), scope={"kind": "command_prefix", "args": ["command"]})}
        command = f"{sys.executable} {self.harness}"
        return gates.check_sealed_exec(agent, "bash_run", {"command": command}, {}) is not None

    def test_another_session_uses_runs_and_ends_it(self) -> None:
        with mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": "first"}):
            self._define()
        with mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": "second"}):
            self.assertTrue(self._blocked())
            res = _eval(op="run", proxy_name="far", root=self.far, confirm=True)
            self.assertEqual(res.get("verdict"), "accept", res)
            self.assertEqual(_eval(op="end", proxy_name="far", root=self.far,
                                   confirm=True).get("status"), "ok")
        with mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": "first"}):
            self.assertFalse(self._blocked())


class LinkedRootTests(_Elsewhere):
    """The proxy's tree reached through a symbolic link, every path spelled through it."""

    def test_a_session_opens_runs_and_resets_through_the_link(self) -> None:
        hold = tempfile.TemporaryDirectory()
        self.addCleanup(hold.cleanup)
        link = os.path.join(hold.name, "work")
        os.symlink(self.far, link)
        harness, tracked = (os.path.join(link, os.path.basename(p)) for p in (self.harness, self.tracked))
        server_proxy.proxy_manage(op="register", name="far", executable_path=harness,
                                  run_cmd_template=f"{sys.executable} {{executable}}",
                                  root=link, confirm=True)
        server_proxy.proxy_manage(op="suite_define", name="farb", root=link, confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "far"}])
        res = _eval(op="init", proxy_name="far", benchmark_name="farb", root=link,
                    requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0}],
                    proxy_source_path=harness, optimize_paths=[tracked], confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        # git took it: the copy fallback is for a machine without git.
        st = Store.at(link)
        if shutil.which("git"):
            self.assertRegex(st.load_opt_config("far")["baseline_id"], r"^[0-9a-f]{40}$")
            self.assertFalse(os.path.exists(os.path.join(st.dir, "tree_snapshots")))
        res = _eval(op="run", proxy_name="far", root=link, confirm=True)
        self.assertEqual(res.get("verdict"), "accept", res)
        with open(self.tracked, "w") as fh:
            fh.write("K = 2\n")
        res = _eval(op="reset", proxy_name="far", root=link, confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        with open(self.tracked) as fh:
            self.assertEqual(fh.read(), "K = 1\n")
        # Nothing landed beside the tree.
        self.assertEqual(os.listdir(hold.name), ["work"])


class ClusterRootTests(_FakeSbatchTest):
    def test_the_job_works_in_the_proxy_s_root_and_runs_the_code_staged_there(self) -> None:
        far = tempfile.TemporaryDirectory()
        self.addCleanup(far.cleanup)
        root = os.path.realpath(far.name)
        harness = os.path.join(root, "harness.py")
        tracked = os.path.join(root, "kernel.py")
        for path in (harness, tracked):
            with open(path, "w") as fh:
                fh.write("print('PROXY_METRICS_BEGIN')\nprint('time_s=0.01')\nprint('PROXY_METRICS_END')\n")
        server_proxy.proxy_manage(op="register", name="far", executable_path=harness,
                                  run_cmd_template="python3 {executable}", root=root, confirm=True)
        server_proxy.proxy_manage(op="suite_define", name="farb", root=root, confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "far"}])
        _eval(op="init", proxy_name="far", benchmark_name="farb", root=root,
              requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0}],
              proxy_source_path=harness, optimize_paths=[tracked], confirm=True)
        res = server_proxy.proxy_cluster(op="eval", partition="p", proxy_name="far", root=root,
                                         confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        script = self._submitted_scripts()[-1]
        store = os.path.join(root, "proxy_bench")
        self.assertIn(f"cd {root} || exit 1", script)
        self.assertIn(f"--root {root} --store {store}", script)
        self.assertIn(os.path.join(store, ".mimir-runtime"), script)
