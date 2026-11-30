"""The proxy ratchet (accept, reject, stall, converge) over fabricated completed runs:
verdicts, best-so-far, ledger monotonicity, ``reset_to_best`` and ``apply_run``.
"""

from mimir.servers.proxy._lib import layout
import json
import os

from mimir.tests.support.proxy import (
    _TmpStorageTest,
    _call,
    _eval,
    eval_runs,
    pin_local_scheduler,
    procs,
    ratchet,
    server_proxy,
    store,
)
from mimir.shared.atomic import write_json  # noqa: E402
from mimir.shared.atomic import read_json



class _RatchetFixture(_TmpStorageTest):
    """A registered proxy, a suite and fabricated finished runs — no runner launched."""

    def _init(self, max_stall: int = 2) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        # The harness runs the code and prints metrics; the ratchet edits the code.
        # init refuses the two being the same file, so the fixture keeps them apart.
        self.source = os.path.join(self.root, "harness.py")
        with open(self.source, "w") as fh:
            fh.write("import optimized\n")
        self.optimized = os.path.join(self.root, "optimized.py")
        self._write_source("v0")
        res = _eval(
            op="init", proxy_name="tiny", benchmark_name="bench",
            requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0}],
            proxy_source_path=self.source, optimize_paths=[self.optimized],
            primary_metric="time_s", primary_goal="min", max_stall=max_stall,
            confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        self.assertIn("minimize time_s", res["objective"])

    def _baseline_run(self, feasible: bool = True) -> None:
        """Measure the untouched code, which the ratchet requires before accepting anything."""
        self._complete_run("20231231T235959Z", all_passed=feasible, time_s=9.0)
        self._results()

    def _write_source(self, tag: str) -> None:
        """Edit the tracked code, never the harness — the shape init now enforces."""
        with open(self.optimized, "w") as fh:
            fh.write(f"VERSION = '{tag}'\n")

    def _complete_run(self, run_id: str, all_passed: bool, time_s: float,
                      wall_time_s: float | None = None, extra: dict | None = None) -> str:
        """Fabricate a finished run dir and point the active symlink at it."""
        session_dir = layout.opt_session_runs_dir("tiny")
        run_dir = os.path.join(session_dir, run_id)
        os.makedirs(run_dir, exist_ok=True)
        case_metrics = {"time_s": time_s, **(extra or {})}
        if wall_time_s is not None:
            case_metrics["wall_time_s"] = wall_time_s
        with open(os.path.join(run_dir, "metrics.json"), "w") as fh:
            json.dump({
                "all_passed": all_passed,
                "best_time_s": time_s if all_passed else None,
                "results": [{"case_id": "a", "passed": all_passed, "metrics": case_metrics}],
            }, fh)
        # A summary line so the log-parsing path is exercised too.
        with open(procs.run_log_path(run_dir), "w") as fh:
            fh.write(f"[proxy_runner] summary cases_passed={1 if all_passed else 0} "
                     f"cases_total=1 all_passed={all_passed} best_case=a "
                     f"best_time_s={time_s}\n")
        self._record_launch_tree("tiny", run_dir)
        procs.update_opt_active_link("tiny", run_dir)
        return run_dir

    @staticmethod
    def _record_launch_tree(proxy_name: str, run_dir: str) -> None:
        """What a real run records in prepare_run: the tree as it stood at launch.

        Fabricated run dirs used to skip it, and the ratchet now refuses to accept a run
        with no recorded tree — rightly, since reset_to_best would have nothing to
        restore. Writing it here keeps the fixture faithful to the path runs take.
        """
        from mimir.servers.proxy._lib import tree_snapshot
        from mimir.servers.proxy._ops import eval_session as _es
        cfg = _es.load_opt_config(proxy_name) or {}
        paths = list(cfg.get("optimize_paths") or [])
        if not paths:
            return
        sid = tree_snapshot.snapshot(_es.opt_git_dir(), _es.workspace_root(),
                                     paths, f"launch: {os.path.basename(run_dir)}")
        write_json(os.path.join(run_dir, "tree_at_launch.json"), {
            "snapshot_id": sid,
            "paths":       paths,
            "is_baseline": bool(cfg.get("baseline_id")) and sid == cfg.get("baseline_id"),
        })

    def _results(self) -> dict:
        return server_proxy.proxy_eval_status(op="results")


class RatchetLoopTests(_RatchetFixture):
    def test_full_ratchet_lifecycle(self) -> None:
        self._init(max_stall=2)

        # Run A: first feasible run -> accepted, becomes best (source snapshot 'A').
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=5.0)
        res = self._results()
        self.assertEqual(res["verdict"], "accept")
        self.assertEqual(res["best"]["run_id"], "20240101T000000Z")
        self.assertEqual(res["best"]["primary_value"], 5.0)

        # Run B: regression (breaks the constraint) -> rejected, best unchanged,
        # next_step steers to reset_to_best.
        self._write_source("B-broken")
        self._complete_run("20240101T000100Z", all_passed=False, time_s=0.1)
        res = self._results()
        self.assertEqual(res["verdict"], "reject")
        self.assertIn("reset_to_best", res["next_step"])
        self.assertEqual(res["best"]["run_id"], "20240101T000000Z")

        # reset_to_best restores the best-so-far source (version 'A'), not canonical.
        rb = _eval(op="reset_to_best", confirm=True)
        self.assertEqual(rb.get("status"), "ok")
        with open(self.optimized) as fh:
            self.assertEqual(fh.read(), "VERSION = 'A'\n")

        # Run C: feasible improvement -> accepted, new best (3.0).
        self._write_source("C")
        self._complete_run("20240101T000200Z", all_passed=True, time_s=3.0)
        res = self._results()
        self.assertEqual(res["verdict"], "accept")
        self.assertEqual(res["best"]["primary_value"], 3.0)

        # Runs D, E: feasible but no improvement -> stall climbs. At max_stall=2 with no
        # bound known, the session stalls rather than converges: a review comes first.
        self._write_source("D")
        self._complete_run("20240101T000300Z", all_passed=True, time_s=3.0)
        res_d = self._results()
        self.assertEqual(res_d["verdict"], "reject")
        self.assertEqual(res_d["stall"], 1)

        self._write_source("E")
        self._complete_run("20240101T000400Z", all_passed=True, time_s=3.0)
        res_e = self._results()
        self.assertEqual((res_e["verdict"], res_e["stall"]), ("stalled", 0))
        self.assertIn("No bound is known", res_e["recommendation"])
        self.assertIn("bound_basis", res_e["recommendation"])

        # One more streak after the review: converged, and it says how far from a bound.
        for tag, run_id in (("F", "20240101T000500Z"), ("G", "20240101T000600Z")):
            self._write_source(tag)
            self._complete_run(run_id, all_passed=True, time_s=3.0)
            res_g = self._results()
        self.assertEqual(res_g["verdict"], "converged")
        self.assertIn("No bound is known", res_g["recommendation"])
        self.assertIn("reset_to_best", res_g["next_step"])

        # Ledger: best primary_value is monotone non-increasing (min goal).
        with open(store.opt_ledger_file("tiny")) as fh:
            entries = [json.loads(x) for x in fh if x.strip()]
        self.assertEqual(len(entries), 7)
        # best-so-far as recorded per entry never regresses
        seen_best = [e["best_run_id"] for e in entries]
        self.assertEqual(seen_best[0], "20240101T000000Z")   # A
        self.assertEqual(seen_best[-1], "20240101T000200Z")  # C stays best through the end

    def test_a_stall_near_the_bound_converges_and_far_from_it_stalls(self) -> None:
        """The stop rule ends the search only near what the hardware allows: a declared
        bound, else the roofline of the proxy's flops and bytes against its peaks."""
        cases = [
            ("declared, near", {"bound": 2.5, "bound_basis": "bytes / 2 TB/s"}, None, "converged", 1.2),
            ("declared, far", {"bound": 0.5, "bound_basis": "bytes / 2 TB/s"}, None, "stalled", 6.0),
            # 2e9 bytes over 1000 GB/s is 2 ms of floor, 1e9 flops over 1000 GFLOP/s 1 ms.
            ("roofline, far", None, (1e9, 2e9), "stalled", 1500.0),
        ]
        for label, bound, counts, verdict, ratio in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self._init(max_stall=1)
                if bound:
                    said = _eval(op="configure", spec=bound, confirm=True)
                    self.assertEqual(said.get("status"), "ok", said)
                if counts:
                    reg = store.load_registry()
                    reg["tiny"].update(peak_gflops_per_s=1000.0, peak_bandwidth_gbytes_per_s=1000.0)
                    store.save_registry(reg)
                extra = {"flops": counts[0], "bytes_moved": counts[1]} if counts else {}
                self._write_source("A")
                self._complete_run("20240101T000000Z", all_passed=True, time_s=3.0, extra=extra)
                self.assertEqual(self._results()["verdict"], "accept")
                self._write_source("B")
                self._complete_run("20240101T000100Z", all_passed=True, time_s=3.0, extra=extra)
                res = self._results()
                self.assertEqual((res["verdict"], res["bound_ratio"]), (verdict, ratio))

    def test_a_rejection_says_what_its_version_did(self) -> None:
        """A regression is profiled beside the best and sent to the instructions; a gain
        under the margin is kept on record and can be put back to combine with another."""
        self._init(max_stall=9)
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=10.0)
        self.assertEqual(self._results()["verdict"], "accept")
        best_dir = os.path.join(layout.opt_session_runs_dir("tiny"), "20240101T000000Z")
        from mimir.servers.proxy._lib import profiling
        os.makedirs(os.path.dirname(profiling.profile_path(best_dir)))
        write_json(profiling.profile_path(best_dir), {"tool": "perf", "files": {"optimized.py": 0.9}})

        self._write_source("slow")
        self._complete_run("20240101T000100Z", all_passed=True, time_s=13.7)
        res = self._results()
        self.assertEqual((res["verdict"], res["regressed"]), ("reject", 0.37))
        self.assertIn("level=['kernel', 'asm']", res["recommendation"])
        self.assertEqual(res["where_time_goes_best"]["files"], {"optimized.py": 0.9})

        # Two near misses from the same best, on different lines of the code.
        _eval(op="reset_to_best", confirm=True)
        with open(self.optimized, "w") as fh:
            fh.write("VERSION = 'A'\nX = 1\n")
        self._complete_run("20240101T000200Z", all_passed=True, time_s=9.8)
        res = self._results()
        self.assertEqual(res["near_miss"], -0.02)
        self.assertIn("apply_run", res["recommendation"])
        _eval(op="reset_to_best", confirm=True)
        with open(self.optimized, "w") as fh:
            fh.write("Y = 2\nVERSION = 'A'\n")
        self._complete_run("20240101T000300Z", all_passed=True, time_s=9.85)
        self._results()

        _eval(op="reset_to_best", confirm=True)
        for run_id in ("20240101T000200Z", "20240101T000300Z"):
            said = _eval(op="apply_run", run_id=run_id, confirm=True)
            self.assertEqual(said.get("status"), "ok", said)
        with open(self.optimized) as fh:
            self.assertEqual(fh.read(), "Y = 2\nVERSION = 'A'\nX = 1\n")
        # An edit that no longer fits writes nothing.
        refused = _eval(op="apply_run", run_id="20240101T000200Z", confirm=True)
        self.assertIn("does not apply", refused["error"])
        with open(self.optimized) as fh:
            self.assertEqual(fh.read(), "Y = 2\nVERSION = 'A'\nX = 1\n")

    def test_a_run_s_patch_and_an_accepted_run_applied_again(self) -> None:
        from mimir.servers.proxy import server_proxy
        self._init(max_stall=5)
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=10.0)
        self._results()
        with open(self.optimized, "w") as fh:
            fh.write("VERSION = 'B'\nFAST = True\n")
        self._complete_run("20240101T000100Z", all_passed=True, time_s=8.0)
        self.assertEqual(self._results()["verdict"], "accept")
        # What it changed, against the best it was measured on.
        patch = server_proxy.proxy_eval_status(op="patch", run_a="20240101T000100Z")
        self.assertEqual(patch["against"], "20240101T000000Z")
        self.assertIn("+FAST = True", patch["patch"])
        same = server_proxy.proxy_eval_status(op="patch", run_a="20240101T000100Z",
                                               run_b="20240101T000100Z")
        self.assertIn("No change", same["note"])
        # An accepted run's edit is its own change, not nothing: back on the tree it was
        # measured against, applying it gives its code again.
        self._write_source("A")
        said = _eval(op="apply_run", run_id="20240101T000100Z", confirm=True)
        self.assertEqual(said.get("status"), "ok", said)
        with open(self.optimized) as fh:
            self.assertIn("FAST = True", fh.read())

    def test_results_are_idempotent_across_polls(self) -> None:
        """Polling results() repeatedly must not move best/stall twice."""
        self._init(max_stall=5)
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=5.0)
        first = self._results()
        second = self._results()
        self.assertEqual(first["verdict"], second["verdict"])
        self.assertEqual(first["stall"], second["stall"])
        # Exactly one ledger entry despite two polls.
        with open(store.opt_ledger_file("tiny")) as fh:
            self.assertEqual(sum(1 for x in fh if x.strip()), 1)

    def test_reset_to_best_errors_without_a_best(self) -> None:
        self._init()
        res = _eval(op="reset_to_best", confirm=True)
        self.assertEqual(res.get("status"), "error")
        self.assertIn("No best-so-far", res["error"])

    def test_infeasible_without_incumbent_keeps_editing(self) -> None:
        self._init()
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=False, time_s=0.1)
        res = self._results()
        self.assertIsNone(res["verdict"])
        self.assertIn("edit", res["next_step"])

    def test_timing_warning_when_wall_time_regresses(self) -> None:
        """time_s is self-reported: an accepted 'improvement' whose server-
        measured wall time regressed vs the incumbent must be flagged."""
        self._init(max_stall=5)
        self._write_source("A")
        self._complete_run("20240101T000000Z", all_passed=True, time_s=5.0,
                           wall_time_s=5.0)
        res = self._results()
        self.assertEqual(res["verdict"], "accept")
        self.assertNotIn("timing_warning", res)
        self.assertEqual(ratchet.load_best("tiny")["wall_value"], 5.0)

        # Self-reported time_s "improves" while the measured wall time blows
        # up: still accepted (the objective is time_s) but flagged for audit.
        self._write_source("B")
        self._complete_run("20240101T000100Z", all_passed=True, time_s=3.0,
                           wall_time_s=9.0)
        res = self._results()
        self.assertEqual(res["verdict"], "accept")
        self.assertIn("wall time", res["timing_warning"])
        self.assertIn("WARNING", res["recommendation"])
        self.assertEqual(res["wall_value"], 9.0)
        # The audit values persist in the ledger and the best pointer.
        self.assertEqual(ratchet.load_best("tiny")["wall_value"], 9.0)
        with open(store.opt_ledger_file("tiny")) as fh:
            entries = [json.loads(x) for x in fh if x.strip()]
        self.assertIn("timing_warning", entries[-1])
        self.assertEqual(entries[-1]["wall_value"], 9.0)


class RunnerConvergenceRequirementTests(_TmpStorageTest):
    """``convergence_order`` is run-level: requiring it does not fail every case."""

    def _write_sweep_proxy(self) -> str:
        """A proxy whose error scales as h^2 across the {n} sweep."""
        path = os.path.join(self.root, "sweep.py")
        with open(path, "w") as fh:
            fh.write(
                "import sys\n"
                "import numpy as np\n"
                "out, n = sys.argv[1], int(sys.argv[2])\n"
                "if not out.endswith('.npz'):\n"
                "    out += '.npz'\n"
                "np.savez(out, field=np.ones(4))\n"
                "print('PROXY_METRICS_BEGIN')\n"
                "print('time_s=0.01')\n"
                "print(f'h={1.0 / n}')\n"
                "print(f'err={(1.0 / n) ** 2}')\n"
                "print(f'output_file={out}')\n"
                "print('PROXY_METRICS_END')\n"
            )
        return path

    def test_convergence_requirement_evaluated_at_run_level_only(self) -> None:
        import sys
        from unittest import mock

        exe = self._write_sweep_proxy()
        res = server_proxy.proxy_manage(
            op="register", name="conv", executable_path=exe,
            run_cmd_template=f"{sys.executable} {{executable}} {{output_file}} {{n}}",
            output_format="npz", confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        res = _call(
            server_proxy.proxy_exec,
            op="benchmark_create", proxy_name="conv", benchmark_name="convb",
            param_sweeps=[{"n": 10}, {"n": 20}, {"n": 40}],
            reference_params={"n": 40}, confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        # The ratchet needs code to edit that is not the harness itself.
        tracked = os.path.join(self.root, "tracked.py")
        with open(tracked, "w") as fh:
            fh.write("TUNABLE = 1\n")
        res = _eval(
            op="init", proxy_name="conv", benchmark_name="convb",
            proxy_source_path=exe, optimize_paths=[tracked], primary_metric="time_s",
            convergence={"h_param": "h", "error_metric": "err"},
            requirements=[
                {"metric": "convergence_order", "operator": "gte", "threshold": 1.7},
                {"metric": "time_s", "operator": "lt", "threshold": 100.0},
            ],
            confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")

        cfg, err_response, run_dir, _notice = eval_runs.prepare_run("conv")
        self.assertIsNone(err_response)

        from mimir.servers.proxy import _proxy_runner
        with mock.patch.object(sys, "argv", ["_proxy_runner", "--run-dir", run_dir]):
            _proxy_runner.main()

        with open(os.path.join(run_dir, "metrics.json")) as fh:
            metrics = json.load(fh)
        self.assertEqual(metrics["cases_passed"], 3)
        self.assertTrue(metrics["all_passed"])
        self.assertAlmostEqual(metrics["convergence_order"], 2.0, delta=0.05)


class RunnerSettlesRatchetTests(_TmpStorageTest):
    """The runner settles the ledger and best at completion, whether or not the agent calls
    ``results()``.
    """

    def _setup_session(self) -> str:
        import sys
        exe = os.path.join(self.root, "fast.py")
        with open(exe, "w") as fh:
            fh.write(
                "import sys\n"
                "import numpy as np\n"
                "out = sys.argv[1]\n"
                "if not out.endswith('.npz'):\n"
                "    out += '.npz'\n"
                "np.savez(out, field=np.ones(4))\n"
                "print('PROXY_METRICS_BEGIN')\n"
                "print('time_s=0.01')\n"
                "print(f'output_file={out}')\n"
                "print('PROXY_METRICS_END')\n"
            )
        server_proxy.proxy_manage(
            op="register", name="fast", executable_path=exe,
            run_cmd_template=f"{sys.executable} {{executable}} {{output_file}}",
            output_format="npz", confirm=True,
        )
        server_proxy.proxy_manage(
            op="suite_define", name="fastb",
            cases=[{"case_id": "a", "proxy_name": "fast"}], confirm=True,
        )
        # The ratchet needs code to edit that is not the harness itself.
        tracked = os.path.join(self.root, "tracked.py")
        with open(tracked, "w") as fh:
            fh.write("TUNABLE = 1\n")
        res = _eval(
            op="init", proxy_name="fast", benchmark_name="fastb",
            proxy_source_path=exe, optimize_paths=[tracked], primary_metric="time_s",
            requirements=[{"metric": "time_s", "operator": "lt",
                           "threshold": 100.0}],
            confirm=True,
        )
        self.assertEqual(res.get("status"), "ok")
        return exe

    def _run_runner(self) -> str:
        import sys
        from unittest import mock
        cfg, err_response, run_dir, _notice = eval_runs.prepare_run("fast")
        self.assertIsNone(err_response)
        procs.update_opt_active_link("fast", run_dir)
        from mimir.servers.proxy import _proxy_runner
        with mock.patch.object(sys, "argv",
                               ["_proxy_runner", "--run-dir", run_dir]):
            _proxy_runner.main()
        return run_dir

    def _ledger_lines(self) -> list[dict]:
        path = os.path.join(layout.opt_session_runs_dir("fast"), "ledger.jsonl")
        if not os.path.isfile(path):
            return []
        with open(path) as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def test_ledger_and_best_settle_without_results_call(self) -> None:
        self._setup_session()
        run_dir = self._run_runner()

        # No results() call — the runner itself must have settled everything.
        lines = self._ledger_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["verdict"], "accept")
        best = ratchet.load_best("fast")
        self.assertIsNotNone(best)
        self.assertEqual(best["run_id"], os.path.basename(run_dir))
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "ratchet.json")))
        # The run recorded where it executed, and the baseline pinned the session there.
        with open(os.path.join(run_dir, "machine.json")) as fh:
            machine = json.load(fh)
        self.assertTrue(machine["machine_signature"])
        from mimir.servers.proxy._ops import eval_session as _es
        self.assertEqual(_es.load_opt_config("fast")["machine"]["machine_signature"],
                         machine["machine_signature"])
        # The accepted state is the TREE as it stood at launch, recorded for the whole
        # optimize_paths set — not a copy of one source file, which could only ever
        # restore part of a multi-file change.
        launch = read_json(os.path.join(run_dir, "tree_at_launch.json"))
        self.assertTrue(launch, "no launch tree recorded")
        self.assertEqual(best["tree_snapshot"], launch["snapshot_id"])

    def test_results_after_runner_settle_is_idempotent(self) -> None:
        self._setup_session()
        self._run_runner()
        res = server_proxy.proxy_eval_status(op="results", proxy_name="fast")
        self.assertEqual(res.get("verdict"), "accept")
        # Replay, not a second settle: still exactly one ledger entry.
        self.assertEqual(len(self._ledger_lines()), 1)


class ReferenceRequirementGuardTests(_TmpStorageTest):
    """init/configure must reject reference-dependent requirements that the
    benchmark setup can never satisfy (the dead-end an agent once escaped by
    forging the metric from inside the proxy)."""

    def _source(self) -> str:
        """The harness, and the code it exercises — init refuses them being one file."""
        path = os.path.join(self.root, "harness.py")
        with open(path, "w") as fh:
            fh.write("import optimized\n")
        self.optimized = os.path.join(self.root, "optimized.py")
        with open(self.optimized, "w") as fh:
            fh.write("VERSION = 'v0'\n")
        return path

    def _init(self, requirements: list[dict], benchmark: str = "bench") -> dict:
        src = self._source()
        return _eval(
            op="init", proxy_name="tiny", benchmark_name=benchmark,
            requirements=requirements, proxy_source_path=src,
            optimize_paths=[self.optimized],
            confirm=True,
        )

    def test_init_rejects_reference_metric_without_reference(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        res = self._init([{"metric": "conservation_residual",
                           "operator": "lt", "threshold": 1e-3}])
        self.assertEqual(res.get("status"), "error")
        self.assertIn("sealed reference", res["error"])
        self.assertIn("benchmark_create", res["error"])

    def test_init_rejects_conservation_without_conserved_metric(self) -> None:
        self._register()  # no conserved_metric in metadata
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny",
                    "reference_name": "some_ref"}], confirm=True,
        )
        res = self._init([{"metric": "conservation_residual",
                           "operator": "lt", "threshold": 1e-3}])
        self.assertEqual(res.get("status"), "error")
        self.assertIn("conserved_metric", res["error"])

    def test_init_accepts_when_setup_is_complete(self) -> None:
        self._register(metadata={"conserved_metric": "time_s"})
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny",
                    "reference_name": "some_ref"}], confirm=True,
        )
        res = self._init([
            {"metric": "conservation_residual", "operator": "lt",
             "threshold": 1e-3},
            {"metric": "time_s", "operator": "lt", "threshold": 100.0},
        ])
        self.assertEqual(res.get("status"), "ok")

    def test_configure_recheck_blocks_bad_requirements(self) -> None:
        self._register()
        server_proxy.proxy_manage(
            op="suite_define", name="bench",
            cases=[{"case_id": "a", "proxy_name": "tiny"}], confirm=True,
        )
        res = self._init([{"metric": "time_s", "operator": "lt",
                           "threshold": 100.0}])
        self.assertEqual(res.get("status"), "ok")
        res = _eval(
            op="configure", proxy_name="tiny",
            requirements=[{"metric": "l2_rel", "operator": "lt",
                           "threshold": 1e-3}],
            confirm=True,
        )
        self.assertEqual(res.get("status"), "error")
        self.assertIn("sealed reference", res["error"])


if __name__ == "__main__":
    import unittest
    unittest.main()


class MachinePinningTests(_RatchetFixture):
    """A timing is compared only with timings taken on the same kind of machine.

    Where the run executes is recorded by the run itself (``machine.json``), so a
    baseline measured on the login node and a run on a compute node — or on two kinds
    of node in one partition — are never judged against each other.
    """

    def _on(self, run_dir: str, host: str, signature: str) -> None:
        with open(os.path.join(run_dir, "machine.json"), "w") as fh:
            json.dump({"host": host, "execution_context": "login", "arch": "x86_64",
                       "cpu_model": f"cpu of {host}", "machine_signature": signature}, fh)

    def test_run_on_another_machine_is_not_compared(self) -> None:
        self._init(max_stall=5)
        base = self._complete_run("20240101T000000Z", all_passed=True, time_s=9.0)
        self._on(base, "login1", "sig-login")
        self.assertEqual(self._results()["verdict"], "accept")

        self._write_source("A")
        other = self._complete_run("20240101T000100Z", all_passed=True, time_s=2.0)
        self._on(other, "node07", "sig-node")
        res = self._results()
        self.assertEqual(res["verdict"], "incomparable")
        self.assertIn("node07", res["recommendation"])
        self.assertIn("rebaseline", res["next_step"])
        # The 4.5x "speedup" is hardware: it must not become the best.
        self.assertEqual(ratchet.load_best("tiny")["primary_value"], 9.0)
        self.assertEqual(res["stall"], 0)

        # Same machine as the baseline: compared as usual.
        self._write_source("B")
        same = self._complete_run("20240101T000200Z", all_passed=True, time_s=5.0)
        self._on(same, "login1", "sig-login")
        self.assertEqual(self._results()["verdict"], "accept")

    def test_same_kind_of_node_is_comparable_across_hosts(self) -> None:
        """A local baseline inside an allocation and a batch run on another node of the
        same kind carry one signature, so they compare."""
        self._init(max_stall=5)
        base = self._complete_run("20240101T000000Z", all_passed=True, time_s=9.0)
        self._on(base, "node01", "sig-icelake")
        self._results()
        self._write_source("A")
        run = self._complete_run("20240101T000100Z", all_passed=True, time_s=4.0)
        self._on(run, "node02", "sig-icelake")
        self.assertEqual(self._results()["verdict"], "accept")

    def test_rebaseline_repins_the_session(self) -> None:
        self._init(max_stall=5)
        base = self._complete_run("20240101T000000Z", all_passed=True, time_s=9.0)
        self._on(base, "login1", "sig-login")
        self._results()
        _eval(op="rebaseline", confirm=True)
        from mimir.servers.proxy._ops import eval_session as _es
        self.assertNotIn("machine", _es.load_opt_config("tiny"))
        node = self._complete_run("20240101T000100Z", all_passed=True, time_s=3.0)
        self._on(node, "node07", "sig-node")
        self._results()
        self.assertEqual(_es.load_opt_config("tiny")["machine"]["host"], "node07")


class ProxySlurmScriptTests(_RatchetFixture):
    def setUp(self) -> None:
        super().setUp()
        pin_local_scheduler(self)

    def test_header_keeps_one_node_and_adds_targeting(self) -> None:
        from mimir.servers.proxy._lib.command import batch_header_lines
        plain = batch_header_lines(job_name="j", partition="p", cpus_per_task=8,
                               wall_time="01:00:00", mem="32G", log_file="/x/log")
        self.assertIn("#SBATCH --nodes=1", plain)
        self.assertIn("#SBATCH --ntasks=1", plain)
        self.assertIn("#SBATCH --mem=32G", plain)
        self.assertFalse([ln for ln in plain if "--exclusive" in ln or "--constraint" in ln])
        aimed = batch_header_lines(job_name="j", partition="p", cpus_per_task=8,
                               wall_time="01:00:00", mem="32G", log_file="/x/log",
                               constraint="icelake", exclusive=True, ntasks=4)
        for want in ("#SBATCH --constraint=icelake", "#SBATCH --exclusive", "#SBATCH --ntasks=4"):
            self.assertIn(want, aimed)

    def test_eval_job_picks_its_python_on_the_node_and_is_exclusive(self) -> None:
        from mimir.servers.proxy._ops import slurm as slurm_ops
        self._init()
        seen = {}

        def fake_submit(run_dir, script, **kw):
            seen["script"] = script
            return "321", None

        orig = slurm_ops.submit_batch
        slurm_ops.submit_batch = fake_submit
        try:
            res = server_proxy.proxy_cluster(op="eval", partition="cpu", constraint="icelake",
                                           confirm=True)
        finally:
            slurm_ops.submit_batch = orig
        self.assertEqual(res.get("status"), "ok")
        script = seen["script"]
        self.assertIn("#SBATCH --exclusive", script)          # a timing: default on
        self.assertIn("#SBATCH --constraint=icelake", script)
        self.assertIn(".venv-", script)
        self.assertIn('"$_MIMIR_PY" ', script)

    def test_single_run_is_not_exclusive_by_default(self) -> None:
        from mimir.servers.proxy._ops import slurm as slurm_ops
        self._register()
        seen = {}

        def fake_submit(run_dir, script, **kw):
            seen["s"] = script
            return "1", None

        orig = slurm_ops.submit_batch
        slurm_ops.submit_batch = fake_submit
        try:
            server_proxy.proxy_cluster(op="run", partition="cpu", proxy_name="tiny", confirm=True)
        finally:
            slurm_ops.submit_batch = orig
        self.assertNotIn("--exclusive", seen["s"])
        self.assertIn('"$_MIMIR_PY"', seen["s"])              # post-run step on the node

    def test_bad_constraint_is_refused(self) -> None:
        res = server_proxy.proxy_cluster(op="run", partition="cpu", proxy_name="tiny",
                                       constraint="x y", confirm=True)
        self.assertEqual(res.get("status"), "error")
