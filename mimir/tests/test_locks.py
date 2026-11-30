"""Locks that hold on a filesystem without flock (NFS without its daemon, Lustre)."""
import errno
import fcntl
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mimir.shared import locks


def _no_flock(*args, **kwargs):
    raise OSError(errno.ENOLCK, "No locks available")


class FlockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = os.path.join(tempfile.mkdtemp(), "sub", "x.lock")

    def test_a_held_lock_is_refused_until_released(self) -> None:
        first = locks.take(self.path, blocking=False)
        self.assertIsNotNone(first)
        # flock is per open file: another process is refused.
        other = subprocess.run(
            [sys.executable, "-c", "import sys; from mimir.shared import locks; "
             f"sys.exit(0 if locks.take({self.path!r}, blocking=False) is None else 1)"],
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(locks.__file__))))
        self.assertEqual(other.returncode, 0)
        locks.release(first)
        self.assertIsNotNone(locks.take(self.path, blocking=False))


class NoFlockTests(unittest.TestCase):
    """Where flock is refused, a directory beside the path is the lock."""

    def setUp(self) -> None:
        self.path = os.path.join(tempfile.mkdtemp(), "x.lock")
        patcher = mock.patch.object(fcntl, "flock", _no_flock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_directory_lock_is_exclusive(self) -> None:
        first = locks.take(self.path, blocking=False)
        self.assertTrue(first.marker)
        self.assertIsNone(locks.take(self.path, blocking=False))
        locks.release(first)
        self.assertFalse(os.path.exists(first.marker))
        self.assertIsNotNone(locks.take(self.path, blocking=False))

    def test_a_lock_its_dead_holder_left_is_taken(self) -> None:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        marker = self.path + ".lockdir"
        os.mkdir(marker)
        with open(os.path.join(marker, "holder"), "w") as f:
            f.write(f"{socket.gethostname()} {dead.pid}\n")
        self.assertIsNotNone(locks.take(self.path, blocking=False))

    def test_a_live_holder_on_another_host_is_waited_for(self) -> None:
        marker = self.path + ".lockdir"
        os.mkdir(marker)
        with open(os.path.join(marker, "holder"), "w") as f:
            f.write("another-node 1\n")
        self.assertIsNone(locks.take(self.path, blocking=False))
        old = os.stat(marker).st_mtime - locks.FOREIGN_HOLDER_SECS - 1
        os.utime(marker, (old, old))
        self.assertIsNotNone(locks.take(self.path, blocking=False))

    def test_the_server_claims_its_workspace(self) -> None:
        from mimir.client.ui.ws.process import registry
        from mimir.tests.support.state import pin_state_dir

        pin_state_dir(self, os.path.dirname(self.path))
        self.addCleanup(registry.release)
        self.assertTrue(registry.acquire())
        registry.release()
        self.assertTrue(registry.acquire())
