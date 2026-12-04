"""The proxy store is created by registering a proxy, never by reading: reads skip the
lock when no store exists, so plan mode writes nothing.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"

from mimir.servers.proxy import server_proxy
from mimir.servers.proxy._lib.store import Store


class StoreCreationTests(unittest.TestCase):
    """Storage root points at a path that does NOT exist yet — the real first-run shape.

    ``_TmpStorageTest`` deliberately points the store at an existing temp dir, so it
    cannot see this; here the workspace exists and ``proxy_bench/`` under it does not.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = self._tmp.name
        self.cache = os.path.join(self.workspace, "proxy_bench")
        self._saved_store = os.environ.pop("MIMIR_PROXY_BENCH_DIR", None)
        self._saved_ws = os.environ.get("MCP_FILES_ROOT")
        os.environ["MCP_FILES_ROOT"] = self.workspace

    def tearDown(self) -> None:
        if self._saved_store is not None:
            os.environ["MIMIR_PROXY_BENCH_DIR"] = self._saved_store
        if self._saved_ws is None:
            os.environ.pop("MCP_FILES_ROOT", None)
        else:
            os.environ["MCP_FILES_ROOT"] = self._saved_ws
        self._tmp.cleanup()

    def _assert_untouched(self) -> None:
        self.assertFalse(
            os.path.exists(self.cache),
            f"a read created {self.cache}: {os.listdir(self.workspace)}")

    # -- reads create nothing ------------------------------------------------

    def test_reads_create_nothing(self) -> None:
        for label, call, expect in (
            ("get/proxies",    lambda: server_proxy.proxy_get(op="proxies"),    "ok"),
            ("get/suites",     lambda: server_proxy.proxy_get(op="suites"),     "ok"),
            ("get/references", lambda: server_proxy.proxy_get(op="references"), "ok"),
            ("get/proxy",      lambda: server_proxy.proxy_get(op="proxy", name="absent"),
             "error"),
            ("runs/list",      lambda: server_proxy.proxy_runs(op="list", proxy_name="absent"),
             None),
        ):
            with self.subTest(op=label):
                res = call()
                if expect:
                    self.assertEqual(res.get("status"), expect)
                self._assert_untouched()

    def test_failed_mutations_create_nothing(self) -> None:
        """update/unregister on an absent proxy: an error, and still no store."""
        for res in (
            server_proxy.proxy_manage(op="unregister", name="absent", confirm=True),
            server_proxy.proxy_manage(op="update", name="absent", description="x", confirm=True),
        ):
            self.assertEqual(res.get("status"), "error")
        self._assert_untouched()

    # -- registering is what creates it --------------------------------------

    def test_register_creates_the_store(self) -> None:
        exe = os.path.join(self.workspace, "tiny.py")
        with open(exe, "w") as fh:
            fh.write("print('hi')\n")
        res = server_proxy.proxy_manage(
            op="register", name="tiny", executable_path=exe,
            run_cmd_template="python3 {executable}", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "registry.json")))
        # And the read that used to create it now finds the real entry.
        listed = server_proxy.proxy_get(op="proxies")
        self.assertEqual(listed.get("status"), "ok")
        self.assertIn("tiny", str(listed))



class StoreLocationTests(unittest.TestCase):
    """Where the store lands: under the root it is asked for, read on every call.

    A store outside the workspace outlives the project: deleting a project left the
    registry and an "in progress" optimisation behind, and a fresh start silently
    resumed it.
    """

    def setUp(self) -> None:
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MIMIR_PROXY_BENCH_DIR", None)

    def test_the_default_is_under_the_workspace(self) -> None:
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, True)
        os.environ["MCP_FILES_ROOT"] = wt
        self.assertEqual(Store.at().cache_dir(), os.path.join(wt, "proxy_bench"))

    def test_the_env_override_still_wins_for_the_workspace(self) -> None:
        os.environ["MIMIR_PROXY_BENCH_DIR"] = "/tmp/explicit_store"
        self.assertEqual(Store.at().cache_dir(), "/tmp/explicit_store")

    def test_a_root_has_its_own_store_whatever_the_workspace(self) -> None:
        os.environ["MIMIR_PROXY_BENCH_DIR"] = "/tmp/explicit_store"
        st = Store.at("/scratch/copy/")
        self.assertEqual((st.root, st.cache_dir()), ("/scratch/copy", "/scratch/copy/proxy_bench"))


if __name__ == "__main__":
    unittest.main()
