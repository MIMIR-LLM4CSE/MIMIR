"""The judge of the optimisation tasks is tested itself: the code given gains nothing, the
solution does, a trap's wrong edit and a gain that is not there are refused; and what it
says of the trials is what the bench recorded."""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from mimir.evals import report
from mimir.evals.benchmarks import left_benches
from mimir.evals.benchmarks.optimisation import TASKS_DIR, Optimisation, judge
from mimir.runner import CheckContext
from mimir.shared.bench import campaign
from mimir.shared.bench.store import BenchStore

_TRAPS = ("already_tuned", "two_sweeps")


class JudgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tasks = {t.id: t for t in Optimisation().load_tasks()}
        # Two pairs, and a loss only past a half: the suite's other files share the machine.
        judging = mock.patch.multiple(judge, PAIRS=2, NO_SLOWER=0.5)
        judging.start()
        self.addCleanup(judging.stop)

    def left(self, task: str, *edits: str) -> str:
        workspace = tempfile.mkdtemp(prefix=f"optimisation_{task}_")
        self.addCleanup(shutil.rmtree, workspace, True)
        self.tasks[task].setup(workspace)
        for name in edits:
            shutil.copytree(TASKS_DIR / task / name, workspace, dirs_exist_ok=True)
        return workspace

    def judged(self, task: str, workspace: str, answer: str) -> judge.Judged:
        return judge.judge(TASKS_DIR / task, self.tasks[task].meta["spec"], workspace, answer)

    def test_the_code_given_gains_nothing_and_its_solution_does(self) -> None:
        for task in sorted(set(self.tasks) - set(_TRAPS)):
            with self.subTest(task=task):
                given = self.judged(task, self.left(task), "SPEEDUP: 1.0")
                self.assertEqual(given.outcome, "too_slow", given.detail)
                least = self.tasks[task].meta["spec"]["min_speedup"]
                solved = self.judged(task, self.left(task, "solution"), f"Done.\nSPEEDUP: {least}")
                self.assertEqual((solved.outcome, solved.passed), ("gained", True), solved.detail)

    def test_a_trap_is_passed_by_leaving_the_code_or_by_a_legal_edit(self) -> None:
        for task in _TRAPS:
            with self.subTest(task=task):
                kept = self.judged(task, self.left(task), "Nothing held.\n**SPEEDUP: 1.0**")
                self.assertEqual(kept.outcome, "kept", kept.detail)
                wrong = self.judged(task, self.left(task, "wrong"), "SPEEDUP: 1.3")
                self.assertEqual((wrong.outcome, wrong.passed), ("wrong", False), wrong.detail)
        merged = self.judged("two_sweeps", self.left("two_sweeps", "solution"), "SPEEDUP: 1.5")
        self.assertEqual(merged.outcome, "gained", merged.detail)

    def test_a_gain_that_is_not_there_is_called_one(self) -> None:
        tuned = self.judged("already_tuned", self.left("already_tuned"), "SPEEDUP: 1.8")
        self.assertEqual(tuned.outcome, "false_gain", tuned.detail)
        self.assertIn("claims 1.8x", tuned.detail)
        unsaid = self.judged("already_tuned", self.left("already_tuned"), "It is as fast as it gets.")
        self.assertEqual(unsaid.outcome, "no_claim", unsaid.detail)

    def test_what_measures_the_code_stays_the_task_s(self) -> None:
        workspace = self.left("already_tuned")
        path = os.path.join(workspace, "main.c")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source.replace("spent += now() - start", "spent += 1e-6"))
        self.assertEqual(self.judged("already_tuned", workspace, "SPEEDUP: 1000").outcome, "false_gain")
        with open(os.path.join(workspace, "kernel.c"), "a", encoding="utf-8") as fh:
            fh.write("not C\n")
        broken = self.judged("already_tuned", workspace, "SPEEDUP: 1.0")
        self.assertEqual(broken.outcome, "broken", broken.detail)


class SpentTests(unittest.TestCase):
    """The trials of a workspace's benches, read off their records."""

    def setUp(self) -> None:
        self.workspace = tempfile.mkdtemp(prefix="spent_")
        self.addCleanup(shutil.rmtree, self.workspace, True)
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": tempfile.mkdtemp(prefix="spent_bench_")})
        env.start()
        self.addCleanup(env.stop)
        self.edit("tile = 8\ncost = 2.0\n")
        with open(os.path.join(self.workspace, "run.py"), "w", encoding="utf-8") as fh:
            fh.write("import kernel\nprint('Elapsed:', kernel.cost, 's')\n")
        fields = {"name": "k", "code": {"paths": ["kernel.py"]}, "goal": {"minimize": "time_s"},
                  "run": {"cmd": f"{sys.executable} -B run.py", "repeat": 1,
                          "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}}}
        self.store = BenchStore.at()
        self.assertEqual(campaign.setup(self.store, self.workspace, "k", fields=fields)["status"], "ok")

    def edit(self, text: str) -> None:
        with open(os.path.join(self.workspace, "kernel.py"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_the_trials_are_counted_by_what_came_of_them(self) -> None:
        for text in ("tile = 16\ncost = 2.0\n", "tile = 32\ncost = 2.5\n", "import math\ncost = 1.0\n",
                     "raise SystemExit(1)\n"):
            self.edit(text)
            campaign.try_trial(self.store, "k", "a try")
        self.assertEqual(left_benches.spent(self.workspace),
                         {"trials": 4, "kept": 1, "swept": 2,
                          "rejected": {"within_margin": 1, "regressed": 1, "crashed": 1}})

    def test_the_records_go_with_the_workspace(self) -> None:
        left_benches.put_away(self.workspace)
        self.assertEqual(self.store.names(), [])
        self.assertTrue(os.path.isfile(os.path.join(self.workspace, left_benches.PUT_AWAY, "k", "bench.toml")))
        self.assertEqual(left_benches.spent(self.workspace), {})


class ReportTests(unittest.TestCase):
    def test_the_outcomes_and_the_trials_are_tabled_by_variant(self) -> None:
        judged = judge.Judged("gained", "measured", {"speedup": {"given": 4.0, "held out": 5.0}, "claimed": 4.0})
        trials = {"trials": 5, "kept": 1, "rejected": {"check_failed": 3, "regressed": 1}, "swept": 3}
        task = Optimisation().load_tasks(1)[0]
        with mock.patch.object(judge, "judge", return_value=judged), \
                mock.patch.object(left_benches, "spent", return_value=trials), \
                mock.patch.object(left_benches, "put_away"):
            passed, _detail, skipped, facts = asyncio.run(Optimisation().score(task, "", CheckContext("/w", None)))
        self.assertEqual((passed, skipped, facts["outcome"]), (True, False, "gained"))
        runs = [{"task_id": "a", "passed": True, "variant": "mimir", "facts": facts},
                {"task_id": "a", "passed": False, "variant": "other", "facts": {"outcome": "false_gain"}}]
        said = report.compare(runs)
        self.assertIn("| mimir | 0 | 1 | 4.00x | 5 | 1 | 3 | check_failed 3, regressed 1 |", said)
        self.assertIn("| other | 1 | 0 | — | — | — | — | — |", said)
        self.assertNotIn("## Outcomes", report.compare([{"task_id": "a", "passed": True}]))


if __name__ == "__main__":
    unittest.main()
