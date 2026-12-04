"""R&D requests from the code map: numbered as they are opened, started from where the
session stood, their variants each restored to that start, and their runs found by axis."""

import os
import tempfile
import unittest
from unittest import mock

from mimir.servers.proxy._lib import requests, tree_snapshot
from mimir.servers.proxy._lib.store import Store
from mimir.servers.proxy._ops import eval_session, requests_ops
from mimir.servers.proxy._ops.code_map import tab


class _Store(unittest.TestCase):
    """Each test's proxy_bench in a directory of its own."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.st = Store.at(self.tmp.name)


class StoreTests(_Store):
    def test_requests_are_numbered_in_order(self) -> None:
        self.assertEqual([requests.add(self.st, {"idea": i})["id"] for i in "ab"], ["R1", "R2"])
        self.assertEqual(requests.get(self.st, "2")["idea"], "b")
        self.assertEqual(requests.update(self.st, "r1", {"status": "done"})["status"], "done")
        self.assertIsNone(requests.update(self.st, "R9", {"status": "done"}))

    def test_an_axis_names_its_request_and_variant(self) -> None:
        self.assertEqual(requests.axis_of("[R3] multigrid"), ("R3", None))
        self.assertEqual(requests.axis_of(" [R10.2] BiCGStab"), ("R10", 2))
        self.assertIsNone(requests.axis_of("tiling [R3]"))


class RefactorTests(_Store):
    def test_a_refactor_run_is_kept_when_neutral_and_only_a_refactor(self) -> None:
        from mimir.servers.proxy._lib import ratchet
        def verdict(feasible, value, goal="min", neutral=False):
            return ratchet.objectives_verdict(feasible, {"t": value}, {"t": 10.0}, [{"metric": "t", "goal": goal}],
                                              {"t": 0.02}, neutral=neutral)[0]
        self.assertEqual(verdict(True, 10.1, neutral=True), "accept")
        self.assertEqual(verdict(True, 10.5, neutral=True), "reject")
        self.assertEqual(verdict(True, 10.1), "reject")
        self.assertEqual(verdict(True, 9.9, "max", neutral=True), "accept")
        self.assertEqual(verdict(False, 9.0, neutral=True), "reject")

    def test_only_a_refactor_request_s_axis_is_neutral(self) -> None:
        requests.add(self.st, {"kind": "method"})
        requests.add(self.st, {"kind": "refactor"})
        self.assertFalse(requests.is_refactor(self.st, "[R1] multigrid"))
        self.assertTrue(requests.is_refactor(self.st, "[R2.1] break the cycle"))
        self.assertFalse(requests.is_refactor(self.st, "break the cycle"))

    def test_the_whole_code_and_a_component_are_targets(self) -> None:
        with mock.patch.object(requests_ops, "start_of", return_value={}):
            row = requests_ops.open_(self.st, "", "t", "study", "refactor", [{"all": True}, {"component": "solver"}],
                                     "decouple", [], "", "")["request"]
        self.assertEqual(row["targets"], [{"all": True}, {"component": "solver"}])


class OpenTests(_Store):
    def _open(self, mode: str = "try", **start) -> dict:
        with mock.patch.object(requests_ops, "start_of", return_value=start):
            return requests_ops.open_(self.st, "solver", "tok1", mode, "method",
                                      [{"file": "pkg/a.py", "function": "relax", "line": 12, "extra": 1}, "pkg/b.py"],
                                      "multigrid instead of Jacobi", ["V-cycle", " ", "W-cycle"], "", "")

    def test_a_request_starts_where_the_session_stands(self) -> None:
        out = self._open(proxy="solver", run_id="r4", tree="t4", value=8.0)
        row = out["request"]
        self.assertEqual((row["id"], row["status"], row["start"]["tree"]), ("R1", "open", "t4"))
        self.assertEqual(row["targets"], [{"file": "pkg/a.py", "function": "relax", "line": 12}, {"file": "pkg/b.py"}])
        self.assertEqual(row["variants"], ["V-cycle", "W-cycle"])
        self.assertIn("reset_to_request", out["next_step"])
        self.assertIn("[R1.k]", out["next_step"])

    def test_the_same_message_opens_one_request(self) -> None:
        self._open(proxy="solver", run_id="r4", tree="t4", value=8.0)
        again = self._open(proxy="solver", run_id="r4", tree="t4", value=8.0)
        self.assertEqual(again["request"]["id"], "R1")
        self.assertEqual(len(requests.load(self.st)), 1)

    def test_a_study_edits_nothing_and_a_try_without_session_sets_one_up(self) -> None:
        self.assertIn("Edit no code", self._open("study")["next_step"])
        self.assertIn("proxy-optimize", requests_ops.open_(self.st, "", "tok2", "try", "method", [], "x", [], "", "")["next_step"])

    def test_a_bad_mode_kind_or_status_is_refused(self) -> None:
        self.assertIn("error", requests_ops.open_(self.st, "", "", "build", "method", [], "x", [], "", ""))
        self.assertIn("error", requests_ops.open_(self.st, "", "", "try", "magic", [], "x", [], "", ""))
        self.assertIn("error", requests_ops.update(self.st, "R1", "finished", "", ""))


class FollowUpTests(_Store):
    """A request continued from the chat rather than from the map still shows its runs."""

    def test_a_request_remembers_the_conversation_it_was_put_in(self) -> None:
        with mock.patch.object(requests_ops, "start_of", return_value={}), \
             mock.patch.object(requests_ops, "active_session_id", return_value="s-42"):
            row = requests_ops.open_(self.st, "", "t", "study", "method", [{"file": "a.py"}], "x", [], "", "")["request"]
        self.assertEqual(row["session"], "s-42")

    def test_a_run_without_the_tag_is_attached_after_the_fact(self) -> None:
        requests.add(self.st, {"mode": "study", "status": "proposed", "idea": "x",
                      "start": {"proxy": "solver", "value": 10.0}})
        self.assertEqual(requests_ops.update(self.st, "R1", "trying", "", "", run_id="r9")["request"]["runs"], ["r9"])
        self.assertEqual(requests_ops.update(self.st, "R1", "", "", "", run_id="r9")["request"]["runs"], ["r9"])
        steps = [{"run_id": "r9", "axis": "multigrid", "verdict": "accept", "value": 8.0}]
        with mock.patch.object(tab, "session", return_value={"steps": steps}):
            (row,) = tab.requests_view(self.st)
        self.assertEqual([(s["run_id"], s["variant"]) for s in row["steps"]], [("r9", None)])
        self.assertEqual(row["status"], "trying")

    def test_an_untagged_run_is_reminded_of_the_open_requests(self) -> None:
        requests.add(self.st, {"status": "proposed", "idea": "multigrid", "start": {"proxy": "solver"}})
        requests.add(self.st, {"status": "done", "idea": "old", "start": {"proxy": "solver"}})
        requests.add(self.st, {"status": "open", "idea": "elsewhere", "start": {"proxy": "mesh"}})
        hint = requests_ops.untagged_hint(self.st, "solver", "multigrid V-cycle", "r9")
        self.assertEqual([r["id"] for r in hint["open_requests"]], ["R1"])
        self.assertIn("run_id='r9'", hint["requests_note"])
        self.assertEqual(requests_ops.untagged_hint(self.st, "solver", "[R1.1] V-cycle", "r9"), {})
        self.assertEqual(requests_ops.untagged_hint(self.st, "mesh2", "x", "r9"), {})


    def test_a_request_s_run_goes_on_with_its_next_variant_then_its_conclusion(self) -> None:
        requests.add(self.st, {"status": "trying", "idea": "solvers", "variants": ["CG", "BiCGStab"]})
        first = requests.follow_up(self.st, "[R1.1] CG", [{"axis": "[R1.1] CG"}])
        self.assertEqual(first["variants_left"], [2])
        self.assertIn("axis='[R1.2]", first["next_step"])
        last = requests.follow_up(self.st, "[R1.2] BiCGStab", [{"axis": "[R1.1] CG"}])
        self.assertEqual(last["variants_left"], [])
        self.assertIn("status='done'", last["next_step"])
        requests.update(self.st, "R1", {"status": "done"})
        self.assertEqual(requests.follow_up(self.st, "[R1.2] BiCGStab", []), {})
        self.assertEqual(requests.follow_up(self.st, "tiling", []), {})


class RestoreTests(_Store):
    def test_each_variant_starts_from_the_request_s_tree_not_the_best(self) -> None:
        root = os.path.join(self.tmp.name, "ws")
        git = os.path.join(self.tmp.name, "store", "opt.git")
        os.makedirs(os.path.join(root, "pkg"))
        os.makedirs(os.path.dirname(git))
        path = os.path.join(root, "pkg", "a.py")

        def write(text: str) -> None:
            with open(path, "w") as fh:
                fh.write(text)
        write("jacobi\n")
        start = tree_snapshot.snapshot(git, root, [path], "start")
        requests.add(self.st, {"start": {"proxy": "solver", "run_id": "r4", "tree": start, "value": 8.0}})
        write("variant one, kept as the best\n")
        cfg = {"proxy_name": "solver", "optimize_paths": [path]}
        with mock.patch.object(Store, "load_opt_config", return_value=cfg), \
             mock.patch.object(Store, "opt_git_dir", return_value=git), \
             mock.patch.object(Store, "workspace_root", return_value=root):
            out = eval_session.reset_to_request(self.st, "R1")
        self.assertEqual(out["from_run"], "r4")
        with open(path) as fh:
            self.assertEqual(fh.read(), "jacobi\n")
        self.assertIn("error", eval_session.reset_to_request(self.st, "R7"))


class MapTests(_Store):
    def test_a_request_s_runs_are_found_by_axis_against_its_start(self) -> None:
        requests.add(self.st, {"mode": "try", "status": "open", "idea": "solvers",
                      "start": {"proxy": "solver", "value": 10.0, "metric": "time_s"}})
        steps = [{"run_id": "r1", "axis": "[R1.1] CG", "verdict": "accept", "value": 8.0},
                 {"run_id": "r2", "axis": "[R1.2] BiCGStab", "verdict": "reject", "value": 9.0},
                 {"run_id": "r3", "axis": "[R10] other", "verdict": "accept", "value": 7.0},
                 {"run_id": "r4", "axis": "tiling", "verdict": "accept", "value": 7.5}]
        with mock.patch.object(tab, "session", return_value={"steps": steps}):
            (row,) = tab.requests_view(self.st)
        self.assertEqual([(s["run_id"], s["variant"]) for s in row["steps"]], [("r1", 1), ("r2", 2)])
        self.assertAlmostEqual(row["steps"][1]["delta"], -0.1)
        self.assertEqual((row["status"], row["start_value"]), ("trying", 10.0))


if __name__ == "__main__":
    unittest.main()
