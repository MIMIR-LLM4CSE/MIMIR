"""The ratchet's verdict over several objectives: each bettered, worsened past its
tolerance, or held."""
from __future__ import annotations

import unittest

from mimir.shared.bench import ratchet

TIME_ERR = [{"metric": "time_s", "goal": "min"}, {"metric": "err", "goal": "min"}]


class VerdictTests(unittest.TestCase):
    def test_each_objective_bettered_worsened_or_held(self) -> None:
        best = {"time_s": 10.0, "err": 1e-6}
        margins = {"time_s": 0.02, "err": 0.0}
        tolerant = [TIME_ERR[0], {**TIME_ERR[1], "tolerance": 0.5}]
        cases = [
            ("faster, as exact", True, {"time_s": 9.0, "err": 1e-6}, TIME_ERR, False, "accept"),
            ("as fast, more exact", True, {"time_s": 10.0, "err": 5e-7}, TIME_ERR, False, "accept"),
            ("faster, less exact", True, {"time_s": 9.0, "err": 2e-6}, TIME_ERR, False, "tradeoff"),
            ("faster, less exact within tolerance", True, {"time_s": 9.0, "err": 1.4e-6}, tolerant, False, "accept"),
            ("no better on any", True, {"time_s": 10.1, "err": 1e-6}, TIME_ERR, False, "reject"),
            ("a refactor no worse", True, {"time_s": 10.1, "err": 1e-6}, TIME_ERR, True, "accept"),
            ("a refactor worse on one", True, {"time_s": 10.1, "err": 2e-6}, TIME_ERR, True, "reject"),
            ("infeasible", False, {"time_s": 1.0, "err": 0.0}, TIME_ERR, False, "reject"),
            ("one objective, as before", True, {"time_s": 9.0}, TIME_ERR[:1], False, "accept"),
        ]
        for label, feasible, values, objectives, neutral, expected in cases:
            with self.subTest(label):
                verdict, _better, _worse = ratchet.objectives_verdict(
                    feasible, values, best, objectives, margins, neutral=neutral)
                self.assertEqual(verdict, expected)
