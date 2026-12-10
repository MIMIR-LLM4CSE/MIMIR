"""What a measurement stands on: the rank test on two sets of draws, a scaling sweep, the
rebuild an edited header costs, and a profiler asked by name.
"""
from __future__ import annotations

import os
import unittest

from mimir.shared.bench import ratchet


class RankTestTests(unittest.TestCase):
    def test_draws_apart_rank_apart_and_mixed_draws_do_not(self) -> None:
        self.assertAlmostEqual(ratchet.rank_test([1.0, 1.1, 1.05], [2.0, 2.1, 2.05]), 0.05)
        self.assertGreater(ratchet.rank_test([1.0, 2.0, 3.0], [1.5, 2.5, 3.5]), 0.05)
        self.assertIsNone(ratchet.rank_test([1.0, 2.0], [3.0, 4.0]))
        # Larger samples go through the normal approximation and stay sound.
        self.assertLess(ratchet.rank_test([1.0] * 30, [2.0] * 30), 1e-6)
        # For a throughput, larger is better.
        self.assertAlmostEqual(ratchet.better_by_rank([5.0, 5.1, 5.2], [3.0, 3.1, 3.2], "max"), 0.05)


class ScalingTests(unittest.TestCase):
    def test_amdahl_s_fraction_is_fitted_to_the_speedups(self) -> None:
        from mimir.shared.bench.profiling import scaling
        s = 0.2
        points = [(p, 1 / (s + (1 - s) / p)) for p in (2, 4, 8)]
        self.assertAlmostEqual(scaling.amdahl_fraction(points), 0.2, places=6)
        self.assertEqual(scaling.counts(6), [1, 2, 4, 6])
        self.assertIsNone(scaling.amdahl_fraction([(2, 1.5)]))

    def test_a_real_command_is_timed_at_each_count(self) -> None:
        import sys
        import tempfile
        from unittest import mock
        from mimir.shared.bench.profiling import scaling
        from mimir.shared.bench.profiling.target import Target
        script = os.path.join(tempfile.mkdtemp(), "w.py")
        with open(script, "w") as fh:
            fh.write("import os, time\ntime.sleep(0.2 / int(os.environ['OMP_NUM_THREADS']) + 0.05)\n")
        work = tempfile.mkdtemp()
        with mock.patch.object(scaling, "_cores", return_value=4), \
                open(os.path.join(work, "profile.log"), "w") as log:
            found = scaling.study(Target(argv=[sys.executable, script]), work, log, 30)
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


