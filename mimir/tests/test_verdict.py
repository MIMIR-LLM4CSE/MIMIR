"""The verdict: the model's statement about a run, made through a tool call.

A model may withhold credit from itself broadly and grant it only precisely. A verdict
is about a run and touches no file.
"""
from __future__ import annotations

import json
import types
import unittest


import mimir.client.guardrails.observations as observations
import mimir.client.tool_execution.executor as executor
from mimir.client.config.limits import EXERCISE_BUDGET, VALIDATION_RETRY_BUDGET
from mimir.client.tools.capabilities import JUDGE, ToolCaps
from mimir.client.context.execution_context import record_run
from mimir.tests.support.context import build_execution_context
from mimir.client.protocol.event_sink import event_sink
from mimir.client.guardrails.verification.verdict import apply_verdict
from mimir.client.core.turn_state import TurnState


class ApplyVerdictTests(unittest.TestCase):
    def _ctx(self, command="pytest -q foo.py"):
        ec = build_execution_context()
        ec.edits.dirty_written_files = {"foo.py"}
        ec.edits.code_mutation_started = True
        record_run(ec, command, completed=True, call_id="c1")
        return ec

    def _two_runs(self):
        ec = self._ctx()
        record_run(ec, "python bench.py", completed=True)
        return ec

    def test_nothing_outstanding_means_nothing_recorded(self) -> None:
        self.assertEqual(apply_verdict("pass", "fine", "", build_execution_context()), [])

    def test_an_unrecognised_word_records_nothing(self) -> None:
        ec = self._ctx()
        self.assertEqual(apply_verdict("probably", "fine", "", ec), [])
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "")

    def test_a_pass_validates_no_file(self) -> None:
        # The whole point of the split: reading an output right says nothing about
        # whether the file parses, and a checker is what answers that.
        ec = self._ctx()
        apply_verdict("pass", "l2_rel=3e-4 against the analytic solution", "", ec)
        self.assertEqual(ec.checks.validated_files, set())
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "pass")

    def test_a_settled_run_is_returned_with_its_command_and_row(self) -> None:
        # What the UI badge is drawn from: the verdict lands on the row the run was on.
        ec = self._ctx()
        settled = apply_verdict("pass", "residual 3e-4", "", ec)
        self.assertEqual([(s["command"], s["call_id"]) for s in settled],
                         [("pytest -q foo.py", "c1")])

    def test_an_unscoped_pass_settles_only_the_most_recent_run(self) -> None:
        # It would otherwise credit a run the statement may never have been about. The
        # model speaks right after reading an output, so the newest run is the subject.
        ec = self._two_runs()
        settled = apply_verdict("pass", "both are within tolerance", "", ec)
        self.assertEqual([s["command"] for s in settled], ["python bench.py"])
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "")

    def test_a_re_run_becomes_the_most_recent(self) -> None:
        # Re-registering in place would leave an unscoped `pass` crediting an older run.
        ec = self._two_runs()
        record_run(ec, "pytest -q foo.py", completed=True)
        apply_verdict("pass", "green and correct", "", ec)
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "pass")
        self.assertEqual(ec.execution.runs["python bench.py"]["verdict"], "")

    def test_a_re_run_keeps_the_failure_history(self) -> None:
        # The budget counts attempts at the same command; a re-run is the next attempt.
        ec = self._ctx()
        apply_verdict("fail", "off by a factor of two", "", ec)
        record_run(ec, "pytest -q foo.py", completed=True)
        self.assertEqual(ec.execution.runs["pytest foo.py"]["failures"], 1)
        self.assertEqual(ec.execution.runs["pytest foo.py"]["attempts"],
                         ["off by a factor of two"])

    def test_a_scoped_pass_settles_only_the_run_it_names(self) -> None:
        ec = self._two_runs()
        self.assertTrue(apply_verdict("pass", "matches the reference", "bench", ec))
        self.assertEqual(ec.execution.runs["python bench.py"]["verdict"], "pass")
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "")

    def test_an_unreadable_scope_on_a_pass_still_credits_exactly_one_run(self) -> None:
        """A scope nothing matches reads as no scope: a ``pass`` still credits exactly one run."""
        ec = self._two_runs()
        settled = apply_verdict("pass", "fine", "unrelated", ec)
        self.assertEqual([r["command"] for r in settled], ["python bench.py"])
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "")

    def test_an_unreadable_scope_on_a_fail_falls_back_to_every_run(self) -> None:
        ec = self._two_runs()
        self.assertEqual(len(apply_verdict("fail", "off by two", "unrelated", ec)), 2)
        self.assertEqual({r["verdict"] for r in ec.execution.runs.values()}, {"fail"})

    def test_fail_settles_every_run_without_a_scope(self) -> None:
        # Withholding credit broadly is never the unsafe direction.
        ec = self._two_runs()
        self.assertEqual(len(apply_verdict("fail", "off by a factor of two", "", ec)), 2)
        self.assertEqual({r["verdict"] for r in ec.execution.runs.values()}, {"fail"})

    def test_a_failing_verdict_drives_the_same_ladder_as_a_red_exit(self) -> None:
        # One repair mechanism, not two: the budget, the attempt log and the workflow
        # transition are the ones a non-zero exit already feeds.
        ec = self._ctx()
        ec.workflow_state = "conclude"
        apply_verdict("fail", "energy grows from 1.56 to 4.02", "", ec)
        run = ec.execution.runs["pytest foo.py"]
        self.assertEqual(run["failures"], 1)
        self.assertEqual(run["attempts"], ["energy grows from 1.56 to 4.02"])
        self.assertEqual(ec.workflow_state, "edit")

    def test_a_run_that_cannot_be_fixed_releases_the_workflow(self) -> None:
        # Stop trying after the budget, report, move on — never wedge the loop.
        ec = self._ctx()
        for _ in range(VALIDATION_RETRY_BUDGET):
            apply_verdict("fail", "still wrong", "", ec)
            record_run(ec, "pytest -q foo.py", completed=True)
        ec.checks.validated_files = {"foo.py"}
        apply_verdict("fail", "still wrong", "", ec)
        self.assertEqual(ec.workflow_state, "conclude")

    def test_unknown_addresses_every_run_but_closes_none(self) -> None:
        # "I cannot tell" is a state somebody has to be told about at the end, so the
        # run stays outstanding carrying its verdict instead of disappearing.
        ec = self._two_runs()
        self.assertEqual(len(apply_verdict("unknown", "nothing to compare against", "", ec)), 2)
        self.assertEqual({r["verdict"] for r in ec.execution.runs.values()}, {"unknown"})
        self.assertEqual(ec.execution.runs["python bench.py"]["reason"], "nothing to compare against")

    def test_a_later_pass_closes_a_run_left_unknown(self) -> None:
        ec = self._ctx()
        apply_verdict("unknown", "no reference for this regime", "", ec)
        apply_verdict("pass", "l2_rel=3e-4 against the analytic solution", "", ec)
        self.assertEqual(ec.execution.runs["pytest foo.py"]["verdict"], "pass")

    def test_a_run_that_never_completed_owes_no_verdict(self) -> None:
        # Its non-zero exit is the finding; asking the model to judge output that never
        # came would be asking for a guess.
        ec = build_execution_context()
        record_run(ec, "python foo.py", completed=False)
        self.assertEqual(apply_verdict("pass", "looked fine", "", ec), [])

    def test_a_verdict_never_re_arms_the_advisory_budget(self) -> None:
        # No reminder asks for a verdict any more, so there is nothing to hand back:
        # what shares that budget is the recommendation to *run* something, and a model
        # that just judged its run does not need to be told to go and run more.
        ec = self._ctx()
        ec.nudges.nudge_counts[EXERCISE_BUDGET] = 1
        apply_verdict("pass", "fine", "", ec)
        self.assertEqual(ec.nudges.nudge_counts[EXERCISE_BUDGET], 1)

    def test_an_unknown_verdict_closes_the_advisory_axis(self) -> None:
        # "I cannot tell what the output showed" answers the whole question — build it,
        # run it, say what came out. Asking again is asking for a different answer.
        ec = self._ctx()
        ec.nudges.nudge_counts[EXERCISE_BUDGET] = 1
        apply_verdict("unknown", "cannot tell", "", ec)
        self.assertEqual(ec.nudges.nudge_counts[EXERCISE_BUDGET], 1)
        self.assertTrue(ec.execution.exercise_advice_closed)

    def test_settling_runs_leaves_the_budget_spent(self) -> None:
        ec = self._two_runs()
        ec.nudges.nudge_counts[EXERCISE_BUDGET] = 1
        apply_verdict("pass", "fine", "bench.py", ec)
        apply_verdict("pass", "fine", "foo.py", ec)
        self.assertEqual(ec.nudges.nudge_counts[EXERCISE_BUDGET], 1)


class RejectedVerdictTests(unittest.TestCase):
    """A run that worked and lost (``rejected``) is not a run that failed; it charges no
    repair budget.
    """

    def _ctx(self):
        ec = build_execution_context()
        record_run(ec, "gcc -O3 -shared kernel.c", completed=True, call_id="c1")
        record_run(ec, "pytest -q tests/", completed=True, call_id="c2")
        record_run(ec, "proxy_eval", completed=True, call_id="c3")
        return ec

    def test_a_rejection_settles_only_the_run_it_names(self) -> None:
        ec = self._ctx()
        settled = apply_verdict(
            "rejected", "0.0642 vs the incumbent's 0.0556 — slower", "proxy_eval", ec)
        self.assertEqual([r["command"] for r in settled], ["proxy_eval"])
        self.assertEqual(ec.execution.runs["proxy_eval"]["verdict"], "rejected")
        # The runs it said nothing about are untouched, and still owe a reading.
        self.assertEqual(ec.execution.runs["gcc kernel.c"]["verdict"], "")
        self.assertEqual(ec.execution.runs["pytest tests/"]["verdict"], "")

    def test_a_rejection_charges_no_repair_budget(self) -> None:
        """The point of the word. A search rejects most of what it tries."""
        ec = self._ctx()
        for _ in range(VALIDATION_RETRY_BUDGET + 2):
            record_run(ec, "proxy_eval", completed=True, call_id="c3")
            apply_verdict("rejected", "slower than the incumbent", "proxy_eval", ec)
        self.assertEqual(ec.execution.runs["proxy_eval"]["failures"], 0)

    def test_a_fail_on_the_same_run_still_charges(self) -> None:
        """`rejected` is a new word, not a softening of the existing one."""
        ec = self._ctx()
        apply_verdict("fail", "segfault in the fused kernel", "proxy_eval", ec)
        self.assertEqual(ec.execution.runs["proxy_eval"]["failures"], 1)

    def test_an_unscoped_rejection_takes_the_most_recent_run(self) -> None:
        ec = self._ctx()
        settled = apply_verdict("rejected", "no improvement", "", ec)
        self.assertEqual([r["command"] for r in settled], ["proxy_eval"])


class UnreachableNamedRunTests(unittest.TestCase):
    """A pass names a run it cannot settle: no other run takes the credit.

    Replays a session on a cluster: the build that printed nothing (its script failed
    under ``| tail``), a rebuild, then the rebuild whose ``ldd | grep`` ended non-zero.
    The pass was about the last one; it landed on the first.
    """

    _FIRST = ('ssh login1 "cd /w && chmod +x proxy_bench/build_harness.sh && '
              'bash proxy_bench/build_harness.sh 2>&1 | tail -30"')
    _LAST = ('ssh login1 "bash /w/proxy_bench/build_harness.sh 2>&1 | tail -3; '
             'ldd /w/proxy_bench/bin/harness | grep -Ei cuda"')

    def _ctx(self):
        ec = build_execution_context()
        record_run(ec, self._FIRST, completed=True, call_id="c236")
        record_run(ec, 'ssh login1 "source /etc/profile; module load cuda; which nvcc"',
                   completed=True, call_id="c244")
        record_run(ec, self._LAST, completed=False, call_id="c263")
        return ec

    def test_a_pass_naming_a_run_that_did_not_complete_credits_nothing(self) -> None:
        ec = self._ctx()
        events: list[dict] = []
        with event_sink(events.append):
            settled = apply_verdict("pass", "static cudart, no CUDA in ldd",
                                    "build_harness.sh", ec)
        self.assertEqual(settled, [])
        self.assertTrue(all(r["verdict"] == "" for r in ec.execution.runs.values()))
        scoped = [e for e in events if e.get("notice") == "verdict_scope"]
        self.assertEqual([(e["why"], e["named"]) for e in scoped],
                         [("not_completed", self._LAST)])

    def test_nor_does_its_exact_command_fall_back_to_the_newest_run(self) -> None:
        ec = self._ctx()
        self.assertEqual(apply_verdict("pass", "fine", self._LAST, ec), [])
        self.assertEqual(apply_verdict("rejected", "slower", self._LAST, ec), [])

    def test_a_run_already_judged_is_not_re_credited_through_another(self) -> None:
        ec = build_execution_context()
        record_run(ec, "python bench.py --n 8", completed=True, call_id="c1")
        record_run(ec, "pytest -q foo.py", completed=True, call_id="c2")
        apply_verdict("pass", "matches", "bench", ec)
        record_run(ec, "make docs", completed=True, call_id="c3")
        self.assertEqual(apply_verdict("pass", "still matches", "bench", ec), [])
        self.assertEqual(ec.execution.runs["make docs"]["verdict"], "")

    def test_a_fail_keeps_its_wide_reach(self) -> None:
        """Withholding credit is the safe direction: unchanged."""
        ec = self._ctx()
        self.assertEqual(len(apply_verdict("fail", "broken", "build_harness.sh", ec)), 1)


class VerdictScopeResolutionTests(unittest.TestCase):
    """A scope more precise than the ledger key still matches its run."""

    def _ctx(self):
        ec = build_execution_context()
        record_run(ec, "gcc -O3 -shared kernel.c", completed=True, call_id="c1")
        record_run(ec, "proxy_eval", completed=True, call_id="c2")
        return ec

    def test_a_scope_longer_than_the_key_still_matches_it(self) -> None:
        ec = self._ctx()
        # Exactly what the session wrote, after VERDICT_DUE told it run="proxy_eval".
        settled = apply_verdict(
            "fail", "the run crashed", "proxy_eval(op='run') OMP=64", ec)
        self.assertEqual([r["command"] for r in settled], ["proxy_eval"])
        self.assertEqual(ec.execution.runs["gcc kernel.c"]["verdict"], "")
        self.assertEqual(ec.execution.runs["gcc kernel.c"]["failures"], 0)

    def test_a_scope_shorter_than_the_key_still_matches_it(self) -> None:
        """The original direction keeps working."""
        ec = self._ctx()
        settled = apply_verdict("fail", "compile error", "gcc", ec)
        self.assertEqual([r["command"] for r in settled], ["gcc -O3 -shared kernel.c"])

    def test_a_scope_that_names_nothing_still_addresses_everything(self) -> None:
        """Deliberate, and unchanged: a dropped statement was the worse failure."""
        ec = self._ctx()
        settled = apply_verdict("fail", "something broke", "make -j8", ec)
        self.assertEqual(len(settled), 2)

    def test_and_says_so_rather_than_doing_it_quietly(self) -> None:
        ec = self._ctx()
        events: list[dict] = []
        with event_sink(events.append):
            apply_verdict("fail", "something broke", "make -j8", ec)
        scoped = [e for e in events if e.get("notice") == "verdict_scope"]
        self.assertEqual(len(scoped), 1, events)
        self.assertEqual(scoped[0]["scope"], "make -j8")
        # names what it could have said
        self.assertTrue(any("proxy_eval" in run for run in scoped[0]["outstanding"]))


class VerdictToolTests(unittest.TestCase):
    """The channel itself: a tool call, read through the roles its server declares."""

    TOOL = "some_verdict_tool"

    def _agent(self):
        reg = {self.TOOL: ToolCaps(
            name=self.TOOL,
            capabilities=frozenset({JUDGE}),
            arg_roles={
                "verdict": ("outcome",), "verdict_reason": ("why",), "verdict_scope": ("which",),
            },
        )}
        return types.SimpleNamespace(
            tool_caps=reg,
            normalize_workspace_path=lambda p: p or "",turn=TurnState())

    def _ctx(self):
        ec = build_execution_context()
        ec.edits.dirty_written_files = {"foo.py"}
        ec.edits.code_mutation_started = True
        record_run(ec, "python foo.py", completed=True, call_id="c1")
        return ec

    def _call(self, ec, args, status="ok"):
        observations.record_tool_observation(
            self._agent(), self.TOOL, args, json.dumps({"status": status}), ec,
        )

    def test_the_call_settles_the_run_through_its_declared_roles(self) -> None:
        # Neither the tool name nor its argument names are known to the client.
        ec = self._ctx()
        self._call(ec, {"outcome": "pass", "why": "l2_rel=3e-4", "which": ""})
        self.assertEqual(ec.execution.runs["python foo.py"]["verdict"], "pass")
        self.assertEqual(ec.execution.runs["python foo.py"]["reason"], "l2_rel=3e-4")

    def test_a_shouted_verdict_is_still_a_verdict(self) -> None:
        ec = self._ctx()
        self._call(ec, {"outcome": "PASS", "why": "residual 3e-4", "which": ""})
        self.assertEqual(ec.execution.runs["python foo.py"]["verdict"], "pass")

    def test_a_failed_call_settles_nothing(self) -> None:
        ec = self._ctx()
        self._call(ec, {"outcome": "pass", "why": "x", "which": ""}, status="error")
        self.assertEqual(ec.execution.runs["python foo.py"]["verdict"], "")

    def test_the_settled_row_is_announced_to_the_ui(self) -> None:
        ec = self._ctx()
        events: list[dict] = []
        original = observations.evidence.emit
        observations.evidence.emit = events.append
        try:
            self._call(ec, {"outcome": "fail", "why": "energy grows", "which": ""})
        finally:
            observations.evidence.emit = original
        self.assertEqual(events, [{"type": "verdict", "id": "c1", "verdict": "fail"}])


class VerdictDueHintTests(unittest.TestCase):
    """The just-in-time ask, attached to the run's own result rather than the prompt."""

    def _agent(self, judge_name: str | None = "judge_it"):
        reg = {}
        if judge_name:
            reg[judge_name] = ToolCaps(name=judge_name, capabilities=frozenset({JUDGE}))
        return types.SimpleNamespace(tool_caps=reg, turn=TurnState())

    def _ctx(self, commands):
        ec = build_execution_context()
        for command in commands:
            record_run(ec, command, completed=True)
        return ec

    def test_a_newly_opened_run_is_asked_about_by_the_declared_tool_name(self) -> None:
        hint = executor._build_verdict_due_hint(
            self._agent(), self._ctx(["python foo.py"]), set(),
        )
        self.assertIn("VERDICT_DUE", hint)
        self.assertIn("judge_it", hint)
        self.assertIn("python foo.py", hint)

    def test_a_run_that_was_already_open_is_not_asked_about_again(self) -> None:
        ec = self._ctx(["python foo.py"])
        self.assertEqual(
            executor._build_verdict_due_hint(self._agent(), ec, {"python foo.py"}), "",
        )

    def test_no_judging_tool_connected_means_nothing_to_ask_for(self) -> None:
        hint = executor._build_verdict_due_hint(
            self._agent(judge_name=None), self._ctx(["python foo.py"]), set(),
        )
        self.assertEqual(hint, "")


class BlockedVerdictTests(unittest.TestCase):
    """`blocked` re-imputes a red exit; it never argues with the exit code itself."""

    def _failed(self, command="make", **kw):
        ec = build_execution_context()
        ec.edits.dirty_written_files = {"solver.c"}
        ec.edits.code_mutation_started = True
        record_run(ec, command, completed=False, **kw)
        ec.execution.runs[command]["failures"] = 2
        return ec

    def test_it_returns_the_repair_budget_and_leaves_the_run_red(self) -> None:
        ec = self._failed()
        settled = apply_verdict("blocked", "no configured build tree here", "", ec)
        run = ec.execution.runs["make"]
        self.assertEqual([r["command"] for r in settled], ["make"])
        self.assertEqual(run["failures"], 0)
        self.assertEqual(run["blocked"], "no configured build tree here")
        # The machine saw a red exit and that stands: nothing here reads as a success.
        self.assertFalse(run["completed"])
        self.assertEqual(run["verdict"], "blocked")

    def test_it_addresses_failed_runs_not_outstanding_ones(self) -> None:
        # The two sets are disjoint by construction, so a green run awaiting a reading is
        # never swept up by a statement about a wall.
        ec = self._failed()
        record_run(ec, "pytest -q", completed=True)
        apply_verdict("blocked", "cmake is absent", "", ec)
        self.assertEqual(ec.execution.runs["pytest -q"]["verdict"], "")
        self.assertEqual(ec.execution.runs["make"]["verdict"], "blocked")

    def test_it_cannot_rescue_a_completed_run(self) -> None:
        ec = build_execution_context()
        record_run(ec, "pytest -q", completed=True)
        self.assertEqual(apply_verdict("blocked", "excuse", "", ec), [])
        self.assertEqual(ec.execution.runs["pytest -q"]["verdict"], "")

    def test_a_scope_naming_nothing_still_speaks_for_every_failed_run(self) -> None:
        ec = self._failed()
        record_run(ec, "cmake --build .", completed=False)
        apply_verdict("blocked", "no toolchain", "nonesuch", ec)
        self.assertEqual(
            {c for c, r in ec.execution.runs.items() if r["blocked"]},
            {"make", "cmake --build ."},
        )

    def test_it_closes_the_advisory_axis_like_unknown(self) -> None:
        ec = self._failed()
        apply_verdict("blocked", "no configured build tree here", "", ec)
        self.assertTrue(ec.execution.exercise_advice_closed)

    def test_a_blocked_run_leaves_the_repair_release_reachable(self) -> None:
        # failed_runs excludes it: left in, its permanent `failures == 0` would hold the
        # "every failure is spent" release below its threshold for the rest of the query.
        from mimir.client.context.execution_context import failed_runs

        ec = self._failed()
        apply_verdict("blocked", "no toolchain", "", ec)
        self.assertEqual(failed_runs(ec), {})


class ImputationDueHintTests(unittest.TestCase):
    """The mirror ask, on the failing result: a red exit says nothing about whose fault."""

    def _agent(self, judge_name: str | None = "judge_it"):
        reg = {}
        if judge_name:
            reg[judge_name] = ToolCaps(name=judge_name, capabilities=frozenset({JUDGE}))
        return types.SimpleNamespace(tool_caps=reg, turn=TurnState())

    def _ctx(self, command="make", completed=False):
        ec = build_execution_context()
        record_run(ec, command, completed=completed)
        return ec

    def test_a_newly_failed_run_is_asked_who_it_belongs_to(self) -> None:
        hint = executor._build_imputation_hint(self._agent(), self._ctx(), set())
        self.assertIn("IMPUTATION_DUE", hint)
        self.assertIn("judge_it", hint)
        self.assertIn("blocked", hint)
        self.assertIn("make", hint)

    def test_it_is_silent_with_no_judging_tool_connected(self) -> None:
        # Nothing to ask for: the alternative it offers would name no tool.
        self.assertEqual(
            executor._build_imputation_hint(self._agent(None), self._ctx(), set()), "",
        )

    def test_a_green_run_is_not_asked_about_here(self) -> None:
        # That half is VERDICT_DUE's; the two never fire on the same result.
        self.assertEqual(
            executor._build_imputation_hint(
                self._agent(), self._ctx(completed=True), set()), "",
        )

    def test_a_failure_already_seen_is_not_asked_about_twice(self) -> None:
        ec = self._ctx()
        self.assertEqual(
            executor._build_imputation_hint(self._agent(), ec, {"make"}), "",
        )


if __name__ == "__main__":
    unittest.main()
