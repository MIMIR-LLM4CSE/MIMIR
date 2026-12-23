"""A bench's campaign end to end, on this machine: a solver whose time and outputs are
read from a kernel file, through a workspace reached by a symbolic link."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from mimir.shared import exec_seals
from mimir.shared.bench import campaign, config as config_mod
from mimir.shared.bench.campaign import baseline, doctor
from mimir.shared.bench.campaign.doctor import commands_missing
from mimir.shared.bench.campaign.judging import margins_of
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.profiling import PROFILE_FILE
from mimir.shared.bench.ratchet import MIN_IMPROVEMENT
from mimir.shared.bench.store import BenchStore
from mimir.shared.bench.workspace import Workspace
from mimir.shared.cluster import cpu_facts

SOLVER = """\
import os, sys
import numpy as np
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
os.makedirs(sys.argv[1], exist_ok=True)
np.save(os.path.join(sys.argv[1], "field.npy"), np.arange(8.0) * float(cfg["scale"]))
print("Elapsed:", cfg["cost"], "s")
"""


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _fields(cost: str = "2.0") -> dict:
    return {"name": "kern",
            "code": {"paths": ["src/"]},
            "run": {"cmd": f"{sys.executable} solve.py {{trial.outputs}}", "repeat": 3,
                    "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
            "check": {"metrics": {"l2_rel": {"lte": 1e-9}}},
            "goal": {"minimize": "time_s"}}


class _Bench(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.real = os.path.join(tmp, "real")
        self.link = os.path.join(tmp, "link")
        _write(os.path.join(self.real, "solve.py"), SOLVER)
        self.kernel(cost="2.0")
        os.symlink(self.real, self.link)
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(tmp, "benches")})
        env.start()
        self.addCleanup(env.stop)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{_wid(self.real)}-kern")

    def kernel(self, cost: str, scale: str = "1.0") -> None:
        _write(os.path.join(self.real, "src", "kernel.txt"), f"cost={cost}\nscale={scale}\n")

    def setup_bench(self) -> dict:
        return campaign.setup(self.store, self.link, "kern", fields=_fields())

    def listing(self) -> list[str]:
        return sorted(os.path.relpath(os.path.join(d, f), self.real)
                      for d, _dirs, files in os.walk(self.real) for f in files)


def _wid(root: str) -> str:
    from mimir.shared.paths.state import workspace_id
    return workspace_id(os.path.realpath(root))


class SetupTests(_Bench):
    def test_setup_reaches_the_baseline_in_one_call_and_writes_nothing_in_the_workspace(self) -> None:
        before = self.listing()
        res = self.setup_bench()
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual([s["step"] for s in res["steps"]],
                         ["config", "doctor", "build", "run", "check", "reference", "baseline", "campaign"])
        self.assertEqual(res["baseline"]["value"], 2.0)
        self.assertEqual(res["next"]["tool"], "bench_try")
        self.assertEqual(self.listing(), before)
        self.assertFalse(self.store.dir.startswith(self.real))

    def test_store_dir_puts_the_bench_and_its_trials_where_it_names(self) -> None:
        # The nodes did not see MIMIR's state, and the only way to move the store
        # was a variable of the server's own environment. The session moves the bench now.
        away = os.path.join(os.path.dirname(self.real), "shared", "benches")
        res = campaign.setup(self.store, self.link, "kern", fields=_fields(), store_dir=away)
        self.assertEqual(res["status"], "ok", res)
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual(b.dir(), os.path.join(away, "kern"))
        self.assertTrue(b.trial_dir(0).startswith(os.path.join(away, "kern")))
        self.assertTrue(os.path.isfile(os.path.join(away, "kern", "bench.toml")))
        self.assertFalse(os.path.exists(os.path.join(self.store.dir, "kern")))
        self.assertEqual(self.store.names(), ["kern"])
        self.assertEqual(res["steps"][0]["moved_to"], os.path.join(away, "kern"))
        from mimir.shared.paths.trusted_read_roots import relocated_bench_dirs
        self.assertEqual(relocated_bench_dirs([self.store.dir]), [os.path.join(away, "kern")])

    def test_an_existing_bench_moves_once_its_campaign_is_closed(self) -> None:
        self.setup_bench()
        away = os.path.join(os.path.dirname(self.real), "shared")
        with self.assertRaises(BenchError) as caught:
            campaign.setup(self.store, self.link, "kern", store_dir=away)
        self.assertIn("campaign open", str(caught.exception))
        self.assertEqual(campaign.Bench.open(self.store, "kern").dir(), os.path.join(self.store.dir, "kern"))
        campaign.decide(self.store, "kern", "end")
        res = campaign.setup(self.store, self.link, "kern", store_dir=away)
        self.assertEqual(res["status"], "ok", res)
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual(b.dir(), os.path.join(away, "kern"))
        self.assertTrue(b.last())  # the closed campaign came along
        # And back: the store's own place drops the relocation.
        campaign.decide(self.store, "kern", "end")
        campaign.setup(self.store, self.link, "kern", store_dir=self.store.dir)
        self.assertEqual(campaign.Bench.open(self.store, "kern").dir(), os.path.join(self.store.dir, "kern"))
        self.assertNotIn("dir", self.store.index()["kern"])

    def test_a_relative_store_dir_is_refused(self) -> None:
        with self.assertRaises(BenchError):
            campaign.setup(self.store, self.link, "kern", fields=_fields(), store_dir="benches")

    def test_a_bench_with_a_missing_code_path_is_refused_by_name(self) -> None:
        fields = {**_fields(), "code": {"paths": ["src/absent.f90"]}}
        with self.assertRaises(BenchError) as caught:
            campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertIn("src/absent.f90", str(caught.exception))

    def test_a_run_that_fails_stops_at_the_run_with_its_output(self) -> None:
        os.remove(os.path.join(self.real, "src", "kernel.txt"))
        _write(os.path.join(self.real, "src", "other.txt"), "x")
        res = self.setup_bench()
        self.assertEqual(res["stopped_at"], "run")
        self.assertIn("kernel.txt", res["steps"][-1]["stderr_tail"])
        self.assertEqual(res["next"]["args"]["from_step"], "build")
        self.assertEqual(campaign.Bench.open(self.store, "kern").active(), "")

    def test_the_run_program_is_sealed_while_the_campaign_is_open(self) -> None:
        self.setup_bench()
        sealed = exec_seals.sealed()
        self.assertIn(os.path.join(os.path.realpath(self.real), "solve.py"), sealed)
        campaign.decide(self.store, "kern", "end")
        self.assertNotIn(os.path.join(os.path.realpath(self.real), "solve.py"), exec_seals.sealed())


class TrialTests(_Bench):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.setup_bench()["status"], "ok")

    def test_a_faster_edit_is_accepted_and_becomes_the_best(self) -> None:
        self.kernel(cost="1.0")
        res = campaign.try_trial(self.store, "kern", "halve the cost")
        self.assertEqual((res["verdict"], res["kind"]), ("accept", "improved"), res)
        self.assertEqual(res["delta_pct"], -50.0)
        self.assertEqual(res["best"], {"trial": 1, "value": 1.0, "on_start": 1.0})

    def test_a_slower_edit_is_rejected_and_revert_restores_the_best(self) -> None:
        self.kernel(cost="3.0")
        res = campaign.try_trial(self.store, "kern", "slower")
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "regressed"), res)
        self.assertEqual(res["next"], {"tool": "bench_decide", "args": {"name": "kern", "action": "revert"}})
        back = campaign.decide(self.store, "kern", "revert")
        self.assertEqual(back["files"], ["src/kernel.txt"])
        with open(os.path.join(self.real, "src", "kernel.txt")) as fh:
            self.assertIn("cost=2.0", fh.read())

    def test_a_wrong_answer_fails_the_check_however_fast(self) -> None:
        self.kernel(cost="0.5", scale="1.5")
        res = campaign.try_trial(self.store, "kern", "fast and wrong")
        self.assertEqual((res["verdict"], res["kind"], res["feasible"]), ("reject", "check_failed", False))
        self.assertIn("l2_rel", res["why"])

    def test_a_new_file_under_code_paths_is_kept_and_removed_on_revert(self) -> None:
        _write(os.path.join(self.real, "src", "helper.txt"), "new")
        self.kernel(cost="3.0")
        campaign.try_trial(self.store, "kern", "a helper")
        campaign.decide(self.store, "kern", "revert")
        self.assertFalse(os.path.exists(os.path.join(self.real, "src", "helper.txt")))

    def test_the_same_files_twice_say_they_measure_the_noise(self) -> None:
        res = campaign.try_trial(self.store, "kern", "nothing")
        self.assertEqual(res["kind"], "within_margin")
        self.assertTrue(any("noise" in w for w in res["warnings"]))

    def test_another_machine_is_incomparable(self) -> None:
        with mock.patch.object(cpu_facts, "local_machine", return_value={"host": "elsewhere", "machine_signature": "x"}):
            res = campaign.try_trial(self.store, "kern", "moved")
        self.assertEqual((res["verdict"], res["kind"]), ("incomparable", "machine"))

    def test_a_tradeoff_kept_records_its_reason(self) -> None:
        self.kernel(cost="3.0")
        campaign.try_trial(self.store, "kern", "slower but simpler")
        kept = campaign.decide(self.store, "kern", "keep", trial=1, reason="simpler to port")
        self.assertEqual(kept["best"], 1)
        rows = campaign.status(self.store, "kern", "trials")["trials"]
        self.assertEqual(rows[1]["judged"]["reason"], "simpler to port")

    def test_status_reads_the_overview_diff_metrics_and_usage(self) -> None:
        self.kernel(cost="1.0")
        campaign.try_trial(self.store, "kern", "faster")
        over = campaign.status(self.store, "kern")
        self.assertEqual((over["baseline"], over["best"], over["trials"]), (2.0, {"trial": 1, "value": 1.0, "on_start": 1.0}, 1))
        diff = campaign.status(self.store, "kern", "diff", trial=1)["diff"]
        self.assertIn("-cost=2.0", diff)
        self.assertIn("+cost=1.0", diff)
        self.assertEqual(campaign.status(self.store, "kern", "metrics", trial=1)["values"]["time_s"], 1.0)
        self.assertGreater(campaign.status(self.store, "kern", "usage")["bytes"], 0)
        self.assertEqual([b["bench"] for b in campaign.status(self.store)["benches"]], ["kern"])

    def test_the_budget_stops_the_trials(self) -> None:
        cfg = os.path.join(self.store.bench("kern"), "bench.toml")
        with open(cfg, "a") as fh:
            fh.write("\n[budget]\nmax_trials = 1\n")
        campaign.try_trial(self.store, "kern", "one")
        with self.assertRaises(BenchError) as caught:
            campaign.try_trial(self.store, "kern", "two")
        self.assertIn("budget", str(caught.exception))

    def test_end_reports_the_gain(self) -> None:
        self.kernel(cost="1.0")
        campaign.try_trial(self.store, "kern", "faster")
        res = campaign.decide(self.store, "kern", "end")
        self.assertEqual(res["gain_pct"], 50.0)
        with self.assertRaises(BenchError):
            campaign.try_trial(self.store, "kern", "after the end")


    def test_clean_drops_the_closed_campaigns_but_the_last_and_their_snapshots(self) -> None:
        first = campaign.Bench.open(self.store, "kern").active()
        self.kernel(cost="3.0")
        campaign.try_trial(self.store, "kern", "slower")
        campaign.decide(self.store, "kern", "revert")
        campaign.decide(self.store, "kern", "end")
        campaign.setup(self.store, self.real, "kern", from_step="build")
        last = campaign.Bench.open(self.store, "kern").active()
        campaign.decide(self.store, "kern", "end")
        campaign.setup(self.store, self.real, "kern", from_step="build")
        now = campaign.Bench.open(self.store, "kern").active()
        res = campaign.decide(self.store, "kern", "clean")
        self.assertEqual((res["removed"], res["kept"]), ([first], sorted({last, now})))
        self.assertGreaterEqual(res["blobs_removed"], 1)
        self.assertFalse(os.path.isdir(self.store.campaign("kern", first)))
        self.assertTrue(campaign.try_trial(self.store, "kern", "still measured")["verdict"])

    def test_delete_waits_for_the_end_and_leaves_the_workspace(self) -> None:
        before = self.listing()
        with self.assertRaises(BenchError) as caught:
            campaign.decide(self.store, "kern", "delete")
        self.assertIn("end", caught.exception.hint or "")
        campaign.decide(self.store, "kern", "end")
        res = campaign.decide(self.store, "kern", "delete")
        self.assertGreater(res["freed_bytes"], 0)
        self.assertEqual((self.store.names(), self.store.index()), ([], {}))
        self.assertEqual(self.listing(), before)


    def test_a_large_reference_is_said(self) -> None:
        with mock.patch.object(baseline, "REFERENCE_WARN_BYTES", 0):
            campaign.decide(self.store, "kern", "end")
            res = campaign.setup(self.store, self.real, "kern", from_step="build")
        self.assertTrue(any("reference's outputs take" in w for w in res.get("warnings", [])), res.get("warnings"))


class MaximisedTests(_Bench):
    """A gain is a gain whichever way the goal points."""

    def test_a_throughput_doubled_is_a_gain_of_half_the_time(self) -> None:
        _write(os.path.join(self.real, "solve.py"), SOLVER + 'print(f"rate={10 / float(cfg[\'cost\'])}")\n')
        fields = {**_fields(), "goal": {"maximize": "rate"}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")
        self.kernel(cost="1.0")
        res = campaign.try_trial(self.store, "kern", "twice as fast")
        self.assertEqual((res["verdict"], res["best"]["value"]), ("accept", 10.0), res)
        self.assertEqual(campaign.status(self.store, "kern")["gain_pct"], 50.0)
        self.assertEqual(campaign.decide(self.store, "kern", "end")["gain_pct"], 50.0)


class ClockTests(_Bench):
    """A timing describes the clock as much as the code: a governor switched since the
    baseline is not compared, and a clock moving under draws that disagree is said."""

    def machine(self, governor: str) -> dict:
        from mimir.shared.cluster.cpu_facts import local_machine
        return {**local_machine(), "power": {"governors": [governor]}}

    def test_the_clock_set_otherwise_is_incomparable(self) -> None:
        with mock.patch.object(cpu_facts, "local_machine", return_value=self.machine("performance")):
            self.assertEqual(self.setup_bench()["status"], "ok")
        with mock.patch.object(cpu_facts, "local_machine", return_value=self.machine("powersave")):
            res = campaign.try_trial(self.store, "kern", "same code, another governor")
        self.assertEqual((res["verdict"], res["kind"]), ("incomparable", "machine"), res)
        self.assertIn("clock", res["why"])
        with mock.patch.object(cpu_facts, "local_machine", return_value=self.machine("performance")):
            res = campaign.try_trial(self.store, "kern", "same code, same governor")
        self.assertEqual(res["kind"], "within_margin", res)

    def test_a_clock_moving_under_draws_that_disagree_is_said(self) -> None:
        from mimir.shared.bench import measure
        draws = [{"time_s": 1.0}, {"time_s": 1.1}, {"time_s": 1.2}]
        moving = {"case": "c", "draws": draws, "clocks_khz": [3.0e6, 2.4e6, 2.0e6]}
        steady = {"case": "c", "draws": draws, "clocks_khz": [3.0e6, 3.0e6, 3.0e6]}
        self.assertIn("the clock moved by", measure.clock_warning([moving], "time_s"))
        self.assertIsNone(measure.clock_warning([steady], "time_s"))
        self.assertIsNone(measure.clock_warning([{**moving, "draws": [{"time_s": 1.0}] * 3}], "time_s"))


class NoiseTests(_Bench):
    """A margin is how much the best's own draws move: one draw slowed by another process
    does not widen it, it follows the best as trials are kept, and the cores others took
    are said."""

    def test_one_busy_draw_does_not_widen_the_noise(self) -> None:
        from mimir.shared.bench import measure
        self.assertAlmostEqual(measure.noise([46.0, 46.0, 49.0, 54.0, 118.0]), 8 / 49)
        self.assertAlmostEqual(measure.noise([1.0, 1.2]), 0.2 / 1.1)
        self.assertEqual(measure.margins({"time_s": [1.0] * 5}, ["time_s", "peak_rss_mb"]),
                         {"time_s": 0.02, "peak_rss_mb": 0.02})

    def test_the_margin_follows_the_best_and_each_objective_its_own_draws(self) -> None:
        fields = {**_fields(), "goal": {"minimize": "time_s", "also": [{"metric": "peak_rss_mb", "goal": "min"}]}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")
        b = campaign.Bench.open(self.store, "kern")
        best = {"draws": {"time_s": [78.0, 80.0, 82.0, 84.0], "peak_rss_mb": [100.0, 100.0, 100.0, 100.0]}}
        self.assertAlmostEqual(margins_of(b, best)["time_s"], 2 / 81)
        self.assertEqual(margins_of(b, best)["peak_rss_mb"], MIN_IMPROVEMENT)
        self.assertEqual(margins_of(b, {"draws": {"time_s": [3.0, 3.0, 3.0, 3.0]}})["time_s"],
                         MIN_IMPROVEMENT)

    def test_cores_other_processes_took_are_said(self) -> None:
        from mimir.shared.bench import measure
        busy = {"case": "c", "cores": {"run": [3.9, 4.0], "others": [0.1, 1.2], "allowed": 4}}
        said = measure.load_warning([busy])
        self.assertIn("up to 1.2 cores", said)
        self.assertIn("4 cores it may use", said)
        self.assertIsNone(measure.load_warning([{**busy, "cores": {**busy["cores"], "others": [0.1, 0.2]}}]))
        self.assertNotIn("may use", measure.load_warning([{**busy, "cores": {**busy["cores"], "run": [1.0]}}]))

    def test_busy_seconds_count_the_cores_this_process_may_use(self) -> None:
        from mimir.shared.cluster import cpu_facts
        stat = os.path.join(self.real, "stat")
        _write(stat, "cpu  900 0 900 9000 0 0 0 0 0 0\n"
                     "cpu0 100 0 100 1000 50 0 0 0 0 0\n"
                     "cpu1 400 0 400 4000 0 0 0 0 0 0\n")
        with mock.patch.object(cpu_facts, "_cpus", return_value=[0]), \
                mock.patch.object(cpu_facts.os, "sysconf", return_value=100):
            self.assertEqual(cpu_facts.busy_seconds(stat), (2.0, 1))
        self.assertIsNone(cpu_facts.busy_seconds(os.path.join(self.real, "none")))

    def test_each_draw_records_the_cores_busy(self) -> None:
        self.assertEqual(self.setup_bench()["status"], "ok")
        b = campaign.Bench.open(self.store, "kern")
        with open(os.path.join(b.trial_dir(0), "trial.json")) as fh:
            cores = json.load(fh)["cases"][0]["cores"]
        if cores["allowed"]:  # /proc says nothing on some systems
            self.assertEqual((len(cores["run"]), len(cores["others"])), (3, 3))


class FirstDrawTests(_Bench):
    """A wrong answer is seen at the first draw, and the others are not paid for."""

    def draws(self, trial: int) -> list[str]:
        logs = os.path.join(campaign.Bench.open(self.store, "kern").trial_dir(trial), "logs")
        return sorted(f for f in os.listdir(logs) if not f.endswith("check.log"))

    def test_a_wrong_trial_runs_once_and_still_says_its_time(self) -> None:
        self.setup_bench()
        self.kernel(cost="1.0", scale="1.5")
        res = campaign.try_trial(self.store, "kern", "fast and wrong")
        self.assertEqual((res["verdict"], res["kind"], res["value"]), ("reject", "check_failed", 1.0), res)
        self.assertIn("at the first draw", res["why"])
        self.assertIn("l2_rel", res["why"])
        self.assertEqual(self.draws(1), ["default.0.log"])
        self.kernel(cost="1.0")
        self.assertEqual(campaign.try_trial(self.store, "kern", "fast")["verdict"], "accept")
        self.assertEqual(len(self.draws(2)), 3)

    def test_a_wrong_draw_among_right_ones_is_named(self) -> None:
        _write(os.path.join(self.real, "solve.py"), SOLVER + (
            "n = int(open('n').read())\nopen('n', 'w').write(str((n + 1) % 3))\n"
            "if n == 1 and float(cfg['cost']) < 2:\n"
            "    np.save(os.path.join(sys.argv[1], 'field.npy'), np.arange(8.0) * 1.5)\n"))
        _write(os.path.join(self.real, "n"), "0")
        self.assertEqual(self.setup_bench()["status"], "ok")
        self.kernel(cost="1.0")
        res = campaign.try_trial(self.store, "kern", "a race, once in three")
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "check_failed"), res)
        self.assertIn("draw 2", res["why"])
        self.assertEqual(len(self.draws(1)), 3)
        held = campaign.Bench.open(self.store, "kern").trial_dir(1)
        self.assertFalse(os.path.exists(os.path.join(held, "draws")))

    def test_a_check_command_sees_each_different_answer(self) -> None:
        _write(os.path.join(self.real, "solve.py"), SOLVER + (
            "n = int(open('n').read())\nopen('n', 'w').write(str((n + 1) % 3))\n"
            "open(os.path.join(sys.argv[1], 'note.txt'), 'w').write('bad' if n == 1 and float(cfg['cost']) < 2 else 'good')\n"))
        _write(os.path.join(self.real, "n"), "0")
        fields = {**_fields(), "check": {"cmd": "grep -q good {trial.outputs}/note.txt"}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")
        self.kernel(cost="1.0")
        res = campaign.try_trial(self.store, "kern", "a race, once in three")
        self.assertEqual(res["kind"], "check_failed", res)
        self.assertIn("the check failed on default, at draw 2 of 3", res["why"])

    def test_a_check_command_runs_once_a_trial_and_a_wrong_case_stops_the_next(self) -> None:
        _write(os.path.join(self.real, "check.py"),
               "import os, sys\nimport numpy as np\nopen(sys.argv[2], 'a').write('x')\n"
               "sys.exit(int(np.load(os.path.join(sys.argv[1], 'field.npy'))[1] != 1.0))\n")
        count = os.path.join(self.real, "counted.txt")
        fields = {**_fields(), "cases": [{"name": "a"}, {"name": "b"}],
                  "check": {"cmd": f"{sys.executable} check.py {{trial.outputs}} {count}"}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")
        os.remove(count)
        self.kernel(cost="1.0")
        self.assertEqual(campaign.try_trial(self.store, "kern", "fast")["verdict"], "accept")
        with open(count) as fh:
            self.assertEqual(fh.read(), "xx")
        self.kernel(cost="0.5", scale="2.0")
        res = campaign.try_trial(self.store, "kern", "wrong")
        self.assertIn("the check failed on a", res["why"])
        self.assertEqual(self.draws(2), ["a.0.log"])


class PhaseTests(_Bench):
    """``run.phases`` reads what the code prints of its own parts, beside the best's."""

    def setUp(self) -> None:
        super().setUp()
        _write(os.path.join(self.real, "solve.py"), SOLVER + textwrap.dedent("""\
            cost = float(cfg["cost"])
            print("  solve took", cost / 2, "ms")
            print("  solve took", cost, "ms")
            print("  write took 500.0 ms")
            """))

    def setup_phases(self, regex: str = r"(?P<name>\w+) took (?P<time>[0-9.]+)") -> dict:
        fields = _fields()
        fields["run"]["phases"] = {"regex": regex, "unit": "ms"}
        return campaign.setup(self.store, self.link, "kern", fields=fields)

    def test_a_trial_says_which_phase_its_time_moved_in(self) -> None:
        res = self.setup_phases()
        base = next(s for s in res["steps"] if s["step"] == "baseline")
        self.assertEqual(base["phases"], {"solve": 0.002, "write": 0.5})
        self.kernel(cost="1.0")
        res = campaign.try_trial(self.store, "kern", "a faster solve")
        self.assertEqual(res["phases"], {"solve": {"s": 0.001, "best_s": 0.002, "delta_pct": -50.0},
                                         "write": {"s": 0.5, "best_s": 0.5, "delta_pct": 0.0}})

    def test_a_regex_that_finds_no_phase_is_said(self) -> None:
        res = self.setup_phases(r"(?P<name>\w+) lasted (?P<time>[0-9.]+)")
        self.assertIn("run.phases.regex", " ".join(res["warnings"]))

    def test_a_regex_without_its_two_groups_is_refused(self) -> None:
        with self.assertRaisesRegex(BenchError, "run.phases.regex"):
            self.setup_phases(r"(\w+) took ([0-9.]+)")


# The first draw of a run is off by -noise, the later ones by +noise: a spread the baseline
# measures the same way every time.
FIELD_SOLVER = """\
import os, sys
import numpy as np
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
os.makedirs(sys.argv[1], exist_ok=True)
later = 1 if os.path.isdir(os.path.join(sys.argv[1], "..", "..", "draws")) else -1
field = np.arange(1.0, 9.0) * float(cfg["scale"]) * (1 + float(cfg["noise"]) * later)
field = field.astype(cfg["dtype"])
if cfg["fmt"] == "bin":
    field.tofile(os.path.join(sys.argv[1], "field.bin"))
else:
    np.save(os.path.join(sys.argv[1], "field.npy"), field)
print("Elapsed:", cfg["cost"], "s")
"""


class AccuracyTests(_Bench):
    """What a trial's fields are held to: a default bound with no rule, loosened to the
    reference's float type and to the baseline's own run-to-run spread, raw binary fields
    by their declared type."""

    def setUp(self) -> None:
        super().setUp()
        _write(os.path.join(self.real, "solve.py"), FIELD_SOLVER)
        self.field(scale="1.0")

    def field(self, scale: str, noise: str = "0", dtype: str = "float64", fmt: str = "npy") -> None:
        _write(os.path.join(self.real, "src", "kernel.txt"),
               f"cost=2.0\nscale={scale}\nnoise={noise}\ndtype={dtype}\nfmt={fmt}\n")

    def setup_with(self, check: dict | None = None) -> dict:
        fields = {k: v for k, v in _fields().items() if k != "check"}
        return campaign.setup(self.store, self.link, "kern", fields={**fields, **({"check": check} if check else {})})

    def bound(self, res: dict, metric: str = "l2_rel") -> dict:
        b = campaign.Bench.open(self.store, "kern")
        with open(os.path.join(b.trial_dir(res["trial"]), "trial.json")) as fh:
            return next(r for r in json.load(fh)["bounds"] if r["metric"] == metric)

    def test_with_no_rule_a_wrong_answer_is_refused(self) -> None:
        self.assertEqual(self.setup_with()["status"], "ok")
        self.field(scale="1.0001")
        res = campaign.try_trial(self.store, "kern", "a little wrong")
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "check_failed"), res)
        self.assertEqual(self.bound(res)["threshold"], 1e-10)

    def test_a_float32_field_is_held_to_what_float32_keeps(self) -> None:
        self.field(scale="1.0", dtype="float32")
        self.assertEqual(self.setup_with()["status"], "ok")
        self.field(scale="1.000001", dtype="float32")
        res = campaign.try_trial(self.store, "kern", "a rounding away")
        self.assertNotEqual(res["kind"], "check_failed", res)
        self.assertEqual(self.bound(res)["loosened_by"], "precision_floor")
        self.field(scale="1.001", dtype="float32")
        self.assertEqual(campaign.try_trial(self.store, "kern", "wrong")["kind"], "check_failed")

    def test_a_code_that_moves_on_its_own_is_held_to_its_spread(self) -> None:
        self.field(scale="1.0", noise="1e-6")
        started = self.setup_with()
        self.assertEqual(started["status"], "ok", started)
        self.field(scale="1.000001", noise="1e-6")
        res = campaign.try_trial(self.store, "kern", "within its spread")
        self.assertNotEqual(res["kind"], "check_failed", res)
        self.assertEqual(self.bound(res)["loosened_by"], "of_baseline")
        self.field(scale="1.01", noise="1e-6")
        self.assertEqual(campaign.try_trial(self.store, "kern", "wrong")["kind"], "check_failed")

    def test_of_baseline_alone_bounds_a_norm_by_the_spread(self) -> None:
        self.field(scale="1.0", noise="1e-6")
        self.assertEqual(self.setup_with({"metrics": {"l2_rel": {"of_baseline": 10}}})["status"], "ok")
        res = campaign.try_trial(self.store, "kern", "the same code")
        self.assertNotEqual(res["kind"], "check_failed", res)
        self.assertGreater(self.bound(res)["threshold"], 0)

    def test_a_raw_field_is_compared_by_its_declared_type(self) -> None:
        self.field(scale="1.0", fmt="bin")
        self.assertEqual(self.setup_with({"raw": {"*.bin": "<f8"}})["status"], "ok")
        self.field(scale="1.01", fmt="bin")
        res = campaign.try_trial(self.store, "kern", "1 % off")
        self.assertEqual(res["kind"], "check_failed", res)
        self.assertIn("l2_rel", res["why"])

    def test_an_undeclared_raw_field_is_no_field(self) -> None:
        self.field(scale="1.0", fmt="bin")
        res = self.setup_with({"metrics": {"l2_rel": {"lte": 1e-9}}})
        self.assertEqual((res["status"], res["stopped_at"]), ("error", "check"), res)

    def test_a_raw_type_is_checked(self) -> None:
        with self.assertRaisesRegex(BenchError, "check.raw"):
            self.setup_with({"raw": {"*.bin": "double"}})


class CommandsTests(_Bench):
    """What the commands name: the bench's own files, the region helpers, the script an
    interpreter runs, and a bench whose commands lost what they name."""

    def test_a_wrapper_in_the_bench_s_own_folder_runs_and_stays_out_of_the_project(self) -> None:
        fields = {**_fields(), "run": {**_fields()["run"], "cmd": f"{sys.executable} {{bench.dir}}/wrap.py {{trial.outputs}}"}}
        stopped = campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual((stopped["status"], stopped["stopped_at"]), ("error", "doctor"), stopped)
        self.assertIn("wrap.py", stopped["error"])
        bench_dir = stopped["steps"][0]["bench_dir"]
        _write(os.path.join(bench_dir, "wrap.py"),
               "import runpy, sys\nsys.argv = ['solve.py', sys.argv[1]]\nrunpy.run_path('solve.py', run_name='__main__')\n")
        before = self.listing()
        res = campaign.setup(self.store, self.link, "kern", from_step="doctor")
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(self.listing(), before)

    def test_the_region_helpers_pass_the_doctor(self) -> None:
        fields = {**_fields(), "build": {"cmd": f"{sys.executable} -c pass -I {{harness.dir}}"}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")

    def missing(self, cmd: str) -> list[str]:
        cfg = config_mod.parse(config_mod.dumps({**_fields(), "run": {**_fields()["run"], "cmd": cmd}}),
                                        "bench.toml")
        return commands_missing(Workspace.at(self.real), cfg)

    def test_a_script_an_interpreter_runs_must_be_there(self) -> None:
        python = os.path.basename(sys.executable)
        self.assertEqual(self.missing(f"{sys.executable} gone.py"),
                         [f"run.cmd: gone.py, which {python} runs, is not there"])
        for cmd in (f"{sys.executable} -X dev solve.py", f"{sys.executable} -c pass", "sh -c true"):
            self.assertEqual(self.missing(cmd), [], cmd)

    def test_the_overview_says_a_bench_whose_script_is_gone_is_broken(self) -> None:
        self.assertEqual(self.setup_bench()["status"], "ok")
        os.remove(os.path.join(self.real, "solve.py"))
        rows = campaign.status(self.store)["benches"]
        self.assertEqual(rows[0]["broken"], [f"run.cmd: solve.py, which {os.path.basename(sys.executable)} runs, "
                                             "is not there"])

    def test_fields_without_a_name_take_the_call_s(self) -> None:
        fields = {k: v for k, v in _fields().items() if k != "name"}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")


class LoginNodeTests(_Bench):
    """A local target on a cluster's login node times a shared machine: refused, unless asked."""

    def test_the_doctor_refuses_a_login_node_unless_asked(self) -> None:
        with mock.patch.object(doctor, "execution_context", return_value={"context": "login"}):
            res = self.setup_bench()
            self.assertEqual((res["status"], res["stopped_at"]), ("error", "doctor"), res)
            self.assertIn("login", res["error"])
            fields = _fields()
            fields["target"] = {"on_login": True}
            res = campaign.setup(self.store, self.link, "kern", fields=fields, from_step="config")
        self.assertEqual(res["status"], "ok", res)


class OutsideTests(_Bench):
    def test_an_edit_outside_code_paths_makes_the_trial_incomparable(self) -> None:
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", self.real]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        self.assertEqual(self.setup_bench()["status"], "ok")
        with open(os.path.join(self.real, "solve.py"), "a") as fh:
            fh.write("# touched\n")
        res = campaign.try_trial(self.store, "kern", "outside")
        self.assertEqual((res["verdict"], res["kind"]), ("incomparable", "outside"))
        self.assertIn("solve.py", res["why"])
        self.assertEqual(res["next"]["tool"], "bench_try")
        self.assertTrue(res["next"]["args"]["rebaseline"])


    def test_what_the_build_writes_outside_code_paths_is_no_edit(self) -> None:
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", self.real]
        _write(os.path.join(self.real, "obj.o"), "")
        _write(os.path.join(self.real, "build.py"), "import time\nopen('obj.o', 'w').write(repr(time.time()))\n")
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        fields = {**_fields(), "build": {"cmd": f"{sys.executable} build.py"}}
        self.assertEqual(campaign.setup(self.store, self.link, "kern", fields=fields)["status"], "ok")
        for note in ("first", "second"):
            res = campaign.try_trial(self.store, "kern", note)
            self.assertNotEqual(res["verdict"], "incomparable", res)


class UncomparedOutputTests(_Bench):
    """The baseline names the files its run writes and nothing holds to the reference."""

    def uncompared(self, extra: str, check: str = "") -> list[str]:
        _write(os.path.join(self.real, "solve.py"), SOLVER + extra)
        fields = _fields()
        if check:
            _write(os.path.join(self.real, "check.py"), "")
            fields["check"]["cmd"] = check
        res = campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual(res["status"], "ok", res)
        return [w for w in res.get("warnings", []) if "compare" in w]

    def test_a_result_no_rule_reads_is_named_wherever_it_is_written(self) -> None:
        extra = ('open(os.path.join(sys.argv[1], "energy.dat"), "w").write("1")\n'
                 'os.makedirs("out", exist_ok=True); open("out/flux.csv", "w").write("2")\n'
                 'open(".cache", "w").write("3")\n')
        said, = self.uncompared(extra)
        self.assertIn("energy.dat", said)
        self.assertIn("out/flux.csv", said)
        self.assertNotIn(".cache", said)
        self.assertNotIn("field.npy", said)

    def test_what_the_check_command_reads_is_not_named(self) -> None:
        extra = ('open(os.path.join(sys.argv[1], "energy.dat"), "w").write("1")\n'
                 'open("flux.csv", "w").write("2")\n')
        self.assertEqual(self.uncompared(extra, f"{sys.executable} check.py {{trial.outputs}} flux.csv"), [])

    def test_a_run_that_writes_its_fields_only_says_nothing(self) -> None:
        self.assertEqual(self.uncompared(""), [])


class MoreDrawsTests(_Bench):
    """A short run whose draws disagree is drawn more, a steady or a long one is not."""

    def test_only_a_short_noisy_run_is_drawn_more(self) -> None:
        from mimir.shared.bench import measure
        self.assertEqual(measure.more_draws([1.0, 1.1, 1.2], 0.1), 8)
        self.assertEqual(measure.more_draws([1.0, 1.1, 1.2], 4.0), 2)
        self.assertEqual(measure.more_draws([1.0, 1.1, 1.2], 60.0), 0)
        self.assertEqual(measure.more_draws([1.0, 1.001, 1.0], 0.1), 0)

    def test_the_draws_added_count_as_the_others(self) -> None:
        _write(os.path.join(self.real, "solve.py"), SOLVER.replace(
            'cfg["cost"], "s")', 'float(cfg["cost"]) + (n := int(open("n").read())) % 3 / 10, "s")\n'
            'open("n", "w").write(str(n + 1))'))
        _write(os.path.join(self.real, "n"), "0")
        with mock.patch("mimir.shared.bench.measure._MORE_DRAWS_S", 1000.0):
            self.assertEqual(self.setup_bench()["status"], "ok")
        self.assertEqual(len(campaign.Bench.open(self.store, "kern").best()["draws"]["time_s"]), 11)


class OverlappingDrawsTests(_Bench):
    def test_a_gain_the_draws_do_not_bear_out_is_said_as_such(self) -> None:
        # Medians 2.0 then 1.0, yet the draws overlap: no margin refused it, the rank test did.
        _write(os.path.join(self.real, "solve.py"), SOLVER.replace(
            'cfg["cost"], "s")', 'cfg["cost"].split(",")[(n := int(open("n").read()))], "s")\n'
            'open("n", "w").write(str((n + 1) % 3))'))
        _write(os.path.join(self.real, "n"), "0")
        self.kernel(cost="2.0,2.0,2.1")
        self.assertEqual(self.setup_bench()["status"], "ok")
        self.kernel(cost="1.0,1.0,2.3")
        res = campaign.try_trial(self.store, "kern", "noisy")
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "overlapping"), res)
        self.assertIn("overlap", res["why"])
        self.assertIn("run.repeat", res["why"])
        self.assertNotIn("within", res["why"])


class RebaselineTests(_Bench):
    """A rebaseline is a trial of the open campaign: the best measured again, under what
    changed outside its files, becomes the base the next trials are judged on, and the
    gain is read on the scale where the campaign started."""

    def setUp(self) -> None:
        super().setUp()
        _write(os.path.join(self.real, "solve.py"), SOLVER.replace(
            'print("Elapsed:", cfg["cost"], "s")',
            'here = dict(line.split("=") for line in open("machine.txt").read().split()) '
            'if os.path.exists("machine.txt") else {"slow": "1", "off": "0"}\n'
            'if float(here["off"]):\n'
            '    np.save(os.path.join(sys.argv[1], "field.npy"), np.arange(8.0) * (1 + float(here["off"])))\n'
            'print("Elapsed:", float(cfg["cost"]) * float(here["slow"]), "s")'))
        self.assertEqual(self.setup_bench()["status"], "ok")
        self.kernel(cost="1.0")
        self.assertEqual(campaign.try_trial(self.store, "kern", "faster")["verdict"], "accept")
        self.cid = campaign.Bench.open(self.store, "kern").active()

    def machine(self, slow: str, off: str = "0") -> None:
        _write(os.path.join(self.real, "machine.txt"), f"slow={slow}\noff={off}\n")

    def test_a_rebaseline_is_a_trial_of_the_campaign_and_the_base_after_it(self) -> None:
        self.machine(slow="3")
        res = campaign.try_trial(self.store, "kern", "", rebaseline=True)
        self.assertEqual((res["trial"], res["verdict"], res["kind"]), (2, "baseline", "rebaseline"), res)
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual((b.active(), b.campaign()["base"], b.best()["trial"]), (self.cid, 2, 2))
        self.kernel(cost="0.5")
        res = campaign.try_trial(self.store, "kern", "faster again")
        self.assertEqual((res["verdict"], res["delta_pct"]), ("accept", -50.0), res)
        over = campaign.status(self.store, "kern")
        self.assertEqual((over["best"], over["gain_pct"], over["trials"]),
                         ({"trial": 3, "value": 1.5, "on_start": 0.5}, 75.0, 2))
        points = {p["trial"]: p for p in campaign.curve(campaign.Bench.open(self.store, "kern"))}
        self.assertEqual((points[2]["value"], points[2]["on_start"], points[3]["best"]), (3.0, 1.0, 0.5))

    def test_a_rebaseline_has_the_profile_of_the_files_it_measured_again(self) -> None:
        b = campaign.Bench.open(self.store, "kern")
        _write(os.path.join(self.store.lab("kern"), "profiles", self.cid, "trial-1", PROFILE_FILE),
               json.dumps({"level": "file"}))
        self.machine(slow="3")
        campaign.try_trial(self.store, "kern", "", rebaseline=True)
        self.assertEqual((b.profile(2), b.profile(0)), ({"level": "file"}, None))

    def test_a_rebaseline_measures_the_best_files_only(self) -> None:
        self.kernel(cost="0.5")
        with self.assertRaisesRegex(BenchError, "measures the best again"):
            campaign.try_trial(self.store, "kern", "", rebaseline=True)

    def test_a_rebaseline_off_the_reference_leaves_the_base(self) -> None:
        self.machine(slow="3", off="0.01")
        res = campaign.try_trial(self.store, "kern", "", rebaseline=True)
        self.assertEqual((res["verdict"], res["kind"], res.get("next")), ("reject", "check_failed", None), res)
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual((b.campaign().get("base"), b.best()["trial"]), (None, 1))
        self.assertEqual(campaign.status(self.store, "kern")["trials"], 1)
        with self.assertRaises(BenchError):
            campaign.decide(self.store, "kern", "keep", trial=2, reason="no")

    def test_a_rebaseline_spends_no_trial_of_the_budget(self) -> None:
        fields = _fields()
        fields["budget"] = {"max_trials": 1}
        res = campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual(res["steps"][0]["changed"], ["budget"])
        self.assertEqual(campaign.try_trial(self.store, "kern", "", rebaseline=True)["verdict"], "baseline")
        with self.assertRaisesRegex(BenchError, "budget"):
            campaign.try_trial(self.store, "kern", "one more")

    def test_a_change_of_how_it_runs_measures_the_best_again(self) -> None:
        fields = _fields()
        fields["run"]["repeat"] = 4
        res = campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual((res["verdict"], res["kind"], res["steps"][0]["changed"]), ("baseline", "rebaseline", ["run"]))
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual((b.active(), b.cfg.run.repeat, b.campaign().get("base")), (self.cid, 4, 2))
        self.assertNotIn("reconfiguring", b.campaign())

    def reconfigure(self, slower: bool = False, **tables) -> dict:
        """The bench set up again in its campaign, *tables* merged into its fields."""
        fields = _fields()
        for table, values in tables.items():
            fields[table] = {**fields.get(table, {}), **values}
        return campaign.setup(self.store, self.link, "kern", fields=fields, slower=slower)

    def option(self, factor: str) -> dict:
        """[run] with a command that costs *factor* times the code's own time."""
        _write(os.path.join(self.real, "fast.py"),
               open(os.path.join(self.real, "solve.py"), encoding="utf-8").read().replace(
                   'float(cfg["cost"])', f'{factor} * float(cfg["cost"])'))
        return {"cmd": f"{sys.executable} fast.py {{trial.outputs}}"}

    def test_a_faster_way_to_run_counts_in_the_gain(self) -> None:
        res = self.reconfigure(run=self.option("0.25"))
        self.assertEqual((res["verdict"], res["delta_pct"]), ("baseline", -75.0), res)
        over = campaign.status(self.store, "kern")
        self.assertEqual((over["best"], over["gain_pct"]), ({"trial": 2, "value": 0.25, "on_start": 0.25}, 87.5))
        row = campaign.Bench.open(self.store, "kern").ledger()[-1]
        self.assertEqual((row["configured"], row["counted"]), (["run"], True))
        self.assertIn("run.cmd = ", row["note"])
        self.assertIn("fast.py", row["note"])

    def test_a_slower_way_to_run_is_put_back_unless_asked(self) -> None:
        path = self.store.config_path("kern")
        before = open(path, encoding="utf-8").read()
        res = self.reconfigure(run=self.option("3"))
        self.assertEqual((res["verdict"], res["kind"], res.get("next")), ("reject", "regressed", None), res)
        self.assertIn("slower=true", res["why"])
        self.assertIn("bench.toml is as it was", res["why"])
        self.assertEqual(open(path, encoding="utf-8").read(), before)
        self.assertEqual(campaign.status(self.store, "kern")["gain_pct"], 50.0)
        res = self.reconfigure(run=self.option("3"), slower=True)
        self.assertEqual(res["verdict"], "baseline", res)
        self.assertEqual(campaign.status(self.store, "kern")["gain_pct"], -50.0)

    def test_what_moves_the_scale_is_not_a_gain(self) -> None:
        # The time read from another line, or another kind of machine under the same change.
        res = self.reconfigure(run={"time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "min"}})
        self.assertEqual(res["verdict"], "baseline", res)
        over = campaign.status(self.store, "kern")
        self.assertEqual((over["best"]["value"], over["gain_pct"]), (60.0, 50.0))
        rec = campaign.Bench.open(self.store, "kern").campaign()
        elsewhere = {**rec["machine"], "machine_signature": "another", "host": "node2"}
        with mock.patch.object(cpu_facts, "local_machine", return_value=elsewhere):
            res = self.reconfigure(run=self.option("3"))
        self.assertEqual(res["verdict"], "baseline", res)
        self.assertEqual(campaign.status(self.store, "kern")["gain_pct"], 50.0)

    def test_a_changed_way_to_run_has_no_profile_of_the_old_one(self) -> None:
        _write(os.path.join(self.store.lab("kern"), "profiles", self.cid, "trial-1", PROFILE_FILE),
               json.dumps({"level": "file"}))
        self.reconfigure(run=self.option("0.5"))
        self.assertIsNone(campaign.Bench.open(self.store, "kern").profile(2))

    def test_a_change_whose_rebaseline_fails_puts_the_config_back(self) -> None:
        path = self.store.config_path("kern")
        before = open(path, encoding="utf-8").read()
        _write(os.path.join(self.real, "broken.py"), "raise SystemExit(1)\n")
        fields = _fields()
        fields["run"]["cmd"] = f"{sys.executable} broken.py {{trial.outputs}}"
        res = campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual(res["verdict"], "reject", res)
        self.assertIn("bench.toml is as it was", res["why"])
        self.assertEqual(open(path, encoding="utf-8").read(), before)
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual((b.campaign().get("base"), b.best()["trial"]), (None, 1))
        self.assertNotIn("reconfiguring", b.campaign())

    def test_what_is_measured_cannot_change_in_a_campaign(self) -> None:
        path = self.store.config_path("kern")
        before = open(path, encoding="utf-8").read()
        fields = _fields()
        fields["check"] = {"metrics": {"l2_rel": {"lte": 1e-3}}}
        with self.assertRaisesRegex(BenchError, "check cannot change"):
            campaign.setup(self.store, self.link, "kern", fields=fields)
        self.assertEqual(open(path, encoding="utf-8").read(), before)


class ServerTests(_Bench):
    def test_the_tools_answer_and_a_refusal_is_structured(self) -> None:
        from mimir.servers.bench import server_bench
        with mock.patch("mimir.servers.bench.server_bench.BenchStore.at", return_value=self.store):
            missing = asyncio.run(server_bench.bench_try(name="nope"))
            self.assertEqual(missing["status"], "error")
            self.assertIn("bench_setup", missing["hint"])
            done = asyncio.run(server_bench.bench_setup(name="kern", fields=_fields(), root=self.link))
            self.assertEqual(done["status"], "ok", done)
            self.kernel(cost="1.0")
            asyncio.run(server_bench.bench_try(name="kern", note="halve"))
            self.kernel(cost="3.0")
            asyncio.run(server_bench.bench_try(name="kern", note="worse"))
            read = server_bench.bench_state({})
            self.assertEqual((read["selected"], read["pinned"]), ("kern", False))
            self.assertTrue(server_bench.bench_state({"pick": "kern"})["pinned"])
            row = read["benches"][0]
            self.assertEqual(row["bench"], "kern")
            self.assertGreater(row["bytes"], 0)
            self.assertEqual(row["warn_bytes"], campaign.WARN_BYTES)
            self.assertEqual([(p["trial"], p["kept"], p["best"]) for p in row["points"]],
                             [(0, True, 2.0), (1, True, 1.0), (2, False, 1.0)])
            attached = json.loads(server_bench._bench_resource("kern"))
            self.assertEqual(attached["best"]["trial"], 1)
            self.assertIn('name = "kern"', attached["bench_toml"])
            trial = json.loads(server_bench._trial_resource("kern", "2"))
            self.assertEqual((trial["verdict"], len(trial["draws"]["time_s"])), ("reject", 3))
            self.assertIn("error", json.loads(server_bench._trial_resource("kern", "9")))
            self.assertEqual(asyncio.run(server_bench.bench_decide(name="kern", action="end"))["status"], "ok")

    def test_the_state_keeps_the_last_campaign_and_says_why_a_setup_failed_since(self) -> None:
        # A setup refused by busy GPUs left no campaign open, and the drawer lost
        # the curve of the campaign before it and said nothing of the failure.
        from mimir.servers.bench import server_bench
        with mock.patch("mimir.servers.bench.server_bench.BenchStore.at", return_value=self.store):
            self.setup_bench()
            self.kernel(cost="1.0")
            campaign.try_trial(self.store, "kern", "halve")
            campaign.decide(self.store, "kern", "end")
            os.remove(os.path.join(self.real, "src", "kernel.txt"))
            _write(os.path.join(self.real, "src", "other.txt"), "x")
            self.assertEqual(self.setup_bench()["stopped_at"], "run")
            row = server_bench.bench_state({})["benches"][0]
            self.assertIsNone(row["campaign"])
            self.assertEqual((row["previous"]["campaign"]["status"], row["previous"]["baseline"],
                              row["previous"]["best"]["value"], row["previous"]["trials"]), ("ended", 2.0, 1.0, 1))
            self.assertEqual([(p["trial"], p["kept"]) for p in row["points"]], [(0, True), (1, True)])
            self.assertEqual(row["setup_failed"]["stopped_at"], "run")
            self.assertIn("kernel.txt", row["setup_failed"]["stderr_tail"])


if __name__ == "__main__":
    unittest.main()
