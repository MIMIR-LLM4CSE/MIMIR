"""The copy of MIMIR's node-side code a proxy batch job runs (``cluster.node_runtime``)."""
import os
import subprocess
import sys
import tempfile
import unittest

from mimir.shared.cluster import node_runtime
from mimir.shared.launcher import launch_argv


class StageTests(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = tmp.name

    def test_the_copy_holds_the_package_without_what_never_runs_on_a_node(self) -> None:
        parent, why_not = node_runtime.stage(self.store)
        self.assertEqual(why_not, "")
        self.assertTrue(parent.startswith(os.path.join(self.store, node_runtime.RUNTIME_DIRNAME)))
        package = os.path.join(parent, "mimir")
        self.assertTrue(os.path.isfile(os.path.join(package, "servers", "_launch.py")))
        for skipped in ("tests", "vscode-extension"):
            self.assertFalse(os.path.exists(os.path.join(package, skipped)), skipped)

    def test_the_same_content_is_staged_once(self) -> None:
        first, _ = node_runtime.stage(self.store)
        second, _ = node_runtime.stage(self.store)
        self.assertEqual(first, second)
        self.assertEqual(os.listdir(os.path.join(self.store, node_runtime.RUNTIME_DIRNAME)),
                         [os.path.basename(first)])

    def test_the_runner_starts_from_the_copy_with_the_standard_library_alone(self) -> None:
        # -S: no site-packages; -I: no PYTHONPATH, no user site. The installation is
        # nowhere on the path, as on a node that does not mount it.
        parent, _ = node_runtime.stage(self.store)
        done = subprocess.run(
            [sys.executable, "-S", "-I",
             *launch_argv("mimir.servers.proxy._proxy_runner", "--help", parent=parent)],
            capture_output=True, text=True, cwd=self.store)
        self.assertEqual(done.returncode, 0, done.stderr)
        done = subprocess.run(
            [sys.executable, "-S", "-I", "-c",
             f"import sys; sys.path.insert(0, {parent!r}); "
             "import mimir.servers.proxy._lib.measure, mimir.servers.proxy._lib.execute; "
             "print(mimir.__file__)"],
            capture_output=True, text=True, cwd=self.store)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.strip().startswith(parent))

    def test_a_copy_unused_for_long_goes_when_another_is_staged(self) -> None:
        base = os.path.join(self.store, node_runtime.RUNTIME_DIRNAME)
        stale = os.path.join(base, "0" * 16)
        os.makedirs(stale)
        os.utime(stale, (0, 0))
        parent, _ = node_runtime.stage(self.store)
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.isdir(parent))


if __name__ == "__main__":
    unittest.main()
