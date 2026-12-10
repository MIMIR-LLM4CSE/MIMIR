"""A timing gain is judged on its draws, under a clock that held still.

The rank test, a run's draws across its cases, and the runs not judged: a baseline too
noisy to be a reference, a clock set otherwise than for the baseline, a clock that moved
under draws that disagree.
"""
from __future__ import annotations

import json
import os
import statistics
import unittest

from mimir.shared.bench import ratchet
from mimir.tests.test_proxy_opt_loop import _RatchetFixture
from mimir.servers.proxy._lib import ratchet_store

_MACHINE = {"host": "h", "machine_signature": "sig", "power": {"governors": ["performance"]}}


class RankTestTests(unittest.TestCase):
    def test_draws_apart_rank_apart_and_mixed_draws_do_not(self) -> None:
        self.assertAlmostEqual(ratchet.rank_test([1.0, 1.1, 1.05], [2.0, 2.1, 2.05]), 0.05)
        self.assertGreater(ratchet.rank_test([1.0, 2.0, 3.0], [1.5, 2.5, 3.5]), 0.05)
        self.assertIsNone(ratchet.rank_test([1.0, 2.0], [3.0, 4.0]))
        # Larger samples go through the normal approximation and stay sound.
        self.assertLess(ratchet.rank_test([1.0] * 30, [2.0] * 30), 1e-6)
        # For a throughput, larger is better.
        self.assertAlmostEqual(ratchet.better_by_rank([5.0, 5.1, 5.2], [3.0, 3.1, 3.2], "max"), 0.05)

    def test_a_run_s_draws_follow_how_its_value_is_made(self) -> None:
        run = {"results": [
            {"case_id": "a", "passed": True, "metrics": {"time_s": 2.0, "primary_replicates": [1.0, 2.0, 3.0]}},
            {"case_id": "b", "passed": True, "metrics": {"time_s": 1.0, "primary_replicates": [1.0, 1.0, 1.0]}},
        ]}
        self.assertEqual(ratchet.run_series(run, "total_time_s"), [2.0, 3.0, 4.0])
        self.assertEqual(ratchet.run_series(run, "best_time_s"), [1.0, 1.0, 1.0])
        self.assertEqual(ratchet.run_series(run, "time_s"), [1.0, 1.5, 2.0])


class DrawsSettleTests(_RatchetFixture):
    def setUp(self) -> None:
        super().setUp()
        self._init(max_stall=9)

    def _run(self, run_id: str, draws: list[float], machine: dict | None = None,
             drift: float | None = None) -> dict:
        self._write_source(run_id)
        spread = (max(draws) - min(draws)) / statistics.median(draws)
        extra = {"primary_replicates": draws, "primary_spread": spread,
                 **({"freq_drift": drift} if drift is not None else {})}
        run_dir = self._complete_run(run_id, all_passed=True, time_s=statistics.median(draws),
                                     extra=extra)
        with open(os.path.join(run_dir, "machine.json"), "w") as fh:
            json.dump(machine or _MACHINE, fh)
        return self._results()

    def test_a_gain_is_kept_only_when_its_draws_rank_apart(self) -> None:
        self.assertEqual(self._run("r0", [10.0, 10.2, 10.1])["verdict"], "accept")
        self.assertEqual(ratchet_store.load_best(self.st, "tiny")["replicates"], [10.0, 10.2, 10.1])
        # The median clears the margin, but one draw sits among the best's.
        mixed = self._run("r1", [9.0, 10.15, 9.2])
        self.assertEqual(mixed["verdict"], "reject")
        self.assertIn("did not rank apart", mixed["recommendation"])
        self.assertIn("repeat=9", mixed["recommendation"])
        clear = self._run("r2", [9.0, 9.1, 9.05])
        self.assertEqual((clear["verdict"], clear["p_value"]), ("accept", 0.05))
        self.assertEqual(ratchet_store.load_best(self.st, "tiny")["run_id"], "r2")

    def test_a_noisy_baseline_is_no_reference(self) -> None:
        noisy = self._run("r0", [10.0, 22.0, 15.0])
        self.assertEqual(noisy["verdict"], "noisy")
        self.assertEqual(self.st.load_opt_config("tiny").get("baseline_run_id", ""), "")
        self.assertIsNone(ratchet_store.load_best(self.st, "tiny"))
        self.assertIn("Quiet the machine", noisy["recommendation"])

    def test_a_run_under_other_clock_settings_is_not_judged_and_a_moving_clock_is_said(self) -> None:
        self._run("r0", [10.0, 10.2, 10.1])
        other = dict(_MACHINE, power={"governors": ["powersave"]})
        moved = self._run("r1", [8.0, 8.1, 8.05], machine=other)
        self.assertEqual((moved["verdict"], moved["unjudged"]), ("incomparable", "clock settings"))
        # A clock that moved under draws that disagree is said, and the draws still judge.
        drifted = self._run("r2", [8.0, 8.4, 8.2], drift=0.2)
        self.assertEqual(drifted["verdict"], "accept")
        self.assertIn("the clock moved by 20%", drifted["clock_warning"])
        # Under draws that agree it did no harm, and nothing is said.
        steady = self._run("r3", [7.0, 7.01, 7.02], drift=0.5)
        self.assertNotIn("clock_warning", steady)


class MeasureQueueTests(unittest.TestCase):
    """One timed measure at a time on a machine; a session may opt out."""

    def setUp(self) -> None:
        import tempfile
        from unittest import mock
        patcher = mock.patch.dict(os.environ, {"MIMIR_MEASURE_LOCK_DIR": tempfile.mkdtemp()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_second_measure_waits_for_the_first_and_says_who_holds_it(self) -> None:
        import threading
        import time
        from mimir.servers.proxy._lib import measure_queue
        released = threading.Event()
        seen: list = []
        record: dict = {}

        def second() -> None:
            with measure_queue.measuring("/runs/r2", "queue", on_wait=seen.append) as r:
                record.update(r)

        with measure_queue.measuring("/runs/r1", "queue"):
            waiter = threading.Thread(target=second)
            waiter.start()
            time.sleep(0.8)
            self.assertTrue(waiter.is_alive(), "it did not wait")
            released.set()
        waiter.join(5)
        self.assertEqual(seen[0]["run_dir"], "/runs/r1")
        self.assertGreater(record["waited_s"], 0.0)
        self.assertIsNone(measure_queue.holder())

    def test_a_concurrent_session_times_without_waiting(self) -> None:
        from mimir.servers.proxy._lib import measure_queue
        with measure_queue.measuring("/runs/r1", "queue"):
            with measure_queue.measuring("/runs/r2", "concurrent") as r:
                self.assertEqual(r, {"mode": "concurrent", "waited_s": 0.0})


class SessionSettingsTests(_RatchetFixture):
    def test_configure_sets_the_draws_the_margin_and_the_queue(self) -> None:
        from mimir.tests.support.proxy import _eval
        self._init()
        said = _eval(op="configure", confirm=True, repeat=9, min_improvement=0.05,
                     measure="concurrent")
        self.assertEqual(said.get("status"), "ok", said)
        cfg = self.st.load_opt_config("tiny")
        self.assertEqual((cfg["repeat"], cfg["min_improvement"], cfg["measure"]),
                         (9, 0.05, "concurrent"))
        self.assertEqual(_eval(op="configure", confirm=True, measure="sometimes")["status"], "error")

    def test_a_run_on_a_login_node_is_refused_unless_asked(self) -> None:
        from unittest import mock
        from mimir.servers.proxy._ops import eval_runs
        self._init()
        with mock.patch.object(eval_runs, "execution_context", return_value={"context": "login"}):
            refused = eval_runs.run(self.st, "tiny")
        self.assertEqual(refused["status"], "error")
        self.assertIn("proxy_cluster(op='eval'", refused["hint"])


class BuildWarningTests(unittest.TestCase):
    def test_a_build_dwarfing_the_measure_is_said(self) -> None:
        from mimir.servers.proxy._ops._eval_ratchet import _build_warning
        run = {"build_s": 300.0, "results": [{"metrics": {"wall_time_s": 20.0}}]}
        self.assertIn("ccache", _build_warning(run))
        self.assertIsNone(_build_warning({**run, "build_s": 60.0}))
        self.assertIsNone(_build_warning({**run, "results": [{"metrics": {"wall_time_s": 200.0}}]}))


class PeaksTests(unittest.TestCase):
    """What the machine can do, registered or else measured once per machine."""

    def test_registered_peaks_first_and_those_missing_measured_once(self) -> None:
        import tempfile
        from unittest import mock
        from mimir.servers.proxy._lib.profiling import peaks
        calls = []

        def fake_measure():
            calls.append(1)
            return {"peak_gflops_per_s": 100.0, "compute_basis": "DGEMM",
                    "peak_bandwidth_gbytes_per_s": 20.0, "bandwidth_basis": "STREAM triad"}

        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": tempfile.mkdtemp()}), \
             mock.patch.object(peaks, "measure", fake_measure):
            self.assertEqual(peaks.ceiling({"peak_gflops_per_s": 50, "peak_bandwidth_gbytes_per_s": 5}, "s"),
                             (50.0, 5.0, "registered peaks"))
            self.assertEqual(calls, [])
            gf, bw, basis = peaks.ceiling({"peak_gflops_per_s": 50}, "s")
            self.assertEqual((gf, bw), (50.0, 20.0))
            self.assertIn("bandwidth measured: STREAM triad", basis)
            peaks.ceiling({}, "s")
            self.assertEqual(calls, [1])


class ScalingTests(unittest.TestCase):
    def test_amdahl_s_fraction_is_fitted_to_the_speedups(self) -> None:
        from mimir.servers.proxy._lib.profiling import scaling
        s = 0.2
        points = [(p, 1 / (s + (1 - s) / p)) for p in (2, 4, 8)]
        self.assertAlmostEqual(scaling.amdahl_fraction(points), 0.2, places=6)
        self.assertEqual(scaling.counts(6), [1, 2, 4, 6])
        self.assertIsNone(scaling.amdahl_fraction([(2, 1.5)]))

    def test_a_real_command_is_timed_at_each_count(self) -> None:
        import sys
        import tempfile
        from unittest import mock
        from mimir.servers.proxy._lib.profiling import scaling
        from mimir.servers.proxy._lib.profiling.target import Target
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


class EfficiencyTests(_RatchetFixture):
    def test_what_a_session_cost_and_bought(self) -> None:
        from mimir.servers.proxy import server_proxy
        from mimir.shared.atomic import write_json
        self._init()
        stamps = [("r0", "2026-01-01T10:00:00+00:00", "2026-01-01T10:10:00+00:00", 10.0),
                  ("r1", "2026-01-01T10:15:00+00:00", "2026-01-01T10:25:00+00:00", 8.0),
                  # A night between two runs is set apart.
                  ("r2", "2026-01-02T09:00:00+00:00", "2026-01-02T09:10:00+00:00", 9.0)]
        for run_id, start, end, t in stamps:
            self._write_source(run_id)
            run_dir = self._complete_run(run_id, all_passed=True, time_s=t)
            metrics = json.load(open(os.path.join(run_dir, "metrics.json")))
            metrics.update(completed_at=end, build_s=300.0)
            write_json(os.path.join(run_dir, "metrics.json"), metrics)
            write_json(os.path.join(run_dir, "config.json"), {"started_at": start, "repeat": 1})
            self._results()
        said = server_proxy.proxy_eval_status(proxy_name="tiny", op="efficiency")
        self.assertEqual(said["runs"], 3)
        self.assertEqual(said["verdicts"], {"accept": 2, "reject": 1})
        self.assertGreater(said["time_s"]["idle_set_apart"], 20 * 3600)
        self.assertEqual(said["time_s"]["worked"], 35 * 60)
        self.assertAlmostEqual(said["gain"]["relative"], 0.2)
        self.assertAlmostEqual(said["gain"]["per_hour"], 0.2 / (35 / 60), places=3)
        self.assertIn("Building took", said["note"])



class RunsListTests(_RatchetFixture):
    def test_the_newest_runs_and_the_best_whatever_its_age(self) -> None:
        from mimir.servers.proxy import server_proxy
        from mimir.servers.proxy._ops import eval_observe
        self._init(max_stall=99)
        for i, t in enumerate([5.0] + [9.0] * 24):
            self._write_source(f"v{i}")
            self._complete_run(f"2024010{1 + i // 10}T00{i % 10:02d}00Z", all_passed=True, time_s=t)
            self._results()
        said = server_proxy.proxy_eval_status(proxy_name="tiny", op="runs")
        listed = [r["run_id"] for r in said["runs"]]
        self.assertEqual(said["count"], 25)
        self.assertEqual(len(listed), eval_observe.RUNS_SHOWN + 1)
        self.assertEqual(said["best_run_id"], "20240101T000000Z")
        self.assertIn("20240101T000000Z", listed)
        self.assertEqual(said["omitted"], 25 - eval_observe.RUNS_SHOWN - 1)


class ResourceTemplateTests(_RatchetFixture):
    """A session and a run can be attached with @, through the proxy's resource templates."""

    def test_a_mention_of_a_run_reads_it_from_the_server_that_declares_runs(self) -> None:
        import asyncio
        import types
        from mimir.client.context.resource_context import augment_query_with_resources
        from mimir.servers.proxy._ops import eval_observe
        self._init()
        self._write_source("a")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=4.0)
        self._results()
        read: list[str] = []

        async def read_resource(uri: str) -> str:
            read.append(uri)
            proxy, run_id = uri[len("run://"):].split("/")
            return json.dumps(eval_observe.run_summary(self.st, proxy, run_id))

        agent = types.SimpleNamespace(
            resources={"run://{proxy}/{run_id}": {"name": "optimisation run",
                                                  "session": "proxy", "template": True}},
            read_resource=read_resource)
        text, labels = asyncio.run(augment_query_with_resources(
            agent, "why is @run:tiny/20240101T000000Z slow?"))
        self.assertEqual(labels, ["run://tiny/20240101T000000Z"])
        self.assertIn('"verdict": "accept"', text)
        self.assertTrue(text.endswith("why is slow?"))
        self.assertEqual(eval_observe.session_summary(self.st, "tiny")["best"]["run_id"], "20240101T000000Z")

    def test_a_server_s_templates_are_registered_beside_its_resources(self) -> None:
        import asyncio
        import types
        from mimir.client.integration import server_manager

        class Session:
            async def list_resources(self):
                return types.SimpleNamespace(resources=[])

            async def list_resource_templates(self):
                return types.SimpleNamespace(resourceTemplates=[types.SimpleNamespace(
                    uriTemplate="run://{proxy}/{run_id}", name="optimisation run",
                    description="", mimeType=None)])

        agent = types.SimpleNamespace(resources={})
        n = asyncio.run(server_manager.register_resources(agent=agent, name="proxy", session=Session()))
        self.assertEqual(n, 1)
        self.assertTrue(agent.resources["run://{proxy}/{run_id}"]["template"])


class ForkTests(_RatchetFixture):
    """An axis worked in a copy: the parent's session set up again there."""

    def test_a_copy_gets_the_parent_s_session_on_its_own_files(self) -> None:
        import shutil
        import tempfile
        from mimir.servers.proxy import server_proxy
        self._init()
        copy = tempfile.mkdtemp()
        for name in ("harness.py", "optimized.py"):
            shutil.copy(os.path.join(self.root, name), os.path.join(copy, name))
        os.environ["MCP_FILES_ROOT"] = copy
        said = server_proxy.proxy_manage(op="fork", name="tiny", axis="Loop tiling", confirm=True)
        self.assertEqual(said.get("status"), "ok", said)
        self.assertEqual(said["forked"], "tiny-loop-tiling")
        cfg = self.st.load_opt_config("tiny-loop-tiling")
        self.assertEqual(cfg["optimize_paths"], [os.path.join(copy, "optimized.py")])
        self.assertEqual(cfg["proxy_source_path"], os.path.join(copy, "harness.py"))
        self.assertEqual(cfg["fork"], {"parent": "tiny", "axis": "Loop tiling"})
        self.assertEqual(cfg["primary_metric"], self.st.load_opt_config("tiny")["primary_metric"])
        entry = self.st.load_registry()["tiny-loop-tiling"]
        self.assertEqual(entry["forked_from"], "tiny")
        self.assertNotIn(self.root + os.sep, json.dumps(entry))

    def test_the_parent_s_own_tree_is_no_copy(self) -> None:
        from mimir.servers.proxy import server_proxy
        self._init()
        said = server_proxy.proxy_manage(op="fork", name="tiny", axis="x", confirm=True)
        self.assertEqual(said["status"], "error")
        self.assertIn("not a copy", said["error"])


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
        from mimir.servers.proxy._lib import profiling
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


class CeilingTests(_RatchetFixture):
    """The most an edit can gain, read from the best run's profile before it is measured."""

    def test_a_file_reaches_every_stack_it_is_on(self) -> None:
        from mimir.servers.proxy._lib.profiling.cpu import attribute
        from mimir.servers.proxy._lib.profiling.frames import Frame
        found = attribute([([Frame("a.py", "main"), Frame("b.py", "f")], 3),
                           ([Frame("a.py", "main")], 1)], lambda w: w)
        self.assertEqual(found["files"], {"b.py": 0.75, "a.py": 0.25})
        self.assertEqual(found["reach"], {"a.py": 1.0, "b.py": 0.75})

    def test_the_ceiling_adds_what_the_profile_cannot_place_and_its_error(self) -> None:
        from mimir.shared.bench import ceiling
        prof = {"tool": "perf", "samples": 10000, "files": {"a.c": 0.9, "b.c": 0.05},
                "reach": {"a.c": 0.95, "b.c": 0.05}, "outside": {"libm": 0.05}}
        found = ceiling.estimate(prof, ["b.c"])
        self.assertEqual((found["share"], found["files"]), (0.1, {"b.c": 0.05}))
        self.assertGreater(found["ceiling"], 0.1)
        self.assertLess(found["ceiling"], 0.11)
        self.assertIn("unknown", ceiling.estimate({**prof, "samples": 20}, ["b.c"]))
        self.assertIn("unknown", ceiling.estimate({**prof, "gpu": {"kernels": {}}}, ["b.c"]))
        self.assertIn("unknown", ceiling.estimate({"files": {"a.c": 1.0}, "samples": 99}, ["a.c"]))
        # A build file, or a file the best run's tree did not hold, may change everything.
        self.assertEqual(ceiling.unplaced(["a.c", "CMakeLists.txt", "new.c"], ["a.c", "CMakeLists.txt"]),
                         ["CMakeLists.txt", "new.c"])

    def test_a_header_reaches_the_files_built_with_it(self) -> None:
        from mimir.shared.bench import ceiling
        root = os.path.realpath(self.root)
        rules = {"x.o": {f"{root}/x.c", f"{root}/inc/h.h"}, "y.o": {f"{root}/y.c"}}
        self.assertEqual(ceiling.compiled_with(["inc/h.h"], rules, root), {"x.c"})

    def _profiled_baseline(self, share: float) -> None:
        from mimir.servers.proxy._lib.profiling import profile_path
        self._init()
        self._baseline_run()
        path = profile_path(os.path.join(self.st.opt_session_runs_dir("tiny"), "20231231T235959Z"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump({"tool": "py-spy", "samples": 10000,
                       "files": {"optimized.py": share, "harness.py": 1 - share},
                       "reach": {"harness.py": 1.0, "optimized.py": share}, "outside": {}}, fh)

    def test_an_edit_that_cannot_gain_the_margin_is_refused_unless_said_otherwise(self) -> None:
        from mimir.servers.proxy import server_proxy
        from mimir.servers.proxy._ops import eval_runs
        self._profiled_baseline(0.005)
        self._write_source("v1")
        said = server_proxy.proxy_eval_status(proxy_name="tiny", op="ceiling")
        self.assertEqual(said.get("status"), "ok", said)
        self.assertLess(said["ceiling"], 0.02)
        self.assertEqual(said["changed"], ["optimized.py"])
        _cfg, refused, _dir = eval_runs.prepare_run(self.st, "tiny")
        self.assertIn("gain less than the 2.0%", refused["error"])
        self.assertIn("beyond_ceiling", refused["hint"])
        _cfg, refused, run_dir = eval_runs.prepare_run(self.st, "tiny", beyond_ceiling="a new solver")
        self.assertIsNone(refused)
        with open(os.path.join(run_dir, "config.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["beyond_ceiling"], "a new solver")
        self.assertLess(cfg["ceiling"], 0.02)

    def test_an_edit_where_the_time_is_runs_and_a_gain_past_the_ceiling_is_said(self) -> None:
        from mimir.servers.proxy._ops import eval_runs
        self._profiled_baseline(0.6)
        self._write_source("v1")
        _cfg, refused, run_dir = eval_runs.prepare_run(self.st, "tiny")
        self.assertIsNone(refused)
        with open(os.path.join(run_dir, "config.json")) as fh:
            cfg = json.load(fh)
        cfg["ceiling"] = 0.1  # as if the profile had seen less of the edit than it acted on
        with open(os.path.join(run_dir, "config.json"), "w") as fh:
            json.dump(cfg, fh)
        self._complete_run(os.path.basename(run_dir), all_passed=True, time_s=4.5)
        settled = self._results()
        self.assertEqual(settled["verdict"], "accept")
        self.assertIn("past the 10.0%", settled.get("ceiling_note", ""))
        row = ratchet_store.read_ledger(self.st, "tiny")[-1]
        self.assertEqual(row["ceiling"], 0.1)
