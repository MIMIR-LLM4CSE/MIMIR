"""The best checked once more as its campaign ends: the cases kept for the end, other thread
counts, a build with memory checks, the gain measured again; and a known answer beside the start's."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from mimir.shared import exec_seals
from mimir.shared.bench import campaign, config
from mimir.shared.bench.campaign import final
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore
from mimir.shared.paths.state import workspace_id

# The field is i²; each KERNEL below is a version of the loop, and COST the time it prints.
SOLVER = """\
#include <omp.h>
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
  int n = atoi(argv[1]);
  double *x = malloc(n * sizeof(double));
  KERNEL
  char path[4096];
  snprintf(path, sizeof path, "%s/field.bin", argv[2]);
  FILE *f = fopen(path, "wb");
  fwrite(x, sizeof(double), n, f);
  fclose(f);
  printf("Elapsed: %f s\\n", COST);
  return 0;
}
"""
LOOP = "for (int i = 0; i < n; i++) x[i] = (double)i * i;"
PARALLEL = "\n#pragma omp parallel for\n" + LOOP


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


@unittest.skipUnless(shutil.which("gcc") and shutil.which("make"), "needs gcc and make")
class FinalTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.real = os.path.join(tmp, "real")
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(tmp, "benches"),
                                           "MIMIR_MEASURE_LOCK_DIR": os.path.join(tmp, "queue"), "OMP_NUM_THREADS": "4"})
        env.start()
        self.addCleanup(env.stop)
        _write(os.path.join(self.real, "Makefile"),
               "solver: src/solver.c\n\tgcc -fopenmp -O1 -w -o solver src/solver.c\n")
        self.code(LOOP, 2.0)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{workspace_id(self.real)}-k")

    def code(self, kernel: str, cost: float) -> None:
        _write(os.path.join(self.real, "src", "solver.c"), SOLVER.replace("KERNEL", kernel).replace("COST", str(cost)))

    def fields(self, **check) -> dict:
        return {"name": "k", "code": {"paths": ["src/"]}, "build": {"cmd": "make"},
                "run": {"cmd": "./solver {case.n} {trial.outputs}", "repeat": 3,
                        "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
                "cases": [{"name": "small", "n": 64}, {"name": "large", "n": 1000, "final": True}],
                "check": {"raw": {"*.bin": "<f8"}, **check}, "goal": {"minimize": "time_s"}}

    def end(self, kernel: str, cost: float) -> dict:
        """The campaign closed with *kernel* its best, its checks by name."""
        opened = campaign.setup(self.store, self.real, "k", fields=self.fields())
        self.assertEqual(opened["status"], "ok", opened)
        self.code(kernel, cost)
        tried = campaign.try_trial(self.store, "k", "edit")
        self.assertEqual(tried["verdict"], "accept", tried)
        self.ended = campaign.decide(self.store, "k", "end")
        self.assertEqual(self.ended["status"], "ok", self.ended)
        self.assertEqual(campaign.Bench.open(self.store, "k").active(), "")
        return {row["check"]: row for row in self.ended["final"]["checks"]}

    def test_a_best_right_everywhere_passes_and_its_gain_is_measured_again(self) -> None:
        rows = self.end(PARALLEL, 1.8)
        self.assertEqual({name: row["status"] for name, row in rows.items()},
                         {"case large": "ok", "2 threads": "ok", "1 threads": "ok", "memory": "ok", "gain": "ok"}, rows)
        self.assertEqual(self.ended["final"]["gain_pct"], 10.0)
        self.assertFalse(self.ended.get("warnings"))
        with open(os.path.join(self.real, "src", "solver.c")) as fh:
            self.assertIn("omp parallel", fh.read())
        b = campaign.Bench.open(self.store, "k")
        self.assertEqual(sorted(n for n in os.listdir(final.directory(b, b.last()))
                                if os.path.isdir(os.path.join(final.directory(b, b.last()), n))), ["logs", "results"])

    def test_an_answer_wrong_at_another_size_is_found(self) -> None:
        rows = self.end(LOOP + " if (n > 100) x[n / 2] += 1;", 1.0)
        self.assertEqual((rows["case large"]["status"], rows["memory"]["status"]), ("failed", "ok"), rows)
        self.assertIn("l2_rel", rows["case large"]["why"])
        self.assertEqual(rows["gain"]["status"], "not run")
        self.assertIn("case large", str(self.ended["warnings"]))

    def test_an_answer_that_holds_for_one_thread_count_is_found(self) -> None:
        rows = self.end(PARALLEL + "\nif (omp_get_max_threads() % 4) x[3] = 0;", 1.0)
        self.assertEqual((rows["2 threads"]["status"], rows["1 threads"]["status"]), ("failed", "failed"), rows)

    def test_an_access_out_of_bounds_is_found(self) -> None:
        rows = self.end(LOOP + " volatile double past = x[n]; (void)past;", 1.0)
        self.assertEqual(rows["memory"]["status"], "failed", rows)
        self.assertIn("heap-buffer-overflow", rows["memory"]["why"])
        self.assertEqual(rows["case large"]["status"], "ok")

    def test_a_build_bound_to_the_project_says_why_memory_is_not_checked(self) -> None:
        _write(os.path.join(self.real, "Makefile"),
               f"solver: src/solver.c\n\tgcc -fopenmp -O1 -w -o {self.real}/solver src/solver.c\n")
        rows = self.end(LOOP, 1.0)
        self.assertEqual(rows["memory"]["status"], "not run")
        self.assertIn("Makefile", rows["memory"]["why"])

    def test_checks_that_break_do_not_keep_the_campaign_open(self) -> None:
        with mock.patch.object(final, "begin", side_effect=OSError("disk full")):
            rows = self.end(LOOP, 1.0)
        self.assertEqual((rows["best"]["status"], rows["best"]["why"]), ("not run", "disk full"))

    def test_the_start_s_code_and_an_end_without_checks_run_nothing(self) -> None:
        campaign.setup(self.store, self.real, "k", fields=self.fields())
        self.assertEqual(campaign.decide(self.store, "k", "end")["final"]["checks"], [])
        campaign.setup(self.store, self.real, "k", from_step="build")
        self.assertNotIn("final", campaign.decide(self.store, "k", "end", check=False))

    def test_files_that_are_not_the_best_s_are_said(self) -> None:
        campaign.setup(self.store, self.real, "k", fields=self.fields())
        self.code(LOOP, 3.0)
        campaign.try_trial(self.store, "k", "slower")
        self.assertIn("src/solver.c", str(campaign.decide(self.store, "k", "end")["warnings"]))

    def test_a_final_case_may_be_added_while_the_campaign_is_open(self) -> None:
        campaign.setup(self.store, self.real, "k", fields=self.fields())
        fields = self.fields()
        fields["cases"].append({"name": "odd", "n": 777, "final": True})
        self.assertIn("nothing to measure", campaign.setup(self.store, self.real, "k", fields=fields)["why"])
        fields["cases"][0]["n"] = 65
        with self.assertRaises(BenchError):
            campaign.setup(self.store, self.real, "k", fields=fields)

    def known(self, values: np.ndarray) -> None:
        os.makedirs(os.path.join(self.real, "exact", "small"), exist_ok=True)
        values.astype("<f8").tofile(os.path.join(self.real, "exact", "small", "field.bin"))

    def test_the_start_s_own_error_shows_and_no_trial_may_go_further(self) -> None:
        exact = np.arange(64.0) ** 2
        self.known(exact * 1.01)
        opened = campaign.setup(self.store, self.real, "k", fields=self.fields(
            references="exact", metrics={"l2_rel": {"lte": 1.0}}))
        said = next(s for s in opened["steps"] if s["step"] == "check")["against_the_known_answer"]
        self.assertAlmostEqual(said["known_l2_rel"], 0.0099, places=4)
        self.code(LOOP + " for (int i = 0; i < n; i++) x[i] *= 0.95;", 1.0)
        worse = campaign.try_trial(self.store, "k", "further")
        self.assertEqual(worse["kind"], "check_failed", worse)
        self.assertIn("known_l2_rel", worse["why"])
        self.code(LOOP + " for (int i = 0; i < n; i++) x[i] *= 1.01;", 1.0)
        self.assertEqual(campaign.try_trial(self.store, "k", "closer")["verdict"], "accept")

    def test_a_start_past_its_bound_to_the_known_answer_stops_the_setup(self) -> None:
        self.known(np.ones(64))
        stopped = campaign.setup(self.store, self.real, "k", fields=self.fields(
            references="exact", metrics={"known_l2_rel": {"lte": 1e-3}}))
        self.assertEqual((stopped["status"], stopped["stopped_at"]), ("error", "check"), stopped)
        self.assertEqual(campaign.setup(self.store, self.real, "k", fields=self.fields(references="nowhere"))["stopped_at"],
                         "doctor")


class PlanTests(unittest.TestCase):
    def test_other_thread_counts_are_two_and_not_the_trials_own(self) -> None:
        self.assertEqual([final._other_counts(n) for n in (1, 2, 3, 4, 8, 64)],
                         [[2, 3], [1, 3], [1, 2], [2, 1], [4, 3], [32, 31]])

    def test_a_case_s_own_value_named_final_is_still_a_value(self) -> None:
        cfg = config.parse(config.dumps({"name": "k", "code": {"paths": ["a"]}, "run": {"cmd": "./x {case.final}"},
                                         "cases": [{"name": "c", "final": "end.dat"}], "goal": {"minimize": "time_s"}}), "k")
        self.assertEqual((cfg.cases[0].values, cfg.cases[0].final), ({"final": "end.dat"}, False))


if __name__ == "__main__":
    unittest.main()
