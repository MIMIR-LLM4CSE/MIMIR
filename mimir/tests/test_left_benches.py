"""How an agent spent the trials of the benches it leaves, read off their records, which go
with the run's workspace."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from mimir.runner import left_benches
from mimir.shared.bench import campaign
from mimir.shared.bench.store import BenchStore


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


if __name__ == "__main__":
    unittest.main()
