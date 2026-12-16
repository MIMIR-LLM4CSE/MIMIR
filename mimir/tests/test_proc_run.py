"""A timeout stops the work, grandchildren included, not just the wait for it.

A grandchild keeps writing a marker file; if it still grows after the timeout, the work
was never stopped.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest

from mimir.shared.bench import proc_run


def _forking_script(marker: str) -> str:
    """A shell script whose *child* outlives the shell: the shape bash -c produces."""
    return (
        f"(while true; do echo tick >> {marker!r}; sleep 0.05; done) & "
        "sleep 30"
    )


class TimeoutKillsTheTreeTests(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.marker = tempfile.mkstemp(prefix="proc_run_", suffix=".marker")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(self.marker) and os.remove(self.marker))

    def _size(self) -> int:
        return os.path.getsize(self.marker)

    def test_a_forked_grandchild_does_not_outlive_the_timeout(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            proc_run.run(
                ["bash", "--noprofile", "--norc", "-c", _forking_script(self.marker)],
                timeout=0.6, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        settled = self._size()
        time.sleep(0.5)  # comfortably several of the grandchild's 0.05s ticks
        self.assertEqual(self._size(), settled,
                         "the grandchild kept writing after the timeout returned")

    def test_a_measured_run_stops_the_grandchild_too(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            proc_run.run(
                ["bash", "--noprofile", "--norc", "-c", _forking_script(self.marker)],
                timeout=0.6, rusage=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        settled = self._size()
        time.sleep(0.5)
        self.assertEqual(self._size(), settled, "the grandchild kept writing after the timeout returned")

    def test_subprocess_run_is_what_this_replaces(self) -> None:
        """The same script through subprocess.run leaks — this is the defect, pinned.

        Kept so the reason for proc_run cannot be lost: if a future Python fixes this
        on its own, this test fails and the wrapper can go.
        """
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run(
                ["bash", "--noprofile", "--norc", "-c", _forking_script(self.marker)],
                timeout=0.6, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        settled = self._size()
        time.sleep(0.5)
        leaked = self._size() > settled
        if leaked:  # expected today; clean up the process we deliberately leaked
            subprocess.run(["pkill", "-f", self.marker],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertTrue(leaked, "subprocess.run no longer leaks — proc_run may be dropped")


class NormalOperationTests(unittest.TestCase):
    def test_it_returns_a_completed_process(self) -> None:
        out = proc_run.run(["echo", "hello"], timeout=10,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout.strip(), "hello")
        self.assertIsInstance(out, subprocess.CompletedProcess)

    def test_a_non_zero_exit_is_returned_not_raised(self) -> None:
        out = proc_run.run(["bash", "-c", "exit 3"], timeout=10)
        self.assertEqual(out.returncode, 3)

    def test_the_child_is_never_in_the_callers_process_group(self) -> None:
        """The safety property: killing the group can never reach MIMIR itself."""
        out = proc_run.run(["bash", "-c", "echo $$; ps -o pgid= -p $$"], timeout=10,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        child_pgid = int(out.stdout.split()[-1])
        self.assertNotEqual(child_pgid, os.getpgid(0))

    def test_timeout_expired_carries_the_command(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            proc_run.run(["sleep", "5"], timeout=0.3)
        self.assertIn("sleep", str(caught.exception.cmd))


# Holds its peak a moment, as a real run does: a peak in a process's last tenth of a
# second, below the spawner's own, is between two samples.
_ALLOC = ("import sys, time; b = bytearray(int(sys.argv[1]) * 2**20); b[::4096] = b'x' * len(b[::4096]); "
          "time.sleep(0.3); sys.exit(int(sys.argv[2]))")


class MeasuredRunTests(unittest.TestCase):
    """A measured run reports the peak resident memory of its tree, reaped by wait4."""

    def _run(self, *args: str, timeout: float = 30, shell: bool = False):
        argv = (["bash", "-c", f"{sys.executable} -c \"{_ALLOC}\" {' '.join(args)}; exit $?"] if shell
                else [sys.executable, "-c", _ALLOC, *args])
        return proc_run.run(argv, timeout=timeout, rusage=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_the_peak_covers_what_the_child_touched(self) -> None:
        out = self._run("200", "0")
        self.assertEqual(out.returncode, 0)
        self.assertGreater(out.peak_rss_kb, 200 * 1024)
        self.assertLess(out.peak_rss_kb, 400 * 1024)

    def test_a_grandchild_s_peak_is_the_tree_s(self) -> None:
        """bash reaps the Python it ran, so its peak reaches the measured child."""
        out = self._run("150", "4", shell=True)
        self.assertEqual(out.returncode, 4)
        self.assertGreater(out.peak_rss_kb, 150 * 1024)

    def test_a_pipe_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            proc_run.run(["echo"], rusage=True, stdout=subprocess.PIPE)


if __name__ == "__main__":
    unittest.main()


class MeasuredWallTests(unittest.TestCase):
    def test_the_wall_time_ends_when_the_run_is_reaped_not_when_the_watchers_stop(self) -> None:
        slow = proc_run.SessionMemory.sample

        def sample(self) -> None:
            slow(self)
            time.sleep(0.3)
        from unittest import mock
        with mock.patch.object(proc_run.SessionMemory, "sample", sample):
            started = time.monotonic()
            done = proc_run.run(["sleep", "0.05"], rusage=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            outside = time.monotonic() - started
        self.assertGreaterEqual(done.wall_s, 0.05)
        self.assertLess(done.wall_s, outside - 0.1, (done.wall_s, outside))
