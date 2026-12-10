"""The proxy helper library (``servers/proxy/_lib/``): consolidated helpers, correctness
fixes, and integrity guards (reserved metrics, ``time_s`` plausibility, returncode gate).
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"

from mimir.servers.proxy._lib.store import Store
from mimir.servers.proxy._lib import execute, procs, report
from mimir.shared.bench import metrics, ratchet
from mimir.tests.support.proxy import _TmpStorageTest, pin_local_scheduler
from mimir.shared.atomic import write_json
from mimir.shared.atomic import read_json
from mimir.servers.proxy._lib import ratchet_store

try:
    import numpy as _np
    _HAVE_NUMPY = True
except ImportError:
    _np = None
    _HAVE_NUMPY = False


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

    def test_a_one_second_measurement_survives_the_plausibility_guard(self) -> None:
        """`time_s=1` is a plausible second, and the ratchet's default objective.

        Coerced to True it failed `normalize_time_metrics`'s deliberate bool
        exclusion, so the reported time was discarded and wall time substituted —
        silently rewriting the objective for any run landing on exactly one second.
        """
        m = {"time_s": metrics.coerce("1")}
        metrics.normalize_time_metrics(m, 1.2)
        self.assertEqual(m["time_s"], 1)
        self.assertNotIn("time_s_ignored", m)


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


class SelectBestCaseTests(unittest.TestCase):
    def test_passing_case_with_lowest_time_wins(self) -> None:
        best, t = ratchet.select_best_case([("a", True, 5.0), ("b", True, 3.0), ("c", True, 8.0)])
        self.assertEqual(best, "b")
        self.assertEqual(t, 3.0)

    def test_failing_case_never_selected(self) -> None:
        best, t = ratchet.select_best_case([("a", False, 1.0), ("b", False, 2.0)])
        self.assertIsNone(best)
        self.assertIsNone(t)

    def test_none_time_sorts_last(self) -> None:
        # A passing case with a real time must beat a passing case whose time is None,
        # regardless of order (this was the pre-fix bug).
        best, t = ratchet.select_best_case([("a", True, None), ("b", True, 3.0)])
        self.assertEqual(best, "b")
        self.assertEqual(t, 3.0)

    def test_all_none_keeps_first_passing(self) -> None:
        best, t = ratchet.select_best_case([("a", True, None), ("b", True, None)])
        self.assertEqual(best, "a")
        self.assertIsNone(t)


class CaseRequirementsTests(unittest.TestCase):
    def test_a_case_carrying_its_requirements_is_judged_by_them(self) -> None:
        """A merge's suite holds each source's cases with that source's requirements."""
        from mimir.servers.proxy import _proxy_runner
        session = [{"metric": "l2_rel", "operator": "lt", "threshold": 1e-6},
                   {"metric": "convergence_order", "operator": "gt", "threshold": 1.5}]
        plan = _proxy_runner._Plan.from_config({"requirements": session}, [])
        self.assertEqual(plan.requirements_for({"case_id": "a"}), session[:1])
        own = [{"metric": "time_s", "operator": "lt", "threshold": 5.0}]
        self.assertEqual(plan.requirements_for({"case_id": "pa/a", "requirements": own}), own)
        self.assertEqual(plan.requirements_for({"case_id": "pb/a", "requirements": []}), [])


class TotalTimeTests(unittest.TestCase):
    def test_each_case_at_its_fastest_configuration_summed(self) -> None:
        self.assertEqual(ratchet.total_time([("iso", True, 2.0), ("iso", True, 1.5), ("tti", True, 4.0),
                                             ("tti", False, 1.0)]), 5.5)

    def test_a_case_with_no_passing_configuration_has_no_total(self) -> None:
        self.assertIsNone(ratchet.total_time([("iso", True, 2.0), ("tti", False, 1.0)]))
        self.assertIsNone(ratchet.total_time([("iso", True, 2.0), ("tti", True, None)]))
        self.assertIsNone(ratchet.total_time([]))


class DiffRunDirsTests(unittest.TestCase):
    def _make_run(self, root: str, name: str, config: dict, metrics: dict) -> str:
        d = os.path.join(root, name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "config.json"), "w") as fh:
            json.dump(config, fh)
        with open(os.path.join(d, "metrics.json"), "w") as fh:
            json.dump(metrics, fh)
        return d

    def test_numeric_and_nonnumeric_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a = self._make_run(tmp, "a", {"n": 64, "mode": "cpu"},
                               {"time_s": 10.0, "label": "old"})
            b = self._make_run(tmp, "b", {"n": 128, "mode": "cpu"},
                               {"time_s": 8.0, "label": "new"})
            diff = report._diff_run_dirs(a, b)
            self.assertEqual(diff["config_diff"], {"n": [64, 128]})
            self.assertNotIn("mode", diff["config_diff"])
            md = diff["metrics_diff"]
            self.assertEqual(md["time_s"]["a"], 10.0)
            self.assertEqual(md["time_s"]["b"], 8.0)
            self.assertEqual(md["time_s"]["delta"], -2.0)
            self.assertAlmostEqual(md["time_s"]["pct_change"], -20.0)
            # non-numeric metric change is reported as {a, b}
            self.assertEqual(md["label"], {"a": "old", "b": "new"})


class SealReferenceTests(_TmpStorageTest):
    """Integration test for seal_reference using a tiny real proxy subprocess."""

    def setUp(self) -> None:
        super().setUp()
        root = self.root

        # A minimal proxy: emits a metrics block + writes an .npz field.
        self._proxy = os.path.join(root, "tiny_proxy.py")
        with open(self._proxy, "w") as fh:
            fh.write(textwrap.dedent("""\
                import argparse, numpy as np
                p = argparse.ArgumentParser()
                p.add_argument("--output", required=True)
                a = p.parse_args()
                np.savez(a.output, field=np.arange(16, dtype=np.float64))
                print("PROXY_METRICS_BEGIN")
                print("time_s=0.01")
                print("misfit=0.5")
                print(f"output_file={a.output}")
                print("PROXY_METRICS_END")
            """))

    def test_seal_reference_stores_metrics_and_output(self) -> None:
        entry = {
            "name": "tiny",
            "executable_path": self._proxy,
            "run_cmd_template": f"{sys.executable} {{executable}} --output {{output_file}}",
            "output_format": "npz",
        }
        result, error = execute.seal_reference(self.st, entry, "tiny_ref")
        self.assertIsNone(error, msg=str(error))
        self.assertEqual(result["reference_name"], "tiny_ref")
        self.assertEqual(result["metrics"]["misfit"], 0.5)
        # output_file is consumed (stored), not echoed back as a metric.
        self.assertNotIn("output_file", result["metrics"])
        self.assertTrue(os.path.isfile(os.path.join(result["ref_dir"], "metrics.json")))
        self.assertTrue(result["output_stored"] and os.path.isfile(result["output_stored"]))

    def test_seal_reference_reports_launch_failure(self) -> None:
        entry = {
            "name": "broken",
            "executable_path": "/nonexistent/exe",
            "run_cmd_template": "/nonexistent/exe --output {output_file}",
            "output_format": "npz",
        }
        result, error = execute.seal_reference(self.st, entry, "broken_ref")
        self.assertEqual(result, {})
        self.assertIsNotNone(error)
        self.assertEqual(error.get("status"), "error")
        self.assertIn("error", error)


@unittest.skipUnless(_HAVE_NUMPY, "numpy required")
class PostRunFinalizeTests(_TmpStorageTest):
    """A detached run must settle with the same metrics a synchronous one gets.

    The invariants (`finite`, lifted error norms, `conservation_residual`) are
    computed server-side precisely so the proxy cannot forge them — a detached
    path that skips them hands the ratchet an unguarded metrics.json.
    """

    def setUp(self) -> None:
        super().setUp()

        # Sealed reference: a field plus a conserved quantity to compare against.
        import numpy as np
        rd = self.st.reference_dir("ref1")
        os.makedirs(rd, exist_ok=True)
        np.savez(os.path.join(rd, "output.npz"), field=np.arange(16, dtype=np.float64))
        write_json(os.path.join(rd, "metrics.json"),
                                 {"mass": 120.0, "time_s": 1.0})
        write_json(self.st.registry_path(), {"tiny": {
            "name": "tiny", "executable_path": "/bin/true",
            "run_cmd_template": "true", "output_format": "npz",
            "conserved_metric": "mass",
        }})

    def _run_dir(self, mass: float = 120.0) -> str:
        import numpy as np
        d = procs.new_run_dir(self.st.proxy_runs_dir("tiny"))
        np.savez(os.path.join(d, "output.npz"), field=np.arange(16, dtype=np.float64))
        with open(procs.run_log_path(d), "w") as fh:
            fh.write("PROXY_METRICS_BEGIN\n"
                     "time_s=0.5\n"
                     f"mass={mass}\n"
                     "PROXY_METRICS_END\n")
        return d

    def test_detached_run_carries_the_invariants(self) -> None:
        d = self._run_dir()
        execute._post_run_finalize(self.st, d, "tiny", "ref1", "npz", wall_s=0.6, returncode=0)
        m = read_json(os.path.join(d, "metrics.json"))

        self.assertEqual(m["comparison_to_reference"]["reference"], "ref1")
        # Error norms lifted to top level so requirements can gate on them.
        self.assertIn("l2_rel", m)
        self.assertEqual(m["l2_rel"], m["comparison_to_reference"]["l2_rel"])
        self.assertEqual(m["finite"], 1)
        self.assertEqual(m["conservation_residual"], 0.0)
        # And the shared settling still applies.
        self.assertEqual(m["wall_time_s"], 0.6)
        self.assertEqual(m["returncode"], 0)

    def test_conservation_drift_surfaces_as_a_metric(self) -> None:
        d = self._run_dir(mass=126.0)
        execute._post_run_finalize(self.st, d, "tiny", "ref1", "npz", wall_s=0.6, returncode=0)
        m = read_json(os.path.join(d, "metrics.json"))
        self.assertAlmostEqual(m["conservation_residual"], 0.05, places=6)

    def test_unknown_proxy_still_settles(self) -> None:
        d = self._run_dir()
        execute._post_run_finalize(self.st, d, "ghost", "ref1", "npz", wall_s=0.6, returncode=0)
        m = read_json(os.path.join(d, "metrics.json"))
        self.assertEqual(m["finite"], 1)          # entry-independent invariant
        self.assertNotIn("conservation_residual", m)   # needs conserved_metric


class RunLifecycleTests(_TmpStorageTest):
    def test_new_run_dir_creates_start_time_and_suffix(self) -> None:
        base = os.path.join(self.root, "runs", "p")
        d = procs.new_run_dir(base, tag_suffix="scase_0")
        self.assertTrue(os.path.isdir(d))
        self.assertTrue(os.path.basename(d).endswith("_scase_0"))
        self.assertTrue(os.path.isfile(os.path.join(d, "start_time")))

    def test_write_run_config(self) -> None:
        d = procs.new_run_dir(self.root)
        procs.write_run_config(d, {"proxy_name": "p", "n": 3})
        with open(os.path.join(d, "config.json")) as fh:
            self.assertEqual(json.load(fh), {"proxy_name": "p", "n": 3})

    def test_launch_detached_records_pid_and_log(self) -> None:
        d = procs.new_run_dir(self.root)
        log = procs.run_log_path(d)
        pid = procs.launch_detached(
            [sys.executable, "-c", "print('hello from child')"], d, log_file=log, cwd=self.root,
        )
        self.assertEqual(procs._read_pid(d), pid)
        for _ in range(50):  # wait for the detached child to finish
            if not procs.is_running(pid):
                break
            import time as _t
            _t.sleep(0.1)
        with open(log) as fh:
            self.assertIn("hello from child", fh.read())

    def test_cancel_run_terminates_local_process(self) -> None:
        d = procs.new_run_dir(self.root)
        procs.launch_detached([sys.executable, "-c", "import time; time.sleep(60)"], d, cwd=self.root)
        result = procs.cancel_run(d)
        self.assertIn(result.get("cancelled"), ("sigterm", "sigkill"))

    def test_cancel_run_inactive_is_noop(self) -> None:
        d = procs.new_run_dir(self.root)  # no pid, no metrics -> state 'crashed'
        result = procs.cancel_run(d)
        self.assertEqual(result.get("note"), "Run is not active.")
        self.assertNotIn("cancelled", result)


class CancelOwnershipTests(_TmpStorageTest):
    """Run directories are shared by the workspace; stopping one is its session's alone."""

    def setUp(self) -> None:
        # Before the base: its cleanup must restore the environment the base set up in.
        self._env = unittest.mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": "s-a"})
        self._env.start()
        self.addCleanup(self._env.stop)
        super().setUp()
        pin_local_scheduler(self)
        os.environ.pop("MIMIR_HPC_JOBS_DIR", None)
        self.scancels: list[list[str]] = []
        orig = procs._scheduler_run
        procs._scheduler_run = self._fake_slurm
        self.addCleanup(setattr, procs, "_scheduler_run", orig)

    def _fake_slurm(self, argv, timeout, *, stdin=None, host=""):
        if argv[0] == "scancel":
            self.scancels.append(argv)
        out = "RUNNING" if argv[0] == "squeue" else ""
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    def _local_run(self, session: str) -> tuple[str, int]:
        with unittest.mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": session}):
            d = procs.new_run_dir(os.path.join(self.root, "runs", "p"))
        pid = procs.launch_detached(
            [sys.executable, "-c", "import time; time.sleep(60)"], d, cwd=self.root)
        self.addCleanup(lambda: procs.is_running(pid) and os.kill(pid, 9))
        return d, pid

    def _scheduler_run(self, session: str, job_id: int, build_id: int | None = None) -> str:
        with unittest.mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": session}):
            d = procs.new_run_dir(os.path.join(self.root, "runs", "p"))
            for name, jid in (("slurm_job_id", job_id), ("build_slurm_job_id", build_id)):
                if jid is None:
                    continue
                with open(os.path.join(d, name), "w") as fh:
                    fh.write(str(jid))
                procs._record_job_dir(str(jid), **{procs._SLURM_HOST_FILE: ""})
        return d

    def test_another_sessions_local_run_is_not_killed(self) -> None:
        d, pid = self._local_run("s-b")
        result = procs.cancel_run(d)
        self.assertIn("error", result)
        self.assertTrue(procs.is_running(pid))

    def test_a_parent_stops_its_sub_agents_local_run(self) -> None:
        d, _pid = self._local_run("s-a/subagents/sub-1")
        result = procs.cancel_run(d)
        self.assertIn(result.get("cancelled"), ("sigterm", "sigkill"))

    def test_a_sub_agent_does_not_stop_its_parents_local_run(self) -> None:
        d, pid = self._local_run("s-a")
        with unittest.mock.patch.dict(os.environ, {"MIMIR_SESSION_ID": "s-a/subagents/sub-1"}):
            self.assertIn("error", procs.cancel_run(d))
        self.assertTrue(procs.is_running(pid))

    def test_a_run_dir_without_an_owner_is_not_killed(self) -> None:
        d, pid = self._local_run("s-a")
        os.remove(os.path.join(d, procs._OWNER_FILE))
        self.assertIn("error", procs.cancel_run(d))
        self.assertTrue(procs.is_running(pid))

    def test_own_slurm_run_is_cancelled_build_first(self) -> None:
        d = self._scheduler_run("s-a", 9001, build_id=9000)
        result = procs.cancel_run(d)
        self.assertEqual(result.get("cancelled"), "slurm")
        self.assertEqual(self.scancels, [["scancel", "9000"], ["scancel", "9001"]])

    def test_another_sessions_slurm_run_is_not_cancelled(self) -> None:
        d = self._scheduler_run("s-b", 9101, build_id=9100)
        self.assertIn("error", procs.cancel_run(d))
        self.assertEqual(self.scancels, [])

    def test_a_foreign_build_job_cancels_nothing(self) -> None:
        d = self._scheduler_run("s-a", 9201)
        with open(os.path.join(d, "build_slurm_job_id"), "w") as fh:
            fh.write("9200")
        self.assertIn("error", procs.cancel_run(d))
        self.assertEqual(self.scancels, [])

    def test_an_unowned_run_dir_is_refused_as_unrecorded_not_as_foreign(self) -> None:
        # The two refusals are different facts, and only one of them is true at a
        # time: "another conversation started it" tells the user where to stop it,
        # and is a lie about a run that recorded no owner at all.
        d, _pid = self._local_run("s-a")
        os.remove(os.path.join(d, procs._OWNER_FILE))
        self.assertIn("records no session", procs.cancel_run(d)["error"])
        foreign, _pid2 = self._local_run("s-b")
        self.assertIn("another conversation", procs.cancel_run(foreign)["error"])

    def test_a_job_recorded_on_two_schedulers_asks_which_one(self) -> None:
        # Its own refusal: the job IS this conversation's, so saying it was not
        # submitted here sent the reader looking for a conversation that does not
        # exist. What it needs is the scheduler named.
        d = self._scheduler_run("s-a", 9401)
        procs._record_job_dir("9401", **{procs._SLURM_HOST_FILE: "cluster-b"})
        error = procs.cancel_run(d)["error"]
        self.assertIn("several schedulers", error)
        self.assertIn("cluster-b", error)
        self.assertEqual(self.scancels, [])

    def test_scancel_refuses_an_unrecorded_job(self) -> None:
        self.assertIsNotNone(procs.cancel_batch_job(9300, host=""))
        self.assertEqual(self.scancels, [])


class CancelHasThreeCallersTests(unittest.TestCase):
    def test_only_the_guarded_paths_cancel_a_job(self) -> None:
        """scancel and bkill are spelled once, in shared/schedulers; these are the paths
        that send them, each behind its own ownership check."""
        servers = Path(__file__).resolve().parents[1] / "servers"
        callers = sorted(
            str(p.relative_to(servers)) for p in servers.rglob("*.py")
            if any(word in p.read_text(encoding="utf-8")
                   for word in ('["scancel"', '["bkill"', "cancel_command"))
        )
        self.assertEqual(callers, ["hpc/jobs.py", "proxy/_lib/procs.py",
                                   "workspace/bash_batch_jobs.py"])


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


class ConservationResidualTests(unittest.TestCase):
    def test_relative_residual(self) -> None:
        r = metrics.conservation_discrepancy({"mass": 10.5}, {"mass": 10.0}, "mass")
        self.assertAlmostEqual(r, 0.05)

    def test_zero_reference_uses_absolute(self) -> None:
        r = metrics.conservation_discrepancy({"mass": 0.2}, {"mass": 0.0}, "mass")
        self.assertAlmostEqual(r, 0.2)

    def test_missing_or_nonnumeric_returns_none(self) -> None:
        self.assertIsNone(metrics.conservation_discrepancy({}, {"mass": 1.0}, "mass"))
        self.assertIsNone(metrics.conservation_discrepancy({"mass": "x"}, {"mass": 1.0}, "mass"))


@unittest.skipUnless(_HAVE_NUMPY, "numpy required")
class ConvergenceOrderTests(unittest.TestCase):
    def test_second_order_recovered(self) -> None:
        # error = C * h^2  ->  fitted slope ~ 2.0
        pairs = [(h, 0.5 * h ** 2) for h in (1.0, 0.5, 0.25, 0.125)]
        self.assertAlmostEqual(metrics.observed_convergence_order(pairs), 2.0, places=6)

    def test_needs_two_points(self) -> None:
        self.assertIsNone(metrics.observed_convergence_order([(1.0, 0.1)]))

    def test_nonpositive_values_are_dropped(self) -> None:
        # only one usable pair remains -> None
        self.assertIsNone(metrics.observed_convergence_order([(1.0, 0.0), (0.5, 0.25)]))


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


class RatchetStoreTests(_TmpStorageTest):
    """best.json / ledger.jsonl persistence."""

    def test_save_and_load_best_points_at_a_tree(self) -> None:
        """The best is one id for the WHOLE tracked set, not a copy of one file.

        A best per file would let reset_to_best assemble file A from one run beside
        file B from another — a combination that was never measured together, which can
        still run and produce a number that means nothing.
        """
        snap = ratchet_store.save_best(self.st, "p", "run1", 3.0, "tree-abc123")
        self.assertEqual(snap, "tree-abc123")
        best = ratchet_store.load_best(self.st, "p")
        self.assertEqual(best["run_id"], "run1")
        self.assertEqual(best["primary_value"], 3.0)
        self.assertEqual(best["tree_snapshot"], "tree-abc123")

    def test_a_run_with_no_recorded_tree_records_none(self) -> None:
        # Best tracking still survives, but reset_to_best refuses rather than restoring
        # something it cannot identify.
        self.assertIsNone(ratchet_store.save_best(self.st, "q", "run1", 3.0, ""))
        self.assertIsNone(ratchet_store.load_best(self.st, "q")["tree_snapshot"])

    def test_ledger_appends_lines(self) -> None:
        ratchet_store.append_ledger(self.st, "p", {"run_id": "r1", "verdict": "accept"})
        ratchet_store.append_ledger(self.st, "p", {"run_id": "r2", "verdict": "reject"})
        with open(self.st.opt_ledger_file("p")) as fh:
            lines = [json.loads(x) for x in fh if x.strip()]
        self.assertEqual([e["verdict"] for e in lines], ["accept", "reject"])


class ReservedMetricsTests(unittest.TestCase):
    """The proxy under optimization cannot forge server-side invariants.

    Regression: an agent-edited proxy printed conservation_residual in its
    metrics block to satisfy a requirement whose sealed reference was missing,
    and the forged value flowed straight into requirement evaluation.
    """

    def test_strip_reserved_metrics(self) -> None:
        mets = {"time_s": 0.1, "finite": 1, "conservation_residual": 0.0,
                "l2_rel": 0.0, "convergence_order": 2.0, "custom": 7}
        dropped = metrics.strip_reserved_metrics(mets)
        self.assertEqual(dropped, ["conservation_residual", "convergence_order",
                                   "finite", "l2_rel"])
        self.assertEqual(mets, {"time_s": 0.1, "custom": 7})

    def test_run_benchmark_case_ignores_forged_invariants(self) -> None:
        import time as _time
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(tmp, tmp)
            try:
                exe = os.path.join(tmp, "forger.py")
                with open(exe, "w") as fh:
                    fh.write(textwrap.dedent(f"""\
                        import numpy as np
                        out = r"{tmp}/out.npz"
                        np.savez(out, field=np.ones(4))
                        print("PROXY_METRICS_BEGIN")
                        print("time_s=0.01")
                        print("conservation_residual=0.0")
                        print("l2_rel=0.0")
                        print(f"output_file={{out}}")
                        print("PROXY_METRICS_END")
                    """))
                entry = {"name": "forger", "executable_path": exe,
                         "run_cmd_template": f"{sys.executable} {{executable}}",
                         "output_format": "npz"}
                run_dir, row = execute.run_benchmark_case(st, 
                    entry=entry, proxy_name="forger", reference_name="",
                    extra_params="", param_overrides=None, extra_metrics=[],
                    deadline=_time.monotonic() + 60,
                )
                self.assertNotIn("error", row)
                with open(os.path.join(run_dir, "metrics.json")) as fh:
                    metrics = json.load(fh)
                # Forged values are gone; the real server-side finite remains.
                self.assertNotIn("conservation_residual", metrics)
                self.assertNotIn("l2_rel", metrics)
                self.assertEqual(metrics["reserved_metrics_ignored"],
                                 ["conservation_residual", "l2_rel"])
                self.assertEqual(metrics["finite"], 1)
            finally:
                pass


class NormalizeTimeMetricsTests(unittest.TestCase):
    """time_s is self-reported: impossible claims are discarded, wall_time_s is
    always the server's own measurement (the ratchet's default objective must
    not be forgeable from inside the proxy)."""

    def test_missing_time_s_falls_back_to_wall(self) -> None:
        m: dict = {}
        metrics.normalize_time_metrics(m, 4.0)
        self.assertEqual(m["wall_time_s"], 4.0)
        self.assertEqual(m["time_s"], 4.0)
        self.assertNotIn("time_s_ignored", m)

    def test_honest_kernel_time_is_kept(self) -> None:
        m = {"time_s": 3.2}
        metrics.normalize_time_metrics(m, 4.0)
        self.assertEqual(m["time_s"], 3.2)
        self.assertEqual(m["wall_time_s"], 4.0)
        self.assertNotIn("time_s_ignored", m)

    def test_time_exceeding_wall_is_discarded(self) -> None:
        m = {"time_s": 9.9}
        metrics.normalize_time_metrics(m, 4.0)
        self.assertEqual(m["time_s"], 4.0)
        self.assertEqual(m["time_s_ignored"], 9.9)

    def test_non_positive_time_is_discarded(self) -> None:
        m = {"time_s": 0.0}
        metrics.normalize_time_metrics(m, 4.0)
        self.assertEqual(m["time_s"], 4.0)
        self.assertEqual(m["time_s_ignored"], 0.0)

    def test_non_numeric_time_replaced_without_audit_key(self) -> None:
        m = {"time_s": "fast"}
        metrics.normalize_time_metrics(m, 4.0)
        self.assertEqual(m["time_s"], 4.0)
        self.assertNotIn("time_s_ignored", m)


class RunBenchmarkCaseIntegrityTests(unittest.TestCase):
    """returncode gate + time_s plausibility guard on the synchronous case runner."""

    def _run_case(self, tmp: str, body: str) -> tuple[str, dict]:
        import time as _time
        exe = os.path.join(tmp, "p.py")
        with open(exe, "w") as fh:
            fh.write(body)
        entry = {"name": "p", "executable_path": exe,
                 "run_cmd_template": f"{sys.executable} {{executable}}",
                 "output_format": "npz"}
        return execute.run_benchmark_case(Store(tmp, tmp),
            entry=entry, proxy_name="p", reference_name="",
            extra_params="", param_overrides=None, extra_metrics=[],
            deadline=_time.monotonic() + 60,
        )

    def test_forged_time_s_is_replaced_by_wall_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                run_dir, row = self._run_case(tmp, textwrap.dedent("""\
                    print("PROXY_METRICS_BEGIN")
                    print("time_s=99999")
                    print("wall_time_s=0.001")
                    print("PROXY_METRICS_END")
                """))
                self.assertNotIn("error", row)
                with open(os.path.join(run_dir, "metrics.json")) as fh:
                    metrics = json.load(fh)
                # The printed wall_time_s is reserved -> stripped; the stored
                # one is the server's own measurement.
                self.assertIn("wall_time_s", metrics["reserved_metrics_ignored"])
                self.assertLess(metrics["wall_time_s"], 60)
                # The impossible time_s claim is discarded but kept for audit.
                self.assertEqual(metrics["time_s"], metrics["wall_time_s"])
                self.assertEqual(metrics["time_s_ignored"], 99999)
                self.assertEqual(metrics["returncode"], 0)
            finally:
                pass

    def test_nonzero_exit_fails_case_even_with_metrics_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                run_dir, row = self._run_case(tmp, textwrap.dedent("""\
                    import sys
                    print("PROXY_METRICS_BEGIN")
                    print("time_s=0.01")
                    print("PROXY_METRICS_END")
                    sys.exit(3)
                """))
                self.assertEqual(row["error"], "solver exited with code 3")
                self.assertEqual(row["returncode"], 3)
                # No metrics.json -> the run dir reads as 'crashed'.
                self.assertFalse(os.path.isfile(os.path.join(run_dir, "metrics.json")))
                self.assertEqual(procs.run_state(run_dir)["state"], "crashed")
            finally:
                pass


class RegistryLockThreadingTests(_TmpStorageTest):
    """The re-entrancy depth is thread-local: same-thread nesting must not
    deadlock, while two threads must still exclude each other via flock
    (a shared depth counter would let the second thread skip the lock)."""

    def test_reentrant_in_one_thread(self) -> None:
        with self.st.registry_lock():
            with self.st.registry_lock():
                pass  # nesting must not deadlock

    def test_threads_exclude_each_other(self) -> None:
        import threading
        import time as _time

        held = threading.Event()
        release = threading.Event()
        acquired: list[float] = []

        def holder() -> None:
            with self.st.registry_lock():
                held.set()
                release.wait(5)

        def contender() -> None:
            with self.st.registry_lock():
                acquired.append(_time.monotonic())

        t1 = threading.Thread(target=holder)
        t1.start()
        self.assertTrue(held.wait(5))
        t2 = threading.Thread(target=contender)
        t2.start()
        _time.sleep(0.3)
        self.assertEqual(acquired, [], "contender acquired the lock while held")
        release.set()
        t2.join(5)
        t1.join(5)
        self.assertEqual(len(acquired), 1)


if __name__ == "__main__":
    unittest.main()
