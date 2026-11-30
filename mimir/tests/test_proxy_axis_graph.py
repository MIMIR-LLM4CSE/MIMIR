"""The attempt graph of an optimisation: which ideas were tried, and which are open.

An edge is the incumbent a run was measured against; attempts under one incumbent are
independent, which suggests combining them and promises nothing.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from mimir.servers.proxy._ops import _eval_ratchet, eval_observe


class _Ledgered(unittest.TestCase):
    """A store holding one or more hand-written ledgers."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.configs: dict[str, dict] = {}
        self.bests: dict[str, dict] = {}

    def _write(self, proxy: str, rows: list[dict], cfg: dict | None = None,
               best: dict | None = None, raw_tail: str = "") -> None:
        path = os.path.join(self.tmp, f"{proxy}.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
            fh.write(raw_tail)
        self.configs[proxy] = cfg or {}
        self.bests[proxy] = best or {}

    def _graph(self, proxy_name: str = ""):
        with mock.patch.object(eval_observe, "load_registry",
                               return_value={k: {} for k in self.configs}), \
             mock.patch("mimir.servers.proxy._lib.store.opt_ledger_file",
                               side_effect=lambda p: os.path.join(self.tmp, f"{p}.jsonl")), \
             mock.patch.object(eval_observe, "load_opt_config",
                               side_effect=lambda p: self.configs.get(p)), \
             mock.patch.object(eval_observe, "load_best",
                               side_effect=lambda p: self.bests.get(p)):
            return eval_observe.graph(proxy_name)


class AxisTests(_Ledgered):
    def test_the_axis_travels_with_the_number_it_produced(self):
        """The one field of a run that cannot be measured."""
        self._write("solver", [
            {"run_id": "r1", "axis": "baseline", "verdict": "accept",
             "primary_value": 10.0, "feasible": True},
            {"run_id": "r2", "axis": "tiling", "verdict": "accept",
             "primary_value": 7.0, "feasible": True, "best_run_id": "r1"},
        ])
        axes = {n["run_id"]: n["axis"] for n in self._graph()["nodes"]}
        self.assertEqual(axes, {"r1": "baseline", "r2": "tiling"})

    def test_a_rejected_axis_is_kept_because_that_is_the_point(self):
        """An idea ruled out on this code is what stops the next run paying to learn
        the same thing again."""
        self._write("solver", [
            {"run_id": "r1", "axis": "baseline", "verdict": "accept"},
            {"run_id": "r2", "axis": "unrolling", "verdict": "reject",
             "best_run_id": "r1"},
        ])
        rejected = [n for n in self._graph()["nodes"] if n["verdict"] == "reject"]
        self.assertEqual([n["axis"] for n in rejected], ["unrolling"])


class LineageTests(_Ledgered):
    def test_the_edge_is_the_incumbent_the_run_was_measured_against(self):
        self._write("solver", [
            {"run_id": "r1", "verdict": "accept"},
            {"run_id": "r2", "verdict": "reject", "best_run_id": "r1"},
            {"run_id": "r3", "verdict": "accept", "best_run_id": "r1"},
        ])
        edges = [(e["from"], e["to"]) for e in self._graph()["edges"]]
        self.assertEqual(sorted(edges), [("r1", "r2"), ("r1", "r3")])

    def test_a_run_judged_against_itself_is_not_its_own_parent(self):
        """The first accepted run is its own best by the time it settles."""
        self._write("solver", [{"run_id": "r1", "verdict": "accept",
                                "best_run_id": "r1"}])
        self.assertEqual(self._graph()["edges"], [])

    def test_two_attempts_under_one_incumbent_are_independent_of_each_other(self):
        """Neither was made with the other in the tree, so neither contains the
        other's edit — which is what makes combining them worth a run."""
        self._write("solver", [
            {"run_id": "r1", "verdict": "accept", "axis": "baseline"},
            {"run_id": "r2", "verdict": "accept", "axis": "tiling",
             "primary_value": 7.0, "best_run_id": "r1"},
            {"run_id": "r3", "verdict": "accept", "axis": "vectorise",
             "primary_value": 8.0, "best_run_id": "r1"},
        ])
        same = self._graph()["from_the_same_point"]
        self.assertEqual(len(same), 1)
        self.assertEqual(same[0]["incumbent"], "r1")
        self.assertEqual(sorted(a["axis"] for a in same[0]["attempts"]),
                         ["tiling", "vectorise"])

    def test_one_attempt_alone_is_not_a_pair(self):
        self._write("solver", [
            {"run_id": "r1", "verdict": "accept"},
            {"run_id": "r2", "verdict": "accept", "best_run_id": "r1"},
        ])
        self.assertEqual(self._graph()["from_the_same_point"], [])

    def test_nothing_in_the_answer_scores_how_well_two_axes_combine(self):
        """It is not derivable from what was measured. Only a run that combines them
        can answer it, and a number here would be read as if one had."""
        self._write("solver", [
            {"run_id": "r1", "verdict": "accept"},
            {"run_id": "r2", "verdict": "accept", "best_run_id": "r1"},
            {"run_id": "r3", "verdict": "accept", "best_run_id": "r1"},
        ])
        out = self._graph()
        keys = set(out["from_the_same_point"][0]) | {
            k for a in out["from_the_same_point"][0]["attempts"] for k in a}
        self.assertFalse({"score", "complementarity", "expected_gain"} & keys)


class SeveralAxesTests(_Ledgered):
    def test_the_sessions_of_a_fan_out_are_read_together(self):
        """Each sub-agent optimises a copy of its own and writes its own ledger; the
        picture is only worth anything whole."""
        self._write("axis_a", [{"run_id": "a1", "verdict": "accept",
                                "primary_value": 9.0}],
                    cfg={"branch": "mimir/sub-aaa", "primary_metric": "time_s"},
                    best={"run_id": "a1", "primary_value": 9.0})
        self._write("axis_b", [{"run_id": "b1", "verdict": "reject"}],
                    cfg={"branch": "mimir/sub-bbb", "primary_metric": "time_s"})
        out = self._graph()
        self.assertEqual({a["proxy"] for a in out["axes"]}, {"axis_a", "axis_b"})
        self.assertEqual({a["branch"] for a in out["axes"]},
                         {"mimir/sub-aaa", "mimir/sub-bbb"})
        self.assertEqual({a["proxy"] for a in out["axes"] if a["accepted"]}, {"axis_a"})

    def test_asking_for_one_session_reads_only_that_one(self):
        self._write("axis_a", [{"run_id": "a1", "verdict": "accept"}])
        self._write("axis_b", [{"run_id": "b1", "verdict": "accept"}])
        self.assertEqual([a["proxy"] for a in self._graph("axis_a")["axes"]], ["axis_a"])

    def test_two_sessions_never_share_an_edge(self):
        """Run ids are per session, so a shared id is a collision, not a lineage."""
        self._write("axis_a", [{"run_id": "r1", "verdict": "accept"},
                               {"run_id": "r2", "best_run_id": "r1"}])
        self._write("axis_b", [{"run_id": "r1", "verdict": "accept"},
                               {"run_id": "r3", "best_run_id": "r1"}])
        for edge in self._graph()["edges"]:
            self.assertIn(edge["proxy"], ("axis_a", "axis_b"))
        same = self._graph()["from_the_same_point"]
        # r1 of each session has one attempt under it — not two under a merged r1.
        self.assertEqual(same, [])


class OldAndHalfWrittenLedgersTests(_Ledgered):
    def test_entries_from_before_an_axis_was_recorded_still_read(self):
        """The ledger is append-only and outlives the format it started in."""
        self._write("solver", [{"run_id": "r1", "verdict": "accept",
                                "primary_value": 10.0}])
        node = self._graph()["nodes"][0]
        self.assertEqual(node["axis"], "")
        self.assertEqual(node["launch_tree"], "")
        self.assertEqual(node["primary_value"], 10.0)

    def test_a_half_written_last_line_costs_its_own_row_and_nothing_else(self):
        """It is written by another process, and the panel may read mid-append."""
        self._write("solver", [{"run_id": "r1", "verdict": "accept"}],
                    raw_tail='{"run_id": "r2", "verd')
        self.assertEqual([n["run_id"] for n in self._graph()["nodes"]], ["r1"])

    def test_a_session_with_no_ledger_at_all_is_simply_absent(self):
        self.configs["never_run"] = {"primary_metric": "time_s"}
        self.assertEqual(self._graph()["nodes"], [])


class AttachedToEveryRunTests(_Ledgered):
    """The account travels with the result, rather than waiting to be asked for.

    The moment the next edit is chosen is the moment a run's verdict comes back. A
    report the agent has to remember to request is one it will not request, and the
    cost of that is a full run spent re-learning something the ledger already knew.
    """

    def _axes(self, proxy: str = "solver"):
        with mock.patch.object(eval_observe, "resolve_proxy_name",
                               side_effect=lambda p: p or "solver"), \
             mock.patch("mimir.servers.proxy._lib.store.opt_ledger_file",
                               side_effect=lambda p: os.path.join(self.tmp, f"{p}.jsonl")):
            return eval_observe.axes_tried(proxy)

    def test_a_rejection_is_sorted_by_what_its_version_did(self):
        """A rejected run rules out its version, not its idea: a gain under the margin is kept
        to combine, a regression to diagnose, the rest is named once."""
        self._write("solver", [
            {"run_id": "r1", "axis": "baseline", "verdict": "accept", "primary_value": 10.0},
            {"run_id": "r2", "axis": "sentinel", "verdict": "reject", "near_miss": -0.028, "best_run_id": "r1"},
            {"run_id": "r3", "axis": "32-bit indexing", "verdict": "reject", "regressed": 0.37, "best_run_id": "r1"},
            {"run_id": "r4", "axis": "unrolling", "verdict": "reject", "best_run_id": "r1"},
            {"run_id": "r5", "axis": "unrolling", "verdict": "reject", "best_run_id": "r1"},
            {"run_id": "r6", "verdict": "reject"},
            {"run_id": "r7", "axis": "tiling", "verdict": "accept", "primary_value": 7.0, "best_run_id": "r1"},
            {"run_id": "r8", "axis": "wrong at the edge", "verdict": "accept", "primary_value": 6.0,
             "retired": {"reason": "boundary fixed"}},
        ])
        axes = self._axes()
        self.assertEqual(axes["tried"], 8)
        self.assertEqual({a["axis"] for a in axes["accepted"]}, {"baseline", "tiling"})
        self.assertEqual(axes["near_misses"], [{"run_id": "r2", "axis": "sentinel", "gain": -0.028}])
        self.assertEqual(axes["regressed"], [{"run_id": "r3", "axis": "32-bit indexing", "change": 0.37}])
        self.assertEqual(axes["not_kept"], ["unrolling"])
        for said in ("apply_run", "worth finding", "not its idea"):
            self.assertIn(said, axes["note"])
        self.assertNotIn("ruled out on this code", axes["note"])

    def test_a_session_with_no_runs_yet_attaches_nothing(self):
        """An empty structure on every early result is context spent saying nothing."""
        self._write("solver", [])
        self.assertEqual(self._axes(), {})

    def test_an_unreadable_ledger_costs_the_account_and_not_the_run(self):
        """A run's verdict must never fail over its own bookkeeping."""
        with mock.patch.object(eval_observe, "resolve_proxy_name",
                               side_effect=RuntimeError("store is gone")):
            self.assertEqual(eval_observe.axes_tried("solver"), {})


class PanelLinesTests(unittest.TestCase):
    """The session in the drawer: a curve of its runs, and the code map for the rest."""

    CFG = {"baseline_run_id": "r0", "primary_metric": "time_s", "primary_goal": "min"}
    ROWS = [{"run_id": "r0", "verdict": "accept", "primary_value": 10.0},
            {"run_id": "r1", "verdict": "accept", "primary_value": 8.0, "axis": "tiling"},
            {"run_id": "r2", "verdict": "reject", "primary_value": 9.0, "axis": "simd"}]

    def _view(self, rows, best, ledger_file=None):
        from mimir.servers.proxy._ops import panel as proxy_panel
        proxy_panel._STEPS.update({"key": None, "value": {}})
        ledger = ledger_file or tempfile.mkstemp()[1]
        with mock.patch("mimir.servers.proxy._lib.store.opt_ledger_file", return_value=ledger), \
             mock.patch("mimir.servers.proxy._lib.ratchet.load_best", return_value=best), \
             mock.patch("mimir.servers.proxy._lib.ratchet.read_ledger", return_value=rows):
            return proxy_panel._session_view("solver", self.CFG)

    def test_the_curve_carries_every_run_and_the_best_after_it(self):
        chart = self._view(self.ROWS, {"primary_value": 8.0})["chart"]
        self.assertEqual((chart["metric"], chart["goal"], chart["baseline"], chart["best"]),
                         ("time_s", "min", 10.0, 8.0))
        self.assertEqual((chart["tried"], chart["kept"]), (2, 1))
        self.assertEqual([(p["n"], p["axis"], p["value"], p["kind"], p["best"]) for p in chart["points"]],
                         [(1, "tiling", 8.0, "kept", 8.0), (2, "simd", 9.0, "not kept", 8.0)])

    def test_a_run_that_measured_nothing_or_ran_elsewhere_says_so(self):
        rows = self.ROWS[:1] + [
            {"run_id": "r1", "verdict": "reject", "feasible": False, "primary_value": None},
            {"run_id": "r2", "verdict": "incomparable", "primary_value": 7.0}]
        points = self._view(rows, {"primary_value": 10.0})["chart"]["points"]
        self.assertEqual([(p["kind"], p["best"]) for p in points],
                         [("failed", 10.0), ("elsewhere", 10.0)])

    def test_the_best_run_s_profile_names_the_hottest_file(self):
        runs = tempfile.mkdtemp()
        os.makedirs(os.path.join(runs, "r1", "profile"))
        with open(os.path.join(runs, "r1", "profile", "profile.json"), "w") as fh:
            json.dump({"tool": "py-spy", "files": {"src/solver/kernel.cpp": 0.41, "src/io.py": 0.1}}, fh)
        with mock.patch("mimir.servers.proxy._lib.layout.opt_session_runs_dir", return_value=runs):
            view = self._view(self.ROWS, {"primary_value": 8.0, "run_id": "r1"})
        self.assertEqual(view["lines"], [{"label": "hottest", "value": "kernel.cpp · 41% of the best run"}])

    def test_a_session_that_has_run_only_its_baseline_draws_no_curve(self):
        self.assertNotIn("chart", self._view(self.ROWS[:1], {"primary_value": 10.0}))

    def test_a_settled_run_shows_up_on_the_next_refresh(self):
        """Cached on the ledger's own mtime: the moment a run settles, the next refresh
        re-reads it."""
        from mimir.servers.proxy._ops import panel as proxy_panel
        ledger = tempfile.mkstemp()[1]
        first = self._view(self.ROWS[:2], {"primary_value": 8.0}, ledger)
        with mock.patch("mimir.servers.proxy._lib.store.opt_ledger_file", return_value=ledger), \
             mock.patch("mimir.servers.proxy._lib.ratchet.read_ledger", return_value=self.ROWS):
            self.assertEqual(proxy_panel._session_view("solver", self.CFG), first)
            os.utime(ledger, (0, 0))    # a run settled
            with mock.patch("mimir.servers.proxy._lib.ratchet.load_best",
                            return_value={"primary_value": 8.0}):
                second = proxy_panel._session_view("solver", self.CFG)
        self.assertEqual(second["chart"]["tried"], 2)
        self.assertNotEqual(second, first)

    def test_the_panel_survives_a_store_it_cannot_read(self):
        """One section that cannot answer costs its own lines, never the drawer."""
        from mimir.servers.proxy._ops import panel as proxy_panel
        proxy_panel._STEPS.update({"key": None, "value": {}})
        with mock.patch("mimir.servers.proxy._lib.store.opt_ledger_file",
                        return_value=tempfile.mkstemp()[1]), \
             mock.patch("mimir.servers.proxy._lib.ratchet.read_ledger",
                               side_effect=RuntimeError("store is gone")):
            self.assertEqual(proxy_panel._session_view("solver", self.CFG), {})


class RecordedAxisTests(unittest.TestCase):
    """What the launch wrote down, read back when the run settles hours later.

    The reader sits with the settle in ``_eval_ratchet``, which is its only caller:
    settling happens in the runner process, long after the launch that knew the axis.
    """

    def test_the_axis_is_read_back_from_the_runs_own_config(self):
        with tempfile.TemporaryDirectory() as run_dir:
            with open(os.path.join(run_dir, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"axis": "cache-friendly layout"}, fh)
            self.assertEqual(_eval_ratchet._run_axis(run_dir), "cache-friendly layout")

    def test_a_run_launched_without_one_settles_without_one(self):
        with tempfile.TemporaryDirectory() as run_dir:
            self.assertEqual(_eval_ratchet._run_axis(run_dir), "")


if __name__ == "__main__":
    unittest.main()


class IncumbentAndBoundTests(_Ledgered):
    """An accepted run hangs under the best it beat, and a long session is shown in part."""

    def test_an_accepted_run_has_the_best_it_beat_as_parent(self):
        self._write("solver", [
            {"run_id": "r1", "verdict": "accept", "best_run_id": "r1"},
            # A row as written now: its incumbent said before its verdict.
            {"run_id": "r2", "verdict": "accept", "incumbent_run_id": "r1", "best_run_id": "r2"},
            # An older row: only the best after it, which is itself.
            {"run_id": "r3", "verdict": "accept", "best_run_id": "r3"},
        ])
        edges = {(e["from"], e["to"]) for e in self._graph()["edges"]}
        self.assertEqual(edges, {("r1", "r2"), ("r2", "r3")})

    def test_a_long_session_keeps_its_kept_runs_and_near_misses(self):
        rows = [{"run_id": f"r{i:03d}", "verdict": "reject", "best_run_id": "r000"}
                for i in range(1, 100)]
        rows.insert(0, {"run_id": "r000", "verdict": "accept"})
        rows[10]["near_miss"] = -0.01
        self._write("solver", rows)
        found = self._graph()
        shown = {n["run_id"] for n in found["nodes"]}
        self.assertEqual(len(shown), eval_observe.GRAPH_MAX_RUNS)
        self.assertIn("r000", shown)
        self.assertIn(rows[10]["run_id"], shown)
        self.assertIn("r099", shown)
        self.assertEqual(found["axes"][0]["omitted"], 100 - eval_observe.GRAPH_MAX_RUNS)
