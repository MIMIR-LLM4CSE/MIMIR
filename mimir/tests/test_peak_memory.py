"""A case's peak memory as ``proc_run`` measures it around the process tree: the largest
resident set, which the code cannot forge, and every process's own peak summed."""

import shutil
import subprocess
import sys
import unittest

from mimir.shared.bench import proc_run




_RANK = "import time; b = bytearray(80 * 2**20); b[::4096] = b'x' * len(b[::4096]); time.sleep(0.5)"


class RanksTests(unittest.TestCase):
    """An MPI run's memory is its ranks' peaks summed, beside the largest one."""

    def test_the_ranks_of_a_local_mpirun_are_summed(self) -> None:
        if not shutil.which("mpirun"):
            self.skipTest("mpirun is not installed")
        out = proc_run.run(["mpirun", "--oversubscribe", "-np", "3", sys.executable, "-c", _RANK],
                           rusage=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if out.returncode != 0:
            self.skipTest("mpirun cannot start ranks here")
        # The largest is one process; the total also holds the other ranks, each at its peak.
        self.assertGreater(out.peak_rss_kb, 80 * 1024)
        self.assertGreater(out.peak_rss_total_kb, out.peak_rss_kb + 2 * 80 * 1024)
        self.assertGreaterEqual(out.processes, 4)          # three ranks and mpirun

    def test_a_small_child_of_a_large_process_is_not_given_its_memory(self) -> None:
        """Linux hands the spawner's peak to the child's ru_maxrss across exec: a 10 MB
        program launched from a 300 MB process must still read about 10 MB."""
        ballast = bytearray(300 * 2**20)
        ballast[::4096] = b"x" * len(ballast[::4096])
        out = proc_run.run([sys.executable, "-c", "import time; time.sleep(0.3)"], rusage=True, timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        del ballast
        self.assertLess(out.peak_rss_kb, 100 * 1024)

    def test_one_process_s_total_is_its_own_peak(self) -> None:
        out = proc_run.run([sys.executable, "-c", _RANK], rusage=True, timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(out.processes, 1)
        self.assertLess(abs(out.peak_rss_total_kb - out.peak_rss_kb), 8 * 1024)


if __name__ == "__main__":
    unittest.main()
