"""What a trial is judged on: the metrics a program prints, the field norms, the
requirements, the ratchet's verdicts, the build, and Amdahl's ceiling of an edit."""

import os
import shutil
import tempfile
import textwrap
import time
import unittest

from mimir.shared.bench import build, ceiling, config, metrics, ratchet
from mimir.shared.bench.errors import BenchError

try:
    import numpy as _np
    _HAVE_NUMPY = True
except ImportError:
    _np = None
    _HAVE_NUMPY = False


def _script(path: str, body: str) -> str:
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)
    return path


class _TmpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)


class CoerceTests(unittest.TestCase):
    """Which strings become which Python values."""

    def test_words_are_flags_and_numbers_are_numbers(self) -> None:
        for text, want in (("true", True), ("True", True), ("yes", True),
                           ("false", False), ("False", False), ("no", False)):
            with self.subTest(text=text):
                self.assertIs(metrics.coerce(text), want)
        for text, want in (("42", 42), ("3.5", 3.5), ("/abs/path", "/abs/path")):
            with self.subTest(text=text):
                self.assertEqual(metrics.coerce(text), want)

    def test_zero_and_one_stay_numbers(self) -> None:
        """``0`` and ``1`` stay numbers, never booleans."""
        for text in ("0", "1"):
            got = metrics.coerce(text)
            self.assertNotIsInstance(got, bool, f"{text!r} came back as a flag")
            self.assertEqual(got, int(text))


class ParseMetricsBlockTests(unittest.TestCase):
    def test_block_is_parsed(self) -> None:
        stdout = textwrap.dedent("""\
            noise line
            PROXY_METRICS_BEGIN
            misfit=1.23e-3
            time_s=4.72
            converged=true
            output_file=/abs/out.npz
            PROXY_METRICS_END
            trailing noise
        """)
        m = metrics.parse_metrics_block(stdout)
        self.assertEqual(m["misfit"], 1.23e-3)
        self.assertEqual(m["time_s"], 4.72)
        self.assertIs(m["converged"], True)
        self.assertEqual(m["output_file"], "/abs/out.npz")
        self.assertNotIn("_fallback_scan", m)

    def test_fallback_scan_does_not_leak_marker(self) -> None:
        # No block markers -> fallback scan path. Must NOT inject _fallback_scan.
        stdout = "time_s=2.0\ndof=100\n"
        m = metrics.parse_metrics_block(stdout)
        self.assertEqual(m.get("time_s"), 2.0)
        self.assertEqual(m.get("dof"), 100)
        self.assertNotIn("_fallback_scan", m)


class EvaluateRequirementsTests(unittest.TestCase):
    def test_operators(self) -> None:
        mets = {"time_s": 5.0, "misfit": 0.001}
        reqs = [
            {"metric": "time_s", "operator": "lt", "threshold": 10},
            {"metric": "misfit", "operator": "lte", "threshold": 0.001},
        ]
        res = metrics.evaluate_requirements(mets, reqs)
        self.assertTrue(res["passed"])

    def test_missing_metric_fails(self) -> None:
        res = metrics.evaluate_requirements({}, [{"metric": "x", "operator": "lt", "threshold": 1}])
        self.assertFalse(res["passed"])
        self.assertEqual(res["results"][0]["note"], "metric not found in results")

    def test_non_numeric_fails(self) -> None:
        res = metrics.evaluate_requirements(
            {"x": "abc"}, [{"metric": "x", "operator": "gt", "threshold": 1}]
        )
        self.assertFalse(res["passed"])

    def test_invalid_operator_fails(self) -> None:
        res = metrics.evaluate_requirements(
            {"x": 1}, [{"metric": "x", "operator": "approx", "threshold": 1}]
        )
        self.assertFalse(res["passed"])


class FieldNormsTests(unittest.TestCase):
    def test_identical_fields_have_zero_error(self) -> None:
        a = _np.array([1.0, 2.0, 3.0])
        r = metrics.field_norms(a, a.copy())
        self.assertEqual(r["l2_abs"], 0.0)
        self.assertEqual(r["l2_rel"], 0.0)
        self.assertEqual(r["linf_rel"], 0.0)

    def test_known_relative_error(self) -> None:
        a = _np.array([0.0, 3.0, 4.0])   # ||a|| = 5
        b = _np.array([0.0, 3.0, 0.0])   # diff = [0,0,4], ||diff|| = 4
        r = metrics.field_norms(a, b)
        self.assertAlmostEqual(r["l2_abs"], 4.0)
        self.assertAlmostEqual(r["l2_rel"], 0.8)

    def test_shape_mismatch_flattens_and_flags(self) -> None:
        r = metrics.field_norms(_np.zeros((2, 2)), _np.zeros(3))
        self.assertIn("shape_error", r)
        self.assertEqual(r["l2_abs"], 0.0)

    def test_zero_norm_reference_yields_none_rel(self) -> None:
        r = metrics.field_norms(_np.zeros(3), _np.zeros(3))
        self.assertIsNone(r["l2_rel"])
        self.assertIsNone(r["linf_rel"])


    def test_a_field_is_read_a_block_at_a_time_to_the_same_norms(self) -> None:
        from unittest import mock
        a = _np.arange(10.0)
        b = a + _np.array([0.0] * 9 + [3.0])
        whole = metrics.field_norms(a, b)
        with mock.patch.object(metrics, "_BLOCK", 3):
            self.assertEqual(metrics.field_norms(a, b), whole)
            self.assertFalse(metrics.finite_check(_np.array([1.0, 2.0, 3.0, _np.nan])))

    def test_a_npy_field_is_mapped_not_read(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        _np.save(os.path.join(tmp, "u.npy"), _np.ones(4))
        _np.savez(os.path.join(tmp, "v.npz"), v=_np.zeros(2))
        self.assertIsInstance(metrics.load_field(os.path.join(tmp, "u.npy")), _np.memmap)
        self.assertEqual(list(metrics.load_field(os.path.join(tmp, "v.npz"))), [0.0, 0.0])
        self.assertIsNone(metrics.load_field(os.path.join(tmp, "absent.npy")))


@unittest.skipUnless(_HAVE_NUMPY, "numpy required")
class FiniteCheckTests(unittest.TestCase):
    def test_finite_field(self) -> None:
        self.assertTrue(metrics.finite_check(_np.array([1.0, 2.0, -3.5])))

    def test_nan_and_inf_are_not_finite(self) -> None:
        self.assertFalse(metrics.finite_check(_np.array([1.0, _np.nan])))
        self.assertFalse(metrics.finite_check(_np.array([1.0, _np.inf])))

    def test_empty_or_none_is_not_finite(self) -> None:
        self.assertFalse(metrics.finite_check(_np.array([])))
        self.assertFalse(metrics.finite_check(None))


class IsImprovementTests(unittest.TestCase):
    def test_min_goal(self) -> None:
        self.assertTrue(ratchet.is_improvement(3.0, 5.0, "min"))
        self.assertFalse(ratchet.is_improvement(5.0, 5.0, "min"))
        self.assertFalse(ratchet.is_improvement(6.0, 5.0, "min"))

    def test_max_goal(self) -> None:
        self.assertTrue(ratchet.is_improvement(6.0, 5.0, "max"))
        self.assertFalse(ratchet.is_improvement(5.0, 5.0, "max"))

    def test_min_improvement_margin(self) -> None:
        # needs to beat 10 by >10% -> < 9.0
        self.assertFalse(ratchet.is_improvement(9.5, 10.0, "min", 0.1))
        self.assertTrue(ratchet.is_improvement(8.5, 10.0, "min", 0.1))

    def test_missing_incumbent_is_improvement(self) -> None:
        self.assertTrue(ratchet.is_improvement(1.0, None, "min"))
        self.assertFalse(ratchet.is_improvement(None, 1.0, "min"))


class RatchetVerdictTests(unittest.TestCase):
    def test_one_objective_judges_as_the_ratchet_always_did(self) -> None:
        t = [{"metric": "t", "goal": "min"}]
        cases = [
            ("first feasible", True, 5.0, None, "accept"),
            ("feasible improvement", True, 4.0, 5.0, "accept"),
            ("feasible, no improvement", True, 5.0, 5.0, "reject"),
            ("infeasible with an incumbent", False, 4.0, 5.0, "reject"),
            ("infeasible without one", False, 4.0, None, None),
            # Feasible, but it measured no value: nothing to keep as the best.
            ("no value", True, None, None, None),
        ]
        for label, feasible, value, best, expected in cases:
            with self.subTest(label):
                found = ratchet.objectives_verdict(feasible, {"t": value} if value is not None else {},
                                                   None if best is None else {"t": best}, t, {"t": 0.0})[0]
                self.assertEqual(found, expected)


class RepeatTests(unittest.TestCase):
    def test_a_noisy_metric_is_drawn_three_times_unless_asked(self) -> None:
        self.assertEqual(ratchet.effective_repeat(0, "time_s"), 3)
        self.assertEqual(ratchet.effective_repeat(0, "l2_rel"), 1)
        self.assertEqual(ratchet.effective_repeat(5, "l2_rel"), 5)


class BuildTests(_TmpTest):
    def test_output_is_logged_and_the_code_reported(self) -> None:
        sh = _script(os.path.join(self.root, "b.sh"), "echo out; echo err 1>&2; exit 3\n")
        rec = build.run(self.root, sh, self.root, name="k")
        self.assertEqual((rec["status"], rec["returncode"]), ("failed", 3))
        self.assertIsInstance(rec["duration_s"], float)
        log = open(build.log_path(self.root)).read()
        self.assertIn("out", log)
        self.assertIn("err", log)
        self.assertEqual(build.run(self.root, _script(os.path.join(self.root, "ok.sh"), "true\n"),
                                   self.root)["status"], "ok")

    def test_a_missing_program_is_a_launch_error(self) -> None:
        rec = build.run(self.root, os.path.join(self.root, "nope"), self.root)
        self.assertEqual(rec["status"], "launch_error")

    def test_a_shell_line_or_a_bad_directory_is_invalid(self) -> None:
        self.assertIn("&&", build.run(self.root, "make && make install", self.root)["error"])
        rec = build.run(self.root, "make", self.root, cwd="nope")
        self.assertEqual(rec["status"], "invalid")
        self.assertIn("build.cwd", rec["error"])

    def test_the_declared_spelling_of_a_linked_directory_is_kept(self) -> None:
        """CMake compares against the logical path it was configured with."""
        real, link = os.path.join(self.root, "real"), os.path.join(self.root, "link")
        os.makedirs(real)
        os.symlink(real, link)
        sh = _script(os.path.join(self.root, "b.sh"), 'echo "at=$(pwd)"\n')
        rec = build.run(self.root, sh, self.root, cwd="link", env={"CC": "my-cc"})
        self.assertEqual(rec["cwd"], link)
        log = open(build.log_path(self.root)).read()
        self.assertIn(f"at={link}", log)
        self.assertIn("CC=my-cc", log)

    def test_a_timeout_kills_the_whole_group(self) -> None:
        """make -j forks; killing only the shell would leave compilers running."""
        marker = os.path.join(self.root, "grandchild.pid")
        sh = _script(os.path.join(self.root, "b.sh"), f"sh -c 'echo $$ > {marker}; sleep 30' &\nsleep 30\n")
        rec = build.run(self.root, sh, self.root, timeout_s=1)
        self.assertEqual(rec["status"], "timeout")
        time.sleep(0.5)
        with self.assertRaises(OSError):
            os.kill(int(open(marker).read().strip()), 0)

    def test_the_configuration_refuses_a_shell_line(self) -> None:
        text = textwrap.dedent('''
            name = "k"
            [code]
            paths = ["k.c"]
            [build]
            cmd = "make; make install"
            [run]
            cmd = "./k"
            [goal]
            minimize = "time_s"
            ''')
        with self.assertRaises(BenchError) as caught:
            config.parse(text)
        self.assertIn("build.cmd", str(caught.exception))


class GoalTests(unittest.TestCase):
    _BASE = '''
        name = "k"
        [code]
        paths = ["k.c"]
        [run]
        cmd = "./k"
        [goal]
        minimize = "time_s"
        '''

    def test_the_other_objectives_carry_their_tolerance(self) -> None:
        cfg = config.parse(textwrap.dedent(self._BASE) + 'also = [{metric = "peak_rss_mb", tolerance = 0.1}]\n')
        self.assertEqual(cfg.goal.also, ({"metric": "peak_rss_mb", "goal": "min", "tolerance": 0.1},))

    def test_a_key_the_bench_does_not_read_is_refused(self) -> None:
        for extra in ('constraints = []\n', 'also = [{metric = "m", goal = "less"}]\n'):
            with self.subTest(extra=extra), self.assertRaises(BenchError):
                config.parse(textwrap.dedent(self._BASE) + extra)


class CeilingTests(_TmpTest):
    """An edit whose files hold too little of the best's time is said before its verdict."""

    _PROFILE = {"tool": "py-spy", "samples": 4000, "files": {"a.py": 0.9, "b.py": 0.01},
                "reach": {"a.py": 0.9, "b.py": 0.01}, "outside": {}}

    def test_an_edit_of_a_cold_file_cannot_gain_the_margin(self) -> None:
        said = ceiling.warning(self._PROFILE, ["b.py"], ["a.py", "b.py"], self.root, 0.05)
        self.assertIn("b.py 1.0%", said)
        self.assertIn("5.0% margin", said)

    def test_a_hot_file_a_new_file_or_no_profile_says_nothing(self) -> None:
        self.assertIsNone(ceiling.warning(self._PROFILE, ["a.py"], ["a.py", "b.py"], self.root, 0.05))
        self.assertIsNone(ceiling.warning(self._PROFILE, ["c.py"], ["a.py", "b.py"], self.root, 0.05))
        self.assertIsNone(ceiling.warning(None, ["b.py"], ["a.py", "b.py"], self.root, 0.05))


if __name__ == "__main__":
    unittest.main()


class MeasureQueueTests(unittest.TestCase):
    """One timed measure at a time on a machine: a second waits, and says behind what."""

    def test_a_second_measure_waits_for_the_first_and_says_who_holds_it(self) -> None:
        import threading
        from mimir.shared.bench import measure_queue
        held, release = threading.Event(), threading.Event()

        def first() -> None:
            with measure_queue.measuring("bench a, trial 1"):
                held.set()
                release.wait(5)

        t = threading.Thread(target=first)
        t.start()
        held.wait(5)
        threading.Timer(0.3, release.set).start()
        with measure_queue.measuring("bench b, trial 1") as queued:
            self.assertEqual(queued["behind"], "bench a, trial 1")
        t.join(5)
        self.assertGreater(queued["waited_s"], 0)
        with measure_queue.measuring("bench b, trial 2") as alone:
            self.assertNotIn("behind", alone)


class DrawMemoryTests(unittest.TestCase):
    """A draw carries every process's peak summed and the harness's region; an accepted
    trial that grew its memory, and a build dwarfing the measure, are said."""

    def test_a_draw_carries_the_summed_peak_and_the_region(self) -> None:
        from mimir.shared.bench import runner
        cfg = config.BenchConfig(name="k", code_paths=("src",), run=config.Run(cmd="x"), goal=config.Goal("time_s", "min"))
        row = runner.draw_row(cfg, "", 2.0, {"time_s": 1.5, "count": 4, "peak_kb": 2048, "peak_total_kb": 8192,
                                             "extra_kb": 1024}, 4096, 16384)
        self.assertEqual((row["time_s"], row["time_from"]), (1.5, "region"))
        self.assertEqual((row["peak_rss_mb"], row["peak_rss_total_mb"]), (4.0, 16.0))
        self.assertEqual((row["region_peak_rss_mb"], row["region_peak_rss_total_mb"], row["region_extra_mb"],
                          row["regions"]), (2.0, 8.0, 1.0, 4))

    def test_an_accepted_trial_that_grew_its_memory_is_named(self) -> None:
        from mimir.shared.bench import measure
        said = measure.memory_warning({"peak_rss_total_mb": 300, "peak_rss_mb": 100},
                                      {"peak_rss_total_mb": 200, "peak_rss_mb": 100}, "time_s")
        self.assertIn("peak_rss_total_mb grew +50%", said)
        self.assertIsNone(measure.memory_warning({"peak_rss_mb": 110}, {"peak_rss_mb": 100}, "time_s"))
        self.assertIsNone(measure.memory_warning({"peak_rss_mb": 300}, {"peak_rss_mb": 100}, "peak_rss_mb"))

    def test_a_build_dwarfing_the_measure_is_said(self) -> None:
        from mimir.shared.bench import measure
        self.assertIn("every trial pays it", measure.build_warning(600, 20))
        self.assertIsNone(measure.build_warning(600, 400))
        self.assertIsNone(measure.build_warning(60, 1))
