"""What a measurement stands on: the rank test on two sets of draws, a scaling sweep, the
rebuild an edited header costs, and a profiler asked by name.
"""
from __future__ import annotations

import os
import unittest

from mimir.shared.bench import ratchet


class RankTestTests(unittest.TestCase):
    def test_draws_apart_rank_apart_and_mixed_draws_do_not(self) -> None:
        self.assertAlmostEqual(ratchet.rank_test([([1.0, 1.1, 1.05], [2.0, 2.1, 2.05])]), 0.05)
        self.assertGreater(ratchet.rank_test([([1.0, 2.0, 3.0], [1.5, 2.5, 3.5])]), 0.05)
        self.assertIsNone(ratchet.rank_test([([1.0, 2.0], [3.0, 4.0])]))
        # Larger samples go through the normal approximation and stay sound.
        self.assertLess(ratchet.rank_test([([1.0] * 30, [2.0] * 30)]), 1e-6)
        # For a throughput, larger is better.
        self.assertAlmostEqual(ratchet.better_by_rank([5.0, 5.1, 5.2], [3.0, 3.1, 3.2], "max"), 0.05)


class ScalingTests(unittest.TestCase):
    def test_amdahl_s_fraction_is_fitted_to_the_speedups(self) -> None:
        from mimir.shared.bench.profiling import scaling
        s = 0.2
        points = [(p, 1 / (s + (1 - s) / p)) for p in (2, 4, 8)]
        self.assertAlmostEqual(scaling.amdahl_fraction(points), 0.2, places=6)
        self.assertEqual(scaling.counts(6), [1, 2, 4, 6])
        self.assertEqual(scaling.counts(4, 8), [1, 2, 4, 8])
        self.assertIsNone(scaling.amdahl_fraction([(2, 1.5)]))

    def study(self, body: str, cores: tuple[int, int]) -> dict:
        import sys
        import tempfile
        from unittest import mock
        from mimir.shared.bench.profiling import Session, scaling
        from mimir.shared.bench.profiling.target import Target
        script = os.path.join(tempfile.mkdtemp(), "w.py")
        with open(script, "w") as fh:
            fh.write("import os, subprocess, sys, time\nn = int(os.environ['OMP_NUM_THREADS'])\n" + body)
        work = tempfile.mkdtemp()
        with mock.patch.object(scaling, "_cores", return_value=cores), \
                open(os.path.join(work, "profile.log"), "w") as log:
            return scaling.study(Target(argv=[sys.executable, script]), Session(work, log, 30))

    def test_a_time_that_rises_past_a_count_is_oversubscription(self) -> None:
        found = self.study("time.sleep(0.05 + 0.2 / n if n <= 2 else 0.4)\n", (4, 4))
        self.assertEqual((found["best_count"], found.get("oversubscribed")), (2, True), found)
        self.assertIn("past 2 threads the time rises again", found["diagnosis"])
        self.assertNotIn("amdahl_serial_fraction", found)

    def test_a_core_s_second_thread_is_one_point_past_the_cores(self) -> None:
        found = self.study("time.sleep(0.05 + 0.2 / min(n, 2) + (0.2 if n > 2 else 0))\n", (2, 4))
        self.assertEqual([(r["threads"], r.get("smt", False)) for r in found["counts"]],
                         [(1, False), (2, False), (4, True)])
        self.assertEqual(found["best_count"], 2)
        self.assertIn("second hardware thread", found["diagnosis"])

    def test_a_run_that_sets_its_threads_itself_is_said(self) -> None:
        spin = "import time\nend = time.time() + 0.3\nwhile time.time() < end: pass"
        found = self.study(f"ps = [subprocess.Popen([sys.executable, '-c', {spin!r}]) for _ in range(3)]\n"
                           "[p.wait() for p in ps]\n", (2, 2))
        self.assertGreater(found["counts"][0]["cores_busy"], 1.5, found)
        self.assertIn("sets its threads itself", found["diagnosis"])

    def test_an_env_prefix_is_given_each_count(self) -> None:
        from mimir.shared.bench.profiling import scaling
        from mimir.shared.bench.profiling.target import describe
        target = describe(["env", "OMP_NUM_THREADS=8", "FOO=1", "./solve", "OMP_NUM_THREADS=8"])
        self.assertEqual(scaling.given(target, 2), ["env", "OMP_NUM_THREADS=2", "FOO=1", "./solve", "OMP_NUM_THREADS=8"])

    def test_amdahl_s_cap_is_never_below_the_speedup_measured(self) -> None:
        found = self.study("time.sleep(0.02 + 0.4 / n)\n", (4, 4))
        self.assertGreaterEqual(found["amdahl_speedup_cap"], found["counts"][-1]["speedup"], found)

    def test_a_real_command_is_timed_at_each_count(self) -> None:
        import sys
        import tempfile
        from unittest import mock
        from mimir.shared.bench.profiling import Session, scaling
        from mimir.shared.bench.profiling.target import Target
        script = os.path.join(tempfile.mkdtemp(), "w.py")
        with open(script, "w") as fh:
            fh.write("import os, time\ntime.sleep(0.2 / int(os.environ['OMP_NUM_THREADS']) + 0.05)\n")
        work = tempfile.mkdtemp()
        with mock.patch.object(scaling, "_cores", return_value=(4, 4)), \
                open(os.path.join(work, "profile.log"), "w") as log:
            found = scaling.study(Target(argv=[sys.executable, script]), Session(work, log, 30))
        self.assertEqual([r["threads"] for r in found["counts"]], [1, 2, 4])
        self.assertGreater(found["counts"][-1]["speedup"], 1.5)
        self.assertIn("amdahl_serial_fraction", found)


class BuildTraceTests(unittest.TestCase):
    def test_an_edit_of_a_header_everything_includes_is_said(self) -> None:
        import tempfile
        from mimir.shared.bench import build_trace
        root = tempfile.mkdtemp()
        header = os.path.join(root, "src", "grid.h")
        os.makedirs(os.path.join(root, "build", "obj"))
        os.makedirs(os.path.dirname(header))
        open(header, "w").close()
        for i in range(8):
            with open(os.path.join(root, "build", "obj", f"k{i}.d"), "w") as fh:
                fh.write(f"obj/k{i}.o: ../src/k{i}.c \\\n ../src/grid.h\n../src/grid.h:\n")
        # One target in CMake's form, its paths absolute.
        with open(os.path.join(root, "build", "compiler_depend.make"), "w") as fh:
            fh.write(f"main.o: {root}/src/main.c {header}\n")
        rules = build_trace.rules_under(root)
        self.assertEqual(len(build_trace.dependents(rules, header)), 9)
        note = build_trace.rebuild_note(root, [header, os.path.join(root, "src", "k0.c")], 300.0)
        self.assertIn("src/grid.h recompiles 9 files", note)
        self.assertIsNone(build_trace.rebuild_note(root, [header], 10.0))


class ProfilerToolTests(unittest.TestCase):
    """A profile may be asked of a profiler other than the one chosen."""

    def test_the_profiler_named_is_the_one_that_runs_or_says_why_not(self) -> None:
        import sys
        import tempfile
        from unittest import mock
        from mimir.shared.bench import profiling
        work = tempfile.mkdtemp()
        script = os.path.join(work, "w.py")
        with open(script, "w") as fh:
            fh.write("def spin():\n    return sum(i * i for i in range(300000))\nspin()\n")
        out = os.path.join(work, "prof")
        os.makedirs(out)
        found = profiling.profile([sys.executable, script], out, work, [script], tool="cprofile",
                                  code=[script], timeout=60)
        self.assertEqual(found["tool"], "cprofile")
        with mock.patch.object(profiling.cpu.shutil, "which", return_value=None):
            missed = profiling.profile([sys.executable, script], out, work, [script], tool="py-spy",
                                       timeout=60)
        self.assertIn("py-spy", missed["unavailable"])


