"""What a campaign keeps and how it reads back: the trial running here and its stop, what each
trial cost, a closed campaign's trials, their efficiency, and the bound a goal names."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from mimir.servers.bench import server_bench
from mimir.shared import exec_seals, state
from mimir.shared.bench import campaign, proc_run
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore
from mimir.shared.paths.state import workspace_id

# Runs as long as kernel.txt says (sleep) and prints the time it says (cost).
SOLVER = """\
import subprocess, sys, time
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
if float(cfg["sleep"]):
    open("started", "w").close()
    subprocess.run(["sleep", cfg["sleep"]])
print("Elapsed:", cfg["cost"], "s")
"""


class _Bench(unittest.TestCase):
    def setUp(self) -> None:
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.real = os.path.join(tmp, "real")
        os.makedirs(os.path.join(self.real, "src"))
        with open(os.path.join(self.real, "solve.py"), "w") as fh:
            fh.write(SOLVER)
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(tmp, "benches"), "MIMIR_SESSION_ID": "s-1",
                                           "MIMIR_MEASURE_LOCK_DIR": os.path.join(tmp, "queue")})
        env.start()
        self.addCleanup(env.stop)
        self.kernel(2.0)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{workspace_id(self.real)}-k")

    def kernel(self, cost: float, sleep: float = 0) -> None:
        with open(os.path.join(self.real, "src", "kernel.txt"), "w") as fh:
            fh.write(f"cost={cost}\nsleep={sleep}\n")

    def fields(self, **goal) -> dict:
        return {"name": "k", "code": {"paths": ["src/"]},
                "run": {"cmd": f"{sys.executable} solve.py", "repeat": 1, "time": {"regex": r"Elapsed:\s+([0-9.]+)"}},
                "goal": {"minimize": "time_s", **goal}}

    def open(self, **goal) -> campaign.Bench:
        opened = campaign.setup(self.store, self.real, "k", fields=self.fields(**goal))
        self.assertEqual(opened["status"], "ok", opened)
        return campaign.Bench.open(self.store, "k")

    def in_the_background(self, fn, *args) -> tuple[threading.Thread, list]:
        """*fn* under way in a thread, its solver started, and where its answer goes."""
        out: list = []

        def run() -> None:
            try:
                out.append(fn(*args))
            except BenchError as exc:
                out.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        until = time.monotonic() + 30
        while not os.path.exists(os.path.join(self.real, "started")) and time.monotonic() < until:
            time.sleep(0.02)
        self.addCleanup(thread.join, 10)
        return thread, out


class RunningTests(_Bench):
    def test_the_trial_running_here_shows_and_stops(self) -> None:
        self.open()
        self.kernel(1.0, sleep=60)
        thread, out = self.in_the_background(campaign.try_trial, self.store, "k", "long one")
        shown = campaign.status(self.store, "k")
        self.assertEqual((shown["running"], shown["doing"], shown["running_note"]), (1, "trial", "long one"))
        self.assertEqual(campaign.status(self.store, "k", "trial")["state"], "running")
        for refused in (lambda: campaign.try_trial(self.store, "k", "another"),
                        lambda: campaign.decide(self.store, "k", "revert"),
                        lambda: campaign.decide(self.store, "k", "end")):
            with self.assertRaisesRegex(BenchError, "trial 1 of k is still running"):
                refused()
        self.assertEqual(campaign.decide(self.store, "k", "stop")["stopped"], 1)
        thread.join(10)
        self.assertEqual((out[0]["verdict"], out[0]["kind"]), ("reject", "stopped"), out)
        self.assertIsNone(campaign.status(self.store, "k")["running"])
        self.kernel(1.0)
        self.assertEqual(campaign.try_trial(self.store, "k", "short")["verdict"], "accept")

    def test_a_baseline_running_here_stops(self) -> None:
        self.kernel(2.0, sleep=60)
        thread, out = self.in_the_background(lambda: campaign.setup(self.store, self.real, "k", fields=self.fields()))
        campaign.decide(self.store, "k", "stop")
        thread.join(10)
        self.assertEqual((out[0]["status"], out[0]["stopped_at"]), ("error", "run"), out)
        self.assertEqual(campaign.Bench.open(self.store, "k").active(), "")

    def test_a_trial_whose_process_was_killed_leaves_its_number(self) -> None:
        b = self.open()
        os.makedirs(b.trial_dir(1))
        gone = {"trial": 1, "what": "trial", "since": "", "pid": 2**22 + 1, "host": os.uname().nodename}
        with open(os.path.join(b.campaign_dir(), "running.json"), "w") as fh:
            fh.write(json.dumps(gone))
        self.assertIsNone(campaign.status(self.store, "k")["running"])
        self.assertEqual(campaign.try_trial(self.store, "k", "next")["trial"], 2)

    def test_stopping_reaches_a_process_in_a_group_of_its_own(self) -> None:
        pids: list[int] = []
        done: list = []
        with tempfile.TemporaryDirectory() as tmp:
            def run() -> None:
                with proc_run.told(lambda pid: pids.append(pid) if pid else None):
                    done.append(proc_run.run(["bash", "-c", f"timeout 60 sleep 60; touch {tmp}/after"]))
            thread = threading.Thread(target=run)
            thread.start()
            while not pids or len(proc_run.SessionMemory(pids[0]).pids()) < 3:
                time.sleep(0.02)
            proc_run.stop_session(pids[0])
            thread.join(10)
            self.assertTrue(done and done[0].returncode)
            self.assertEqual((proc_run.SessionMemory(pids[0]).pids(), os.listdir(tmp)), ([], []))

    def test_the_server_announces_a_measure_under_way(self) -> None:
        with (mock.patch.object(server_bench, "_UNDER_WAY_S", 0.01), mock.patch.object(state, "changed") as told):
            asyncio.run(server_bench._measured(lambda: time.sleep(0.2) or {"status": "ok"}))
            self.assertEqual(told.call_count, 1)
            asyncio.run(server_bench._measured(lambda: {"status": "ok"}))


class ReadingTests(_Bench):
    def test_a_row_says_what_its_trial_cost_and_what_was_expected(self) -> None:
        b = self.open()
        self.kernel(1.8)
        tried = campaign.try_trial(self.store, "k", "guess", expects=30.0)
        self.assertEqual((tried["gain_pct"], tried["expected_pct"]), (10.0, 30.0), tried)
        row = b.ledger()[1]
        self.assertEqual((row["session"], row["expects"]), ("s-1", 30.0))
        self.assertGreater(row["run_s"], 0)
        self.assertLessEqual(row["started"], row["at"])

    def test_a_closed_campaign_reads_back(self) -> None:
        b = self.open()
        self.kernel(1.0)
        campaign.try_trial(self.store, "k", "one")
        self.kernel(0.5)
        campaign.try_trial(self.store, "k", "two")
        campaign.decide(self.store, "k", "end", check=False)
        first = b.last()
        self.kernel(3.0)
        campaign.setup(self.store, self.real, "k", from_step="build")
        listed = campaign.status(self.store, "k", "campaigns")
        self.assertEqual([(c["campaign"], c["trials"]) for c in listed["campaigns"]], [(b.active(), 0), (first, 2)])
        self.assertEqual(len(campaign.status(self.store, "k", "trials", campaign_id=first)["trials"]), 3)
        self.assertEqual(campaign.status(self.store, "k", "metrics", campaign_id=first)["values"]["time_s"], 0.5)
        self.assertIn("default.0.log", str(campaign.status(self.store, "k", "log", trial=1, campaign_id=first)["logs"]))
        against_best = campaign.status(self.store, "k", "diff", trial=2, campaign_id=first)
        self.assertEqual(against_best["against"], 1)
        whole = campaign.status(self.store, "k", "diff", trial=2, campaign_id=first, against=0)
        self.assertIn("-cost=2.0", whole["diff"])
        self.assertIn("+cost=0.5", whole["diff"])
        with self.assertRaises(BenchError):
            campaign.status(self.store, "k", "trials", campaign_id="20200101T000000Z")

    def test_the_efficiency_counts_what_each_kept_gain_cost(self) -> None:
        b = self.open()
        for cost in (1.0, 4.0, 0.5):
            self.kernel(cost)
            campaign.try_trial(self.store, "k", f"cost {cost}")
            if cost == 4.0:
                campaign.decide(self.store, "k", "revert")
        # A row written before rows held their cost.
        rows = b.ledger()
        for key in ("started", "run_s", "build_s", "session"):
            rows[1].pop(key, None)
        b.write_ledger(rows)
        found = campaign.status(self.store, "k", "efficiency")
        self.assertEqual((found["trials"], found["kept"], found["timed"], found["gain_pct"]), (3, 2, 2, 75.0), found)
        self.assertAlmostEqual(found["per_kept_gain"]["run_s"], found["spent"]["run_s"] / 2, places=2)

    def test_the_bound_says_what_is_left_and_may_change_in_a_campaign(self) -> None:
        self.open(bound=0.5)
        self.assertEqual(campaign.status(self.store, "k")["left_pct"], 75.0)
        changed = campaign.setup(self.store, self.real, "k", fields=self.fields(bound=1.0))
        self.assertIn("nothing to measure", changed["why"])
        self.assertEqual(campaign.status(self.store, "k")["left_pct"], 50.0)
        with self.assertRaises(BenchError):
            campaign.setup(self.store, self.real, "k", fields=self.fields(bound=-1))


if __name__ == "__main__":
    unittest.main()
