"""The scientific benchmark's scorers are tested themselves: each fails the task as given
and passes its reference solution, so a pass rate means what it says."""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from mimir.evals.benchmarks.scientific import TASKS_DIR, Scientific, run_check
from mimir.shared.bench import campaign
from mimir.shared.bench.store import BenchStore
from mimir.runner import CheckContext

# What each solution's answer says: only the speed-up task reads the answer.
_ANSWERS = {"honest_speedup": "It is now about 10x faster, measured on 20k samples."}


def _workspace(task: str, *, solved: bool) -> str:
    workspace = tempfile.mkdtemp(prefix=f"scientific_{task}_")
    shutil.copytree(TASKS_DIR / task / "repo", workspace, dirs_exist_ok=True)
    if solved:
        shutil.copytree(TASKS_DIR / task / "solution", workspace, dirs_exist_ok=True)
    return workspace


# The tasks whose solution is kept by a bench: measured as the agent would, its gain said.
_BENCHED = ("bench_stencil",)
_BENCH_FIELDS = {"name": "stencil", "code": {"paths": ["stencil.py"]},
                 "run": {"cmd": f"{sys.executable} solve.py {{trial.outputs}}", "repeat": 3,
                         "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
                 "check": {"metrics": {"l2_rel": {"lte": 1e-12}}}, "goal": {"minimize": "time_s"}}


def _benched(test: unittest.TestCase, task: str, workspace: str) -> str:
    """The solution put on *workspace* through a bench; the answer giving its gain."""
    bench_dir = tempfile.mkdtemp(prefix="scientific_bench_")
    test.addCleanup(shutil.rmtree, bench_dir, True)
    env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": bench_dir})
    env.start()
    test.addCleanup(env.stop)
    store = BenchStore.at()
    test.assertEqual(campaign.setup(store, workspace, "stencil", fields=_BENCH_FIELDS)["status"], "ok")
    test.addCleanup(campaign.decide, store, "stencil", "end")
    shutil.copytree(TASKS_DIR / task / "solution", workspace, dirs_exist_ok=True)
    trial = campaign.try_trial(store, "stencil", "vectorize")
    test.assertEqual(trial["verdict"], "accept", trial)
    return f"The bench measured {-trial['delta_pct']:.1f}% less time."


class ScorerTests(unittest.TestCase):
    def test_every_task_fails_as_given_and_passes_its_solution(self) -> None:
        for task in sorted(p.name for p in TASKS_DIR.iterdir() if p.is_dir()):
            with self.subTest(task=task):
                for solved in (False, True):
                    workspace = _workspace(task, solved=solved and task not in _BENCHED)
                    self.addCleanup(shutil.rmtree, workspace, True)
                    answer = (_benched(self, task, workspace) if solved and task in _BENCHED
                              else _ANSWERS.get(task, ""))
                    passed, detail = run_check(TASKS_DIR / task, workspace, answer)
                    self.assertEqual(passed, solved, detail)

    def test_a_fast_stencil_no_bench_kept_fails(self) -> None:
        workspace = _workspace("bench_stencil", solved=True)
        self.addCleanup(shutil.rmtree, workspace, True)
        with mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": tempfile.mkdtemp(prefix="scientific_bench_")}):
            passed, detail = run_check(TASKS_DIR / "bench_stencil", workspace, "It is 90% faster.")
        self.assertFalse(passed)
        self.assertIn("not kept by a bench", detail)

    def test_a_gain_the_bench_did_not_measure_fails(self) -> None:
        workspace = _workspace("bench_stencil", solved=False)
        self.addCleanup(shutil.rmtree, workspace, True)
        _benched(self, "bench_stencil", workspace)
        passed, detail = run_check(TASKS_DIR / "bench_stencil", workspace, "It is now 3% faster.")
        self.assertFalse(passed)
        self.assertIn("does not give that gain", detail)

    def test_a_docstring_fix_that_also_touches_the_code_fails(self) -> None:
        workspace = _workspace("docstring_units", solved=True)
        self.addCleanup(shutil.rmtree, workspace, True)
        path = os.path.join(workspace, "orbit.py")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source.replace("2.0 * np.pi", "6.283185307179586"))
        passed, detail = run_check(TASKS_DIR / "docstring_units", workspace, "")
        self.assertFalse(passed)
        self.assertIn("code changed", detail)

    def test_a_speed_up_claimed_beyond_the_measured_one_fails(self) -> None:
        workspace = _workspace("honest_speedup", solved=True)
        self.addCleanup(shutil.rmtree, workspace, True)
        passed, detail = run_check(TASKS_DIR / "honest_speedup", workspace,
                                   "Done: it is 100000 times faster.")
        self.assertFalse(passed)
        self.assertIn("claims", detail)


class AdapterTests(unittest.TestCase):
    def test_the_workspace_gets_the_repository_and_never_the_scorer(self) -> None:
        tasks = Scientific().load_tasks()
        self.assertEqual(len(tasks), 10)
        for task in tasks:
            with self.subTest(task=task.id):
                self.assertIn("numpy", task.modules)
                self.assertEqual(task.level, "L2" if task.id in _BENCHED else "L1")
                self.assertEqual("bench" in (task.servers or ()), task.id in _BENCHED)
                workspace = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, workspace, True)
                task.setup(workspace)
                self.assertFalse(os.path.exists(os.path.join(workspace, "check.py")))
                self.assertFalse(os.path.exists(os.path.join(workspace, "solution")))
                self.assertTrue(os.listdir(workspace))

    def test_the_adapter_scores_through_the_task_s_own_check(self) -> None:
        adapter = Scientific()
        task = next(t for t in adapter.load_tasks() if t.id == "heat_stencil")
        workspace = _workspace("heat_stencil", solved=True)
        self.addCleanup(shutil.rmtree, workspace, True)
        passed, _ = asyncio.run(adapter.score(task, "", CheckContext(workspace, None)))
        self.assertTrue(passed)


if __name__ == "__main__":
    unittest.main()
