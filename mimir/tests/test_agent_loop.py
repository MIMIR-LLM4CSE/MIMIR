"""Unit coverage for the agent loop: ``_maybe_compact_intra_query``, ``post_dispatch_inject``,
``finalize_answer``, ``PlanLoop`` and the non-interactive ``run_agent_query``, driven
through the real ``stream_chat`` with a ``ScriptedBackend``.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
import types
import unittest
from unittest.mock import patch

import mimir.client.query_engine.dispatch.execution as dispatch_execution
from mimir.client.protocol.messages import IMAGE_TOKEN_ESTIMATE
from mimir.client.protocol.tool_call import written_form
from mimir.client.protocol.event_sink import event_sink as capture_events
import mimir.client.query_engine.agent_loop as agent_loop_module
import mimir.client.ui.ws.worker.usage as usage_module
import mimir.client.query_engine.streaming as streaming_module
import mimir.client.query_engine.history as history_module
import mimir.client.query_engine.finalize as finalize_module
import mimir.client.query_engine.dispatch as dispatch_module
import mimir.client.query_engine.plan_loop as plan_loop_module
import mimir.client.protocol.event_sink as event_sink_module
from mimir.client.tools.capabilities import (
    EDIT,
    PLAN_BLOCKED,
    PLAN_READONLY,
    TASK_PLANNING,
    ToolCaps,
)
from mimir.client.config.limits import (
    AGENT_EMPTY_TURN_RETRIES, HARD_REPEAT_LIMIT, PLAN_EXPLORE_MAX_TURNS,
)
from mimir.tests.support.context import build_execution_context
from mimir.client.core.settings import normalize_mode
from mimir.client.guardrails.observations import Call
from mimir.client.guardrails.observations.plan import todo_flags
from mimir.client.protocol.tool_call import as_dict
from mimir.client.tool_execution.normalizer import make_hashable
from mimir.client.protocol.tool_call import normalize_arguments
from mimir.client.agent_core import MimirAgent
from mimir.tests.support.backend import ScriptedBackend
import mimir.client.query_engine.loop_base as loop_base_module
import mimir.client.query_engine.turn as turn_module
from mimir.tests.support.loops import as_loop_run, run_plan
from mimir.client.core.turn_state import TurnState
from mimir.client.context.carry import CarryContext
from mimir.client.guardrails.nudges import messages as nudge_messages
from mimir.tests.support.agents import FakeAgent, fake_agent, lent


def _reminder_calls(backend, text: str) -> list[int]:
    """Indices of the backend calls whose prompt carried the reminder *text*.

    A reminder lives for one call, so the calls carrying it count its injections.
    """
    return [i for i, c in enumerate(backend.calls)
            if any(m.get("content") == text for m in c["messages"])]


def _reminder_calls_containing(backend, fragment: str) -> list[int]:
    """Like :func:`_reminder_calls`, matching a substring of a user turn."""
    return [i for i, c in enumerate(backend.calls)
            if any(m.get("role") == "user" and fragment in str(m.get("content", ""))
                   for m in c["messages"])]


def _tool_call(name: str, args: str = "{}", call_id: str = "1") -> dict:
    return {"id": call_id, "function": {"name": name, "arguments": args}}


# A minimal live registry classifying the checklist tool, mirroring what
# connect_server builds from the todo server's self-declared caps: a TASK_PLANNING
# tool whose `plan_steps` arg-role marks it as the ordered-steps checklist.
# `todo_set_plan` carries the same TASK_PLANNING capability with NO plan_steps role:
# it is the prose plan document, the thing the user actually reads and approves. Both
# forms must be in the registry or plan-mode tests cannot see the case where a model
# records its plan in prose and never produces the checklist.
_CHECKLIST_CAPS = {
    "todo_write": ToolCaps(
        name="todo_write",
        capabilities=frozenset({TASK_PLANNING}),
        arg_roles={"plan_steps": ("steps",)},
    ),
    "todo_set_plan": ToolCaps(
        name="todo_set_plan",
        capabilities=frozenset({TASK_PLANNING}),
        arg_roles={"plan_title": ("title",)},
    ),
}


def _record_plan_flags(tool_calls, agent, execution_context) -> None:
    """Set the plan flags a real dispatch would, through the production observer."""
    for tc in tool_calls:
        name = as_dict(as_dict(tc).get("function", {})).get("name", "")
        todo_flags(Call(
            agent=agent, tool_name=name, status="ok", execution_context=execution_context,
        ))


class MaybeCompactIntraQueryTests(unittest.TestCase):
    def _messages(self, n_middle: int) -> list[dict]:
        msgs = [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "U"},
        ]
        msgs += [{"role": "assistant", "content": f"m{i}"} for i in range(n_middle)]
        msgs += [{"role": "assistant", "content": f"tail{i}"} for i in range(4)]
        return msgs

    def test_compacts_middle_when_over_budget(self) -> None:
        messages = self._messages(n_middle=4)  # 10 total → middle = messages[2:-4]
        original_head = messages[:2]
        original_tail = messages[-4:]

        def compacted(middle):
            return [{"role": "assistant", "content": "SUMMARY"}]
        with patch.object(history_module, "_INTRA_QUERY_COMPACT_TOKENS", 1):
            history_module._maybe_compact_intra_query(
                messages, "S", build_execution_context(), compacted, token_counter=len,
            )

        self.assertEqual(messages[:2], original_head)
        self.assertEqual(messages[-4:], original_tail)
        self.assertEqual(messages[2:-4], [{"role": "assistant", "content": "SUMMARY"}])

    def test_noop_under_budget(self) -> None:
        messages = self._messages(n_middle=4)
        snapshot = [dict(m) for m in messages]
        called = {"n": 0}

        def _compact(middle):
            called["n"] += 1
            return []

        # Huge budget → never triggers; compact_fn must not be called.
        with patch.object(history_module, "_INTRA_QUERY_COMPACT_TOKENS", 10**9):
            history_module._maybe_compact_intra_query(
                messages, "S", {}, _compact, token_counter=len,
            )
        self.assertEqual(messages, snapshot)
        self.assertEqual(called["n"], 0)

    def test_noop_when_too_few_messages(self) -> None:
        messages = self._messages(n_middle=1)  # 7 total < 8 → never compacts
        snapshot = [dict(m) for m in messages]
        with patch.object(history_module, "_INTRA_QUERY_COMPACT_TOKENS", 1):
            history_module._maybe_compact_intra_query(
                messages, "S", {}, lambda m: [{"role": "assistant", "content": "X"}],
                token_counter=len,
            )
        self.assertEqual(messages, snapshot)

    def test_noop_when_no_compact_fn(self) -> None:
        messages = self._messages(n_middle=4)
        snapshot = [dict(m) for m in messages]
        history_module._maybe_compact_intra_query(messages, "S", build_execution_context(), None, token_counter=len)
        self.assertEqual(messages, snapshot)

    def test_newest_step_kept_with_its_calls(self) -> None:
        """A last step of five calls keeps its assistant turn: no result is stranded."""
        calls = [{"id": f"c{i}", "type": "function",
                  "function": {"name": "read_file", "arguments": "{}"}} for i in range(5)]
        last = {"role": "assistant", "content": "", "tool_calls": calls}
        results = [{"role": "tool", "tool_call_id": f"c{i}", "content": f"r{i}"} for i in range(5)]
        messages = self._messages(n_middle=4)[:-4] + [last, *results]
        with patch.object(history_module, "_INTRA_QUERY_COMPACT_TOKENS", 1):
            history_module._maybe_compact_intra_query(
                messages, "S", build_execution_context(),
                lambda m: [{"role": "user", "content": "SUMMARY"}], token_counter=len,
            )
        self.assertEqual(messages[-6:], [last, *results])
        self.assertEqual(messages[2], {"role": "user", "content": "SUMMARY"})

    def test_opening_message_never_summarised(self) -> None:
        """The query's own message stays verbatim; the steps after it are summarised."""
        opening = {"role": "user", "content": "the task"}
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "old"},
                    {"role": "assistant", "content": "old answer"}, opening,
                    *[{"role": "assistant", "content": f"step{i}" * 5} for i in range(4)],
                    *[{"role": "assistant", "content": f"tail{i}"} for i in range(4)]]
        with patch.object(history_module, "_INTRA_QUERY_COMPACT_TOKENS", 1):
            history_module._maybe_compact_intra_query(
                messages, "S", build_execution_context(),
                lambda m: [{"role": "user", "content": "SUMMARY"}], token_counter=len,
                opening=opening,
            )
        self.assertIs(messages[3], opening)
        self.assertEqual(messages[4], {"role": "user", "content": "SUMMARY"})
        self.assertEqual(len(messages), 9)


class CommitmentTests(unittest.TestCase):
    """A turn that started its checklist and stopped is not a discovery turn."""

    def _checklist(self, text: str):
        d = tempfile.mkdtemp()
        fp = os.path.join(d, "todo_list.md")
        self.addCleanup(lambda: (os.remove(fp), os.rmdir(d)))
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(text)
        return build_execution_context(todo_written=True, todo_file_path=fp,
                                       dirty_written_files=set(), code_mutation_started=False)

    def _started(self):
        return self._checklist("- [x] read the solver\n- [ ] edit solver.py\n- [ ] edit boundaries.py\n")

    def test_a_started_checklist_is_a_commitment(self):
        from mimir.client.guardrails.workflow import turn_made_commitments
        self.assertTrue(turn_made_commitments(self._started()))

    def test_a_discovery_turn_is_still_exempt(self):
        from mimir.client.guardrails.workflow import turn_made_commitments
        self.assertFalse(turn_made_commitments(build_execution_context(code_mutation_started=False, todo_written=False)))

    def test_a_checklist_proposed_and_not_started_is_no_commitment(self):
        # A turn may set out a plan and stop to ask; it is held to it once it starts.
        from mimir.client.guardrails.workflow import turn_made_commitments
        self.assertFalse(turn_made_commitments(self._checklist("- [ ] one\n- [ ] two\n")))

    def test_open_required_steps_are_unhonoured(self):
        from mimir.client.guardrails.workflow import unhonoured_commitments
        self.assertTrue(unhonoured_commitments(self._started()))

    def test_nothing_promised_means_nothing_outstanding(self):
        from mimir.client.guardrails.workflow import unhonoured_commitments
        self.assertFalse(unhonoured_commitments(build_execution_context(code_mutation_started=False, todo_written=False)))

    def test_the_empty_turn_advice_stops_offering_the_exit(self):
        from mimir.client.guardrails.nudges.messages import empty_turn_retry_message
        owed = empty_turn_retry_message(self._started())
        self.assertNotIn("or write the answer", owed)
        self.assertIn("do the next piece of the work", owed)
        self.assertIn("or write the answer", empty_turn_retry_message(self._started(), waiting=True))
        free = empty_turn_retry_message(build_execution_context())
        self.assertIn("or write the answer", free)


class PostDispatchInjectTests(unittest.TestCase):
    def test_the_end_of_the_denial_ladder_is_said_once(self) -> None:
        ec = build_execution_context(
            denied_tool_calls=[{"tool": "bash_run", "scope": "bash:bash_run:pip install"}],
            denial_history=[{"tool": "bash_run", "scope": "bash:bash_run:pip install",
                             "kind": "denied"}] * 3)
        first: list[dict] = []
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), first, ec))
        second: list[dict] = []
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), second, ec))
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_injects_repeat_corrective_and_consumes_alert(self) -> None:
        messages: list[dict] = []
        ec = build_execution_context(repeat_alert=("code_check_file", 2))
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), messages, ec))
        self.assertIsNone(ec.nudges.repeat_alert)          # consumed
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")
        self.assertIn("failed 2 times", messages[0]["content"])

    def _refusals(self, times: int) -> dict:
        return build_execution_context(denial_history=[
            {"tool": "bash_run", "scope": "bash:bash_run:pip install", "kind": "denied"}
        ] * times)

    def test_end_of_the_denial_ladder_stops_the_model_mid_loop(self) -> None:
        # The nudge layer only fires when the model stops calling tools — and a model
        # that has been told to hand back and hasn't is, by definition, still calling
        # them. This is the only channel that reaches it.
        messages: list[dict] = []
        ec = self._refusals(3)
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), messages, ec))
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")
        self.assertIn("refused this repeatedly", messages[0]["content"])
        self.assertIn("bash:bash_run:pip install", messages[0]["content"])

        # Said once. Repeating "stop" every step would crowd out the model's own
        # closing summary, which is the thing we actually want it to produce.
        messages.clear()
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), messages, ec))
        self.assertEqual(messages, [])

    def test_a_refusal_short_of_the_ladder_does_not_stop_the_model(self) -> None:
        messages: list[dict] = []
        asyncio.run(dispatch_module.post_dispatch_inject(fake_agent(), messages, self._refusals(2)))
        self.assertEqual(messages, [])


class FinalizeAnswerTests(unittest.TestCase):
    def _agent(self):
        carry = {"n": 0}
        agent = fake_agent(
            tool_owner={},
            run_tool=lambda *a, **k: "{}",
            carry=types.SimpleNamespace(
                update=lambda ec: carry.__setitem__("n", carry["n"] + 1)),
            turn=TurnState())
        return agent, carry

    def test_annotates_and_saves_carry(self) -> None:
        agent, carry = self._agent()
        ec = build_execution_context(dirty_written_files={"a.py", "b.cu"})
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]

        result = asyncio.run(
            loop_base_module.finalize_answer(
                agent, "q", "Done.", ec, messages, logger=None,
            )
        )

        self.assertTrue(result.startswith("Done."))
        self.assertIn("Verification ledger", result)
        self.assertIn("a.py", result)
        self.assertIn("b.cu", result)
        # Neither file was validated, so the ledger says so rather than merely
        # listing them (the old "[Files written this query: …]" behaviour).
        self.assertIn("not checked", result)
        self.assertEqual(carry["n"], 1)                      # carry context saved
        self.assertEqual(agent.turn.last_full_messages, messages[1:])  # system stripped

    def test_the_turn_boundary_survives_a_rewrite_of_the_prefix(self) -> None:
        """The index is resolved by identity, so an in-turn rewrite of the list (eviction,
        summary) cannot shift it.
        """
        agent, _ = self._agent()
        opening = {"role": "user", "content": "the turn's own query"}
        messages = [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "older"},
            {"role": "assistant", "content": "[Context summary — 40 compacted]"},
            opening,
            {"role": "assistant", "content": "done"},
        ]
        agent.turn.opening_message = opening
        start = finalize_module._turn_start_index(agent, messages)
        # messages[1:] is what the front-end sees; the turn's own work starts after
        # the opening message, which sits at index 2 there.
        self.assertEqual(start, 3)
        exposed = messages[1:]
        self.assertIs(exposed[start - 1], opening)      # the boundary sits just after it
        self.assertEqual([m["content"] for m in exposed[start:]], ["done"])

    def test_a_turn_whose_opening_was_summarized_away_has_no_boundary(self) -> None:
        """Compaction can swallow a long turn's own start. Saying None beats guessing."""
        agent, _ = self._agent()
        agent.turn.opening_message = {"role": "user", "content": "gone"}
        messages = [{"role": "system", "content": "S"},
                    {"role": "assistant", "content": "[Context summary — 90 compacted]"}]
        self.assertIsNone(finalize_module._turn_start_index(agent, messages))

    def test_an_equal_message_is_not_the_opening_message(self) -> None:
        """Identity, not equality: two turns can carry byte-identical wake messages.

        The session this came from had exactly that — the same background-job wake
        text delivered twice — and matching on content would pick the wrong one.
        """
        agent, _ = self._agent()
        opening = {"role": "user", "content": "job J1 finished"}
        twin = {"role": "user", "content": "job J1 finished"}
        agent.turn.opening_message = opening
        messages = [{"role": "system", "content": "S"}, twin,
                    {"role": "assistant", "content": "a"}, opening,
                    {"role": "assistant", "content": "done"}]
        self.assertEqual(finalize_module._turn_start_index(agent, messages), 3)

    def test_no_annotation_when_nothing_written(self) -> None:
        agent, _ = self._agent()
        result = asyncio.run(
            loop_base_module.finalize_answer(
                agent, "q", "Nothing changed.", build_execution_context(dirty_written_files=set()),
                [{"role": "system", "content": "S"}], logger=None,
            )
        )
        self.assertEqual(result, "Nothing changed.")

    def test_a_checkin_answered_in_a_line_carries_no_ledger(self) -> None:
        # "Job pending, nothing to act on" came back six times, each under the
        # whole task's ledger. A check-in that acted keeps it.
        from mimir.client.query_engine.jobs.wakes import CHECKIN_HEAD
        agent, _ = self._agent()
        query = f"{CHECKIN_HEAD} Still running in this conversation:\n- '4150' (batch-job): running"
        opening = {"role": "user", "content": query}
        agent.turn.opening_message = opening
        ec = build_execution_context(dirty_written_files={"a.py"})
        said = [{"role": "system", "content": "S"}, opening, {"role": "assistant", "content": "Running."}]
        result = asyncio.run(loop_base_module.finalize_answer(agent, query, "Running.", ec, said, logger=None))
        self.assertEqual(result, "Running.")
        acted = [{"role": "system", "content": "S"}, opening,
                 {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
                 {"role": "tool", "tool_call_id": "1", "content": "{}"},
                 {"role": "assistant", "content": "OOM: resubmitted."}]
        result = asyncio.run(loop_base_module.finalize_answer(agent, query, "OOM.", ec, acted, logger=None))
        self.assertIn("Verification ledger", result)

    def test_no_memory_is_written_on_the_models_behalf(self) -> None:
        """Writing memory is the model's call, made during the run.

        A note stored at every exit where the query said "remember" doubled what the
        model had already written, so the exit funnel calls no tool at all.
        """
        agent, _ = self._agent()
        calls: list = []
        agent.tool_owner = {"memory_add": "memory"}
        agent.run_tool = lambda *a, **k: calls.append(a) or "{}"
        asyncio.run(
            loop_base_module.finalize_answer(
                agent, "remember that the project uses pytest", "Noted.",
                build_execution_context(dirty_written_files={"a.py"}),
                [{"role": "system", "content": "S"}], logger=None,
            )
        )
        self.assertEqual(calls, [])


class PlanModeContextBudgetTests(unittest.TestCase):
    """Plan mode enforces the context budget before each model call, like the agent loop."""

    def test_the_history_is_bounded_before_the_call(self) -> None:
        backend = ScriptedBackend([{"content": "Here is the plan."}])
        # One fetched document that alone outweighs the whole budget.
        blob = "x" * (4 * (200_000 + 50_000))
        messages = [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "plan it"},
            {"role": "assistant", "content": "fetching"},
            {"role": "tool", "tool_call_id": "c1", "content": blob},
            {"role": "assistant", "content": "read it"},
            {"role": "assistant", "content": "t1"},
            {"role": "assistant", "content": "t2"},
            {"role": "assistant", "content": "t3"},
            {"role": "assistant", "content": "t4"},
        ]
        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS),
            compact_messages=lambda middle: [{"role": "assistant", "content": "SUMMARY"}],turn=TurnState())

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages,
                    execution_context=build_execution_context(),
                    max_steps=1, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        sent = backend.calls[0]["messages"]
        self.assertNotIn(blob, [m.get("content") for m in sent])
        self.assertLess(sum(len(str(m.get("content", ""))) for m in sent), len(blob))


class RunPlanModeTests(unittest.TestCase):
    """Past the explore phase: each context starts with a file read."""

    def test_emits_plan_then_delivers_answer(self) -> None:
        # Step 1: model records the plan document. Step 2: no tool calls → content is the answer.
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "Here is the plan.")
        # After todo_write the loop appends the deliver-answer nudge.
        self.assertTrue(_reminder_calls_containing(backend, "final answer"))
        self.assertEqual(len(backend.calls), 2)

    def test_plan_mode_delivers_the_repeated_call_corrective(self) -> None:
        """Plan mode turns a staged ``_repeat_alert`` into a reminder, as the agent loop does."""
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        context = build_execution_context(read_files={"a.py"})
        dispatches = []

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)
            dispatches.append(1)
            if len(dispatches) == 1:
                # Exactly what the real dispatch records on the second identical failure.
                execution_context.nudges.repeat_alert = ("github_get_file", 2)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=context,
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        # The corrective reached the model on the call right after the failing dispatch.
        self.assertEqual(
            _reminder_calls_containing(backend, "failed 2 times with identical arguments"),
            [1],
        )
        # And it was consumed, so it cannot resurface in a later mode.
        self.assertIsNone(context.nudges.repeat_alert)

    def test_replaying_the_plan_forever_is_cut_short(self) -> None:
        # Regression: with the plan already recorded, some models keep re-reading /
        # re-writing it and echoing its text every turn. A turn that calls tools never
        # reached the delivery branch, so the loop parroted until max_steps and the
        # user never got the approval prompt. Past the post-record budget the calls
        # are dropped and the plan is delivered.
        parrot = {"content": "Here is the plan.", "tool_calls": [_tool_call("todo_read_plan")]}
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            parrot, parrot, parrot, parrot, parrot,
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=30, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "Here is the plan.")
        # todo_write + the 2 tolerated post-record turns + the one that gets cut short.
        self.assertEqual(len(backend.calls), 2 + plan_loop_module._PLAN_POST_RECORD_TOOL_TURNS)
        # The dropped calls were answered so the model knows why, and the repeated
        # deliver nudge escalated instead of being sent verbatim over and over.
        self.assertTrue(any(
            m["role"] == "tool" and "already recorded" in m["content"] for m in messages
        ))
        self.assertTrue(_reminder_calls(backend, nudge_messages.PLAN_DELIVER_ANSWER_FIRM))

    def test_checklist_call_is_blocked_in_plan_mode(self) -> None:
        # The ordered checklist belongs to the execution that follows approval, so a
        # model that calls the plan_steps-carrying tool in plan mode has its call
        # dropped and is told why — and that call never counts as a recorded plan.
        backend = ScriptedBackend([
            {"content": "", "tool_calls": [_tool_call("todo_write")]},
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        dispatched: list = []

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            dispatched.extend(
                as_dict(as_dict(tc).get("function", {})).get("name", "") for tc in tool_calls
            )
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages,
                    execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "Here is the plan.")
        self.assertEqual(dispatched, ["todo_set_plan"])
        self.assertTrue(any(
            m["role"] == "tool" and "approved the plan" in m["content"] for m in messages
        ))

    def test_each_call_says_what_it_costs_the_context(self) -> None:
        """Counted on the result as the history holds it, after the bound."""
        agent = types.SimpleNamespace(
            thinking_depth="off", context_mode="", intra_query_compaction=False,
            max_context_tokens=0, max_answer_tokens=0)
        loop = loop_base_module.StepLoop(types.SimpleNamespace(
            agent=agent, messages=[], execution_context=None, thinking=False,
            count_tokens=len), "agent", "")
        calls = [_tool_call("read", '{"path": "a"}'), _tool_call("unrun", call_id="2")]
        events: list[dict] = []
        with capture_events(events.append):
            loop.report_call_tokens(calls[:1], [
                {"role": "tool", "tool_call_id": calls[0]["id"], "content": "bounded",
                 "images": ["png"]}])
            loop.report_call_tokens(calls[1:], [])
        self.assertEqual(events, [{
            "type": "tool_tokens", "id": calls[0]["id"],
            "call": len('read{"path": "a"}'), "result": len("bounded") + IMAGE_TOKEN_ESTIMATE}])

    def test_reasoning_is_counted_by_the_backend_s_tokenizer(self) -> None:
        backend = ScriptedBackend(tokenize=lambda _model, text: 3)
        with patch.object(usage_module, "get_backend", lambda: backend):
            usage = usage_module.Usage(lambda: "m", lambda: None, lambda: None)
            self.assertEqual(usage.count_tokens("a thought far longer than three tokens"), 3)

    def test_a_call_is_counted_as_written(self) -> None:
        self.assertEqual(written_form({"name": "run", "arguments": {"doing": "vérifie"}}),
                         'run{"doing": "vérifie"}')
        self.assertEqual(written_form({"name": "run", "arguments": '{"a":1}'}), 'run{"a":1}')

    def test_prose_plan_alone_is_recorded_and_delivered(self) -> None:
        # Regression (the wave2d plan-mode hang): the model records its plan as the
        # prose document, which is now the only form plan mode produces. The loop used
        # to decide "is a plan recorded" by re-deriving it from tool names, counting
        # only the plan_steps-carrying checklist, so it kept telling a model whose plan
        # was on disk that it had "not yet recorded a plan" — which the model answered
        # by rewriting that same document, until max_steps, with nothing delivered.
        prose = {"content": "", "tool_calls": [_tool_call("todo_set_plan")]}
        backend = ScriptedBackend([prose, prose, prose, prose, prose, prose])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages,
                    execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=30, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        # Bounded by the post-record budget, not by max_steps.
        self.assertEqual(len(backend.calls), 2 + plan_loop_module._PLAN_POST_RECORD_TOOL_TURNS)
        # It was never told that it had recorded no plan, nor asked for a checklist.
        self.assertFalse(any(
            m["role"] == "user" and "not yet recorded a plan" in m["content"]
            for m in messages
        ))
        self.assertFalse(any(
            m["role"] == "user" and "checklist" in m["content"] for m in messages
        ))

    def test_stalled_calls_are_dropped_even_with_no_prose(self) -> None:
        # The anti-parroting escape hatch used to require a non-empty answer, so a
        # model emitting tool calls and nothing else — the shape this guard exists
        # for — sailed past it and ran to max_steps.
        parrot = {"content": "", "tool_calls": [_tool_call("todo_read_plan")]}
        backend = ScriptedBackend([
            {"content": "", "tool_calls": [_tool_call("todo_set_plan")]},
            parrot, parrot, parrot, parrot, parrot,
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages,
                    execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=30, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(len(backend.calls), 2 + plan_loop_module._PLAN_POST_RECORD_TOOL_TURNS)
        self.assertTrue(any(
            m["role"] == "tool" and "already recorded" in m["content"] for m in messages
        ))

    def test_prose_without_plan_is_nudged_not_accepted(self) -> None:
        # A no-tool-call turn before any plan is recorded must NOT be accepted as
        # the answer: the model narrated a plan as prose instead of calling the
        # plan tool. The loop nudges it to record the plan, and only accepts
        # the answer once the plan document has actually been written.
        backend = ScriptedBackend([
            {"content": "Here's what I'd do: step 1, step 2."},          # prose, no plan
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        # The prose turn was not accepted; the plan was recorded and delivered.
        self.assertEqual(result, "Here is the plan.")
        self.assertTrue(_reminder_calls_containing(backend, "not yet recorded a plan"))
        self.assertEqual(len(backend.calls), 3)

    def test_accept_switches_to_agent_mode(self) -> None:
        # Plan recorded + delivered, user accepts → switch to agent mode and hand
        # off to the agent loop, executing the approved plan to completion.
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        captured: dict = {}

        async def _fake_agent_loop(**kwargs):
            captured.update(kwargs)
            return "executed"

        async def _build_system(active_mode: str) -> str:
            return f"SYS::{active_mode}"

        mode_calls: list = []
        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS),
            request_user_question=lambda qs: {"answers": [{"selected": [plan_loop_module._PLAN_ACCEPT], "other_text": None}]},
            build_system_content=_build_system,
            apply_setting=lambda name, v: mode_calls.append(v),turn=TurnState())
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(agent_loop_module.AgentLoop, "run", as_loop_run(_fake_agent_loop)):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "executed")
        self.assertEqual(captured["active_mode"], "agent")
        self.assertEqual(captured["system_content"], "SYS::agent")
        # The agent's mode is flipped globally so the switch applies everywhere.
        self.assertEqual(mode_calls, ["agent"])
        # The system message was rewritten for agent mode and the execute nudge added.
        self.assertEqual(messages[0]["content"], "SYS::agent")
        self.assertTrue(any(
            m["role"] == "user" and "APPROVED" in m["content"] for m in messages
        ))

    def test_revise_loops_back_then_accepts(self) -> None:
        # User requests changes → the plan is reworked (new todo_write) and
        # re-presented; the second review accepts and hands off to agent mode.
        backend = ScriptedBackend([
            {"content": "plan v1", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is plan v1."},   # review #1 → revise
            {"content": "plan v2", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is plan v2."},   # review #2 → accept
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _fake_agent_loop(**kwargs):
            return "executed"

        async def _build_system(active_mode: str) -> str:
            return f"SYS::{active_mode}"

        calls = {"n": 0}

        def _ask(questions):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"answers": [{"selected": [], "other_text": "add an error-handling step"}]}
            return {"answers": [{"selected": [plan_loop_module._PLAN_ACCEPT], "other_text": None}]}

        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS),
            request_user_question=_ask, build_system_content=_build_system,turn=TurnState())
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(agent_loop_module.AgentLoop, "run", as_loop_run(_fake_agent_loop)):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "executed")
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(backend.calls), 4)
        # The user's requested change was folded into the revision nudge.
        self.assertTrue(any(
            m["role"] == "user" and "add an error-handling step" in m["content"]
            for m in messages
        ))

    def test_revision_stays_in_the_same_plan_document(self) -> None:
        # The plan store names a document after its title, so a re-titled revision
        # would create a second plan: the user keeps reading the draft they sent
        # back, and two documents compete to be the one that gets executed. The
        # title of the document under review is reimposed on every revision.
        backend = ScriptedBackend([
            {"content": "plan v1", "tool_calls": [
                _tool_call("todo_set_plan", '{"text": "v1", "title": "Refactor state dir"}')]},
            {"content": "Here is plan v1."},   # review #1 → revise
            {"content": "plan v2", "tool_calls": [
                _tool_call("todo_set_plan", '{"text": "v2", "title": "Refactor state dir (revised)"}')]},
            {"content": "Here is plan v2."},   # review #2 → accept
        ])
        dispatched: list[dict] = []

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            for tc in tool_calls:
                fn = as_dict(as_dict(tc).get("function", {}))
                dispatched.append(dict(normalize_arguments(fn.get("arguments") or {})))
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _fake_agent_loop(**kwargs):
            return "executed"

        async def _build_system(active_mode: str) -> str:
            return f"SYS::{active_mode}"

        calls = {"n": 0}

        def _ask(questions):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"answers": [{"selected": [], "other_text": "add an error-handling step"}]}
            return {"answers": [{"selected": [plan_loop_module._PLAN_ACCEPT], "other_text": None}]}

        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS),
            request_user_question=_ask, build_system_content=_build_system,turn=TurnState())
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(agent_loop_module.AgentLoop, "run", as_loop_run(_fake_agent_loop)):
            asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual([a["title"] for a in dispatched],
                         ["Refactor state dir", "Refactor state dir"])
        # Only the title is pinned — the revised body is written unchanged.
        self.assertEqual([a["text"] for a in dispatched], ["v1", "v2"])

    def test_reject_stops_without_executing(self) -> None:
        # User rejects the plan: no hand-off to agent mode, no re-planning — the
        # loop stops immediately with the "nothing was executed" answer.
        backend = ScriptedBackend([
            {"content": "plan v1", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is plan v1."},   # review → reject
        ])

        async def _plan_dispatch(tool_calls, agent, messages, execution_context, *, bound):
            _record_plan_flags(tool_calls, agent, execution_context)

        async def _finalize(agent, query, answer, execution_context, messages, logger):
            return answer

        async def _fake_agent_loop(**kwargs):
            raise AssertionError("agent loop must not run on a rejected plan")

        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS),
            request_user_question=lambda qs: {
                "answers": [{"selected": [plan_loop_module._PLAN_REJECT], "other_text": None}]
            },turn=TurnState())
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "plan it"}]

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize), \
             patch.object(agent_loop_module.AgentLoop, "run", as_loop_run(_fake_agent_loop)):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=build_execution_context(read_files={"a.py"}),
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, nudge_messages.PLAN_REJECTED_ANSWER)
        self.assertEqual(len(backend.calls), 2)
        self.assertTrue(any(
            m["role"] == "user" and "REJECTED" in m["content"] for m in messages
        ))

    def _explore_phase_run(self, *, backend, query, agent, messages, max_steps=20, reads=(),
                           read_on_call=1):
        """Run plan mode counting how many times its tool list was built.

        ``reads`` are the files the fake dispatch credits on its ``read_on_call``-th
        call, standing in for the model reading code: what flips the phase is the
        execution context, exactly as in production.
        """
        builds: list[int] = []
        dispatched: list[int] = []

        def _tools(tools, caps):
            builds.append(1)
            return []

        async def _plan_dispatch(tool_calls, agent_, messages_, execution_context, *, bound):
            dispatched.append(1)
            if reads and len(dispatched) >= read_on_call and not execution_context.discovery.read_files:
                execution_context.discovery.read_files = set(reads)
                execution_context.discovery.searched = True
            _record_plan_flags(tool_calls, agent_, execution_context)

        async def _finalize(agent_, query_, answer, execution_context, messages_, logger):
            return answer

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(plan_loop_module, "tools_for_plan_mode", _tools), \
             patch.object(loop_base_module, "dispatch_tool_calls", _plan_dispatch), \
             patch.object(loop_base_module, "finalize_answer", _finalize):
            result = asyncio.run(
                run_plan(
                    agent=agent, query=query, messages=messages,
                    execution_context=build_execution_context(), max_steps=max_steps,
                    thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )
        return result, len(builds)

    def test_plan_tool_waits_until_the_code_is_read(self) -> None:
        # The cause of the "plan to explore" plan: the document tool was usable from
        # turn 1 under a nudge calling the plan mandatory, so recording a survey
        # checklist was the cheapest way out. The tool refuses a plan until the model
        # has read a file, and the nudge asks for the exploration rather than the plan.
        backend = ScriptedBackend([
            {"content": "looking", "tool_calls": [_tool_call("read_file_lines")]},
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        query = "refactor the solver in the repo"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]

        result, builds = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages,
            reads=("a.py", "b.py", "c.py"),
        )

        self.assertEqual(result, "Here is the plan.")
        # One list for the whole turn: the phase flips without rebuilding it.
        self.assertEqual(builds, 1)
        explore_at = _reminder_calls(backend, nudge_messages.PLAN_EXPLORE_FIRST)
        record_at = _reminder_calls(backend, nudge_messages.PLAN_TODO_NUDGE_EARLY)
        self.assertTrue(explore_at)
        # And the record nudge never fired while the tool refused a plan.
        self.assertTrue(all(r > explore_at[0] for r in record_at))
        # The same tool list went out at every step.
        self.assertEqual(len({json.dumps(c["tools"]) for c in backend.calls}), 1)

    def test_the_unlock_does_not_press_for_the_document(self) -> None:
        # One read flips the phase. Asking for the plan at once read as "stop reading"
        # one step after the exploration reminder said "keep reading": whether the
        # reading is enough is the model's call, and the document is merely unlocked.
        backend = ScriptedBackend([
            {"content": "looking", "tool_calls": [_tool_call("read_file_lines")]},
            {"content": "looking", "tool_calls": [_tool_call("read_file_lines", '{"p": 2}')]},
            {"content": "looking", "tool_calls": [_tool_call("read_file_lines", '{"p": 3}')]},
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        query = "refactor the solver in the repo"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]

        result, _ = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages,
            reads=("a.py", "b.py", "c.py"),
        )

        self.assertEqual(result, "Here is the plan.")
        self.assertEqual(_reminder_calls(backend, nudge_messages.PLAN_TODO_NUDGE_EARLY), [])

    def test_a_plan_before_the_reading_is_refused_not_recorded(self) -> None:
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "looking", "tool_calls": [_tool_call("read_file_lines")]},
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        query = "refactor the solver in the repo"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]

        result, builds = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages,
            reads=("a.py", "b.py", "c.py"), read_on_call=1,
        )

        self.assertEqual(result, "Here is the plan.")
        self.assertEqual(builds, 1)
        refusals = [m for m in messages if m.get("role") == "tool"
                    and nudge_messages.PLAN_EXPLORE_FIRST.strip()[:40] in str(m.get("content"))]
        self.assertEqual(len(refusals), 1)

    def test_explore_budget_unlocks_the_plan_tool(self) -> None:
        # Escape hatch: some tasks no reading of the workspace could ground. Plan mode
        # must always reach a plan, so the budget unlocks the tool over thin evidence and
        # the model is told to state the gaps rather than paper over them.
        script = [{"content": "looking", "tool_calls": [_tool_call("grep_files")]}] * 12
        script.append({"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]})
        script.append({"content": "Here is the plan."})
        agent = fake_agent(model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS))
        query = "refactor the solver in the repo"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]
        backend = ScriptedBackend(script)

        result, builds = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages,
        )

        self.assertEqual(result, "Here is the plan.")
        # The list is built once for the turn, whatever the phase: no cache break.
        self.assertEqual(builds, 1)
        # Once per throttle window, not once per turn: every acting turn used to carry
        # the same text back, and a user turn between every tool result is itself what
        # teaches one-call-per-turn — including ignoring the fan-out this text asks for.
        every = plan_loop_module._PLAN_NUDGE_EVERY
        self.assertEqual(
            len(_reminder_calls(backend, nudge_messages.PLAN_EXPLORE_FIRST)),
            -(-PLAN_EXPLORE_MAX_TURNS // every),
        )
        self.assertTrue(_reminder_calls(backend, nudge_messages.PLAN_EXPLORE_BUDGET_SPENT))

    def test_a_turn_that_only_talks_is_always_told_why(self) -> None:
        # The throttle covers turns that acted. A turn that only produced prose has that
        # prose discarded, so the reminder is the only thing saying why — throttled, the
        # model would re-emit the same refused draft until the step budget ran out.
        script = [{"content": "here is my plan in prose"}] * 3
        script.append({"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]})
        script.append({"content": "Here is the plan."})
        # enforcement "off" skips the explore phase, so the nudge owed here is the
        # record-the-document one and no read has to be faked to reach it.
        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS), enforcement="off", turn=TurnState())
        query = "add a flag to the solver module"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]
        backend = ScriptedBackend(script)

        result, _ = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages,
        )

        self.assertEqual(result, "Here is the plan.")
        self.assertEqual(
            len(_reminder_calls(backend, nudge_messages.PLAN_TODO_NUDGE_EARLY)), 3)

    def test_explore_phase_skipped_when_enforcement_off(self) -> None:
        # At enforcement "off" the phase gate is disabled outright: the document tool
        # is available from turn 1 and no exploration is demanded.
        backend = ScriptedBackend([
            {"content": "planning", "tool_calls": [_tool_call("todo_set_plan")]},
            {"content": "Here is the plan."},
        ])
        agent = fake_agent(
            model="m", tools=[], tool_caps=dict(_CHECKLIST_CAPS), enforcement="off",turn=TurnState())
        query = "refactor the solver in the repo"
        messages = [{"role": "system", "content": "S"}, {"role": "user", "content": query}]

        result, _ = self._explore_phase_run(
            backend=backend, query=query, agent=agent, messages=messages, max_steps=10,
        )

        self.assertEqual(result, "Here is the plan.")
        self.assertFalse(_reminder_calls(backend, nudge_messages.PLAN_EXPLORE_FIRST))
        self.assertEqual(len(backend.calls), 2)


class RunAgentQueryNonInteractiveTests(unittest.TestCase):
    def _query_agent(self):
        class _QueryAgent(FakeAgent):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__()
                super().__init__(*args, **kwargs)
                self.turn = TurnState()
                self.carry = CarryContext()

            mode = "agent"
            model = "dummy"
            tools = []
            tool_owner = {}
            tool_caps = {}
            thinking_budget = -1

            @staticmethod
            def new_execution_context():
                return MimirAgent.new_execution_context()

            @staticmethod
            def todo_file():
                return ""

            async def build_system_content(self, **kwargs):
                return "system"

            async def run_tool(self, tool, args, execution_context=None, run_auto_validation=True, call_id=""):
                return "{}"



            approvals = types.SimpleNamespace(batch=types.SimpleNamespace(pending=[], flush=lambda: True))


        return _QueryAgent()

    def test_two_step_script_returns_final_answer_without_prompting(self) -> None:
        agent = self._query_agent()

        backend = ScriptedBackend([
            {"content": "working", "tool_calls": [_tool_call("noop")]},
            {"content": "final answer"},
        ])

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(
                turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=5)
            )

        self.assertEqual(result, "final answer")
        self.assertEqual(len(backend.calls), 2)     # tool-call step, then final answer


class ModelCallOffTheLoopTests(RunAgentQueryNonInteractiveTests):
    """A model call blocks for its whole stream; on the loop it held up everything else
    the loop serves (the code map a pick asks for, the panel), until it ended."""

    def test_the_loop_answers_while_the_model_streams(self) -> None:
        import time

        class _Slow(ScriptedBackend):
            def chat(self, *a, **k):
                time.sleep(1.0)
                return super().chat(*a, **k)

        agent = self._query_agent()
        backend = _Slow([{"content": "final answer"}])
        lags: list[float] = []

        async def _ticker(stop: asyncio.Event) -> None:
            while not stop.is_set():
                t = time.monotonic()
                await asyncio.sleep(0.02)
                lags.append(time.monotonic() - t)

        async def _both() -> str:
            stop = asyncio.Event()
            tick = asyncio.ensure_future(_ticker(stop))
            try:
                return await turn_module.run_agent_query(agent=agent, query="q", max_steps=2)
            finally:
                stop.set()
                await tick

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(_both())

        self.assertEqual(result, "final answer")
        self.assertGreater(len(lags), 10)          # the ticker kept running through the call
        self.assertLess(max(lags), 0.5)


class SkillResolutionTests(RunAgentQueryNonInteractiveTests):
    """What a query costs in model calls before its first step, and what /name does.

    No classifier call precedes the query: the model loads a skill itself from the index.
    """

    def _skilled_agent(self):
        agent = self._query_agent()
        agent.skills = {
            "fix-bug": {"description": "repair a defect", "content": "METHOD BODY",
                        "model_invocable": True},
        }
        agent.skill_enabled = lambda name: True
        return agent

    def _run(self, agent, query):
        backend = ScriptedBackend([{"content": "final answer"}])

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(
                turn_module.run_agent_query(agent=agent, query=query, max_steps=5)
            )
        return result, backend

    def test_a_plain_query_spends_no_model_call_choosing_a_skill(self) -> None:
        result, backend = self._run(self._skilled_agent(), "why does the parser crash")
        self.assertEqual(result, "final answer")
        # One call: the step that answered. Not two, which is what a classifier
        # round-trip ahead of the first step would have cost.
        self.assertEqual(len(backend.calls), 1)
        self.assertNotIn("METHOD BODY", backend.calls[0]["messages"][0]["content"])

    def test_an_explicit_slash_command_joins_the_query(self) -> None:
        # In the request it came with: it stays in the conversation for the follow-ups,
        # and the system message the prefix rests on is not rewritten.
        agent = self._skilled_agent()
        _result, backend = self._run(agent, "/fix-bug the parser crashes")
        self.assertEqual(len(backend.calls), 1)
        sent = backend.calls[0]["messages"]
        self.assertNotIn("METHOD BODY", sent[0]["content"])
        query = sent[-1]
        self.assertEqual(query["role"], "user")
        self.assertTrue(query["content"].startswith("/fix-bug the parser crashes"))
        self.assertIn("SKILL CONTEXT (SUBORDINATE)", query["content"])
        self.assertIn("METHOD BODY", query["content"])

    def test_a_slash_anywhere_in_the_query_joins_every_skill_it_names(self) -> None:
        """An explicit request is the user's decision, not the model's: no load_skill."""
        agent = self._skilled_agent()
        agent.skills["write-tests"] = {"description": "tests", "content": "TESTS BODY",
                                       "model_invocable": False}
        _result, backend = self._run(agent, "fix the parser with /fix-bug then /write-tests")
        self.assertEqual(len(backend.calls), 1)
        query = backend.calls[0]["messages"][-1]["content"]
        self.assertLess(query.index("METHOD BODY"), query.index("TESTS BODY"))

    def test_an_invoked_skill_is_recorded_so_no_tool_joins_it_again(self) -> None:
        agent = self._skilled_agent()
        seen: dict = {}
        original = MimirAgent.new_execution_context

        def _capture():
            ctx = original()
            seen["ctx"] = ctx
            return ctx

        agent.new_execution_context = staticmethod(_capture)
        self._run(agent, "/fix-bug the parser crashes")
        self.assertEqual(seen["ctx"].bookkeeping.skills_loaded, {"fix-bug": ""})
        self.assertEqual(seen["ctx"].bookkeeping.pinned_call_ids, set())


class LiveMessagesExposureTests(RunAgentQueryNonInteractiveTests):
    """The in-flight transcript is readable mid-run and released at the end.

    The WS context bar reads it every second; if it were only published at the end
    the bar would sit frozen for the whole turn.
    """

    def test_live_messages_track_the_run_then_clear(self) -> None:
        agent = self._query_agent()
        seen: list[int] = []

        backend = ScriptedBackend([
            {"content": "working", "tool_calls": [_tool_call("noop")]},
            {"content": "final answer"},
        ])

        async def _noop_async(*a, **k):
            return None

        async def _snapshot(*a, **k):
            seen.append(len(agent.turn.live_messages or []))

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _snapshot), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            asyncio.run(turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=5))

        self.assertEqual(len(seen), 1)
        self.assertGreaterEqual(seen[0], 3)  # system + user + assistant turn
        self.assertIsNone(agent.turn.live_messages)


class ChecklistTickHoldsThePrefixTests(RunAgentQueryNonInteractiveTests):
    """A step ticked mid-turn leaves messages[0] as the turn built it: the tick comes back
    in the checklist tool's reply, and the system message is rebuilt only by the next turn."""

    def test_messages_0_is_identical_at_every_step_of_a_ticking_turn(self) -> None:
        from mimir.client.prompt.system_prompt import build_system_content
        d = tempfile.mkdtemp()
        todo_fp = os.path.join(d, "todo_list.md")
        with open(todo_fp, "w", encoding="utf-8") as fh:
            fh.write("- [ ] one\n- [ ] two\n- [ ] three\n")
        self.addCleanup(lambda: (os.remove(todo_fp), os.rmdir(d)))

        agent = self._query_agent()
        agent.todo_file = lambda: todo_fp

        async def _system(**kwargs):
            return build_system_content(active_mode=kwargs.get("active_mode", "agent"),
                                        tool_owner={}, sensitive_tools=set())
        agent.build_system_content = _system

        ticks = iter(["- [x] one\n- [ ] two\n- [ ] three\n",
                      "- [x] one\n- [x] two\n- [ ] three\n",
                      "- [x] one\n- [x] two\n- [x] three\n"])

        async def _tick(*a, **k):
            with open(todo_fp, "w", encoding="utf-8") as fh:
                fh.write(next(ticks))

        async def _noop_async(*a, **k):
            return None

        backend = ScriptedBackend([
            {"content": "", "tool_calls": [_tool_call("noop")]},
            {"content": "", "tool_calls": [_tool_call("noop")]},
            {"content": "", "tool_calls": [_tool_call("noop")]},
            {"content": "final answer"},
        ])
        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _tick), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            asyncio.run(turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=8))

        systems = [call["messages"][0]["content"] for call in backend.calls]
        self.assertEqual(len(systems), 4)
        self.assertEqual(len(set(systems)), 1)
        # The list as the turn started was said before the query, and only there.
        notes = [m["content"] for m in backend.calls[0]["messages"]
                 if m["role"] == "user" and m["content"].startswith("[Task checklist]")]
        self.assertEqual(len(notes), 1)
        self.assertIn("3 of 3 steps pending", notes[0])
        # The next turn's system message is the same: the ticks are said in the conversation.
        self.assertEqual(asyncio.run(_system(active_mode="agent")), systems[0])


class DrainSteerTests(unittest.TestCase):
    """Unit coverage for ``drain_steer`` — the chat-while-busy injection point."""

    def test_injects_queued_messages_as_user_turns(self) -> None:
        agent = fake_agent(host=lent(steer=lambda: ["focus on the parser", "skip tests"]))
        messages: list[dict] = [{"role": "tool", "content": "prev result"}]
        emitted: list[dict] = []
        with capture_events(lambda ev: emitted.append(ev)):
            loop_base_module.drain_steer(agent, messages)

        # Both steer messages appended, in order, as user turns.
        self.assertEqual(messages[-2], {"role": "user", "content": "focus on the parser"})
        self.assertEqual(messages[-1], {"role": "user", "content": "skip tests"})
        # Each injection is surfaced to the front-end for the "delivered" affordance.
        self.assertEqual([e["type"] for e in emitted], ["steer_injected", "steer_injected"])
        self.assertEqual(emitted[0]["text"], "focus on the parser")

    def test_blank_and_missing_poll_are_noops(self) -> None:
        # Whitespace-only messages are skipped.
        agent = fake_agent(host=lent(steer=lambda: ["  ", ""]))
        messages: list[dict] = []
        loop_base_module.drain_steer(agent, messages)
        self.assertEqual(messages, [])

        # No front-end lending a steer channel (the CLI) → untouched.
        bare = fake_agent()
        msgs2: list[dict] = [{"role": "user", "content": "x"}]
        loop_base_module.drain_steer(bare, msgs2)
        self.assertEqual(msgs2, [{"role": "user", "content": "x"}])


class SteerInjectionInLoopTests(RunAgentQueryNonInteractiveTests):
    """The steer is injected at the next step boundary of the real agent loop."""

    def test_steer_reaches_the_next_model_call(self) -> None:
        agent = self._query_agent()
        # Simulate a steer that arrives WHILE step 1 runs: the first drain (top of
        # step 1) sees nothing; the message is queued and picked up at step 2's drain.
        drains = {"n": 0}

        def _poll():
            drains["n"] += 1
            return ["focus on the parser"] if drains["n"] == 2 else []

        agent.host = lent(steer=_poll)

        backend = ScriptedBackend([
            {"content": "working", "tool_calls": [_tool_call("noop")]},
            {"content": "final answer"},
        ])

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(
                turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=5)
            )

        self.assertEqual(result, "final answer")
        # Step 1's prompt (calls[0]) predates the steer; step 2's prompt (calls[1])
        # must contain the injected user turn ahead of the model call.
        step1_users = [msg["content"] for msg in backend.calls[0]["messages"] if msg["role"] == "user"]
        step2_users = [msg["content"] for msg in backend.calls[1]["messages"] if msg["role"] == "user"]
        self.assertNotIn("focus on the parser", step1_users)
        self.assertIn("focus on the parser", step2_users)

    def test_nothing_is_appended_after_a_steer(self) -> None:
        """A steer is a real user turn, so it holds the last position.

        Anything appended after it would be merged into the same user turn and bury it.
        """
        import tempfile
        agent = self._query_agent()

        # A live checklist, so this test exercises the shape that used to bury steers.
        d = tempfile.mkdtemp()
        todo_fp = os.path.join(d, "todo_list.md")
        with open(todo_fp, "w", encoding="utf-8") as fh:
            fh.write("- [x] one\n- [ ] two\n")
        self.addCleanup(lambda: (os.remove(todo_fp), os.rmdir(d)))
        agent.todo_file = lambda: todo_fp

        # The real builder, so the system message is the one a turn sends.
        from mimir.client.prompt.system_prompt import build_system_content

        async def _build(active_mode="agent", **kw):
            return build_system_content(
                active_mode=active_mode, tool_owner={}, sensitive_tools=set(),
            )

        agent.build_system_content = _build

        drains = {"n": 0}

        def _poll():
            drains["n"] += 1
            return ["focus on the parser"] if drains["n"] == 2 else []

        agent.host = lent(steer=_poll)

        backend = ScriptedBackend([
            {"content": "working", "tool_calls": [_tool_call("noop")]},
            {"content": "final answer"},
        ])

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            asyncio.run(turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=5))

        tail = backend.calls[1]["messages"][-1]
        self.assertEqual(tail["role"], "user")
        self.assertEqual(tail["content"], "focus on the parser")
        # And the checklist reached the model, before the query, without taking that position.
        said = [m["content"] for m in backend.calls[1]["messages"]
                if m["role"] == "user" and m["content"].startswith("[Task checklist]")]
        self.assertEqual(len(said), 1)
        self.assertIn("[ ] two", said[0])


class EvidenceHandbackTests(RunAgentQueryNonInteractiveTests):
    """The model gets the ledger BEFORE it writes the conclusion, once per query.

    Guards the "successfully implemented, complete and correct" summary printed above
    "Modified files never checked": the completion report is assembled after the model
    has spoken and appended below it, so the model never saw what it was contradicting.
    """

    def _run_two_answers(self, ec_holder):
        agent = self._query_agent()
        backend = ScriptedBackend([
            {"content": "All done, complete and correct."},
            {"content": "Edited solver.f90; it was never checked."},
        ])

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "maybe_append_nudge", lambda **k: False), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: ec_holder.append(ec) or True):
            result = asyncio.run(
                turn_module.run_agent_query(agent=agent, query="fix the solver", max_steps=5)
            )
        return backend, result

    def test_the_ledger_is_handed_back_once_before_the_report(self):
        ec_holder: list = []
        backend, result = self._run_two_answers(ec_holder)
        # Two model calls: the first answer was handed back, not returned.
        self.assertEqual(len(backend.calls), 2)
        self.assertNotIn("All done, complete and correct.", result)
        second_users = [m["content"] for m in backend.calls[1]["messages"] if m["role"] == "user"]
        self.assertTrue(any("machine-recorded facts" in c for c in second_users))
        # And only once: the corrected answer goes straight to the report.
        self.assertTrue(ec_holder[-1].nudges.evidence_handback_used)
        # The report is there, as a marked block behind the model's own prose rather
        # than a wall of text in front of it.
        from mimir.client.guardrails.workflow import COMPLETION_MARKER
        self.assertTrue(result.startswith("Edited solver.f90"))
        self.assertIn(COMPLETION_MARKER, result)
        self.assertIn("Edited solver.f90", result)


class OpenStepsAtTheEndOfATurnTests(RunAgentQueryNonInteractiveTests):
    """A checklist left open: said once when the turn concludes, not at all when a run
    that resumes the work is still going."""

    def _run(self, host, *, rejected: str = ""):
        """A turn that ticks a step, then answers three times over; (model calls, the
        reminders' categories, the answer)."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        todo = os.path.join(d, "todo_list.md")
        with open(todo, "w", encoding="utf-8") as fh:
            fh.write("- [x] submit the run\n- [ ] read its result\n")
        agent = self._query_agent()
        agent.todo_file = lambda: todo
        agent.host = host
        backend = ScriptedBackend([
            {"content": "", "tool_calls": [_tool_call("noop")]},
            *({"content": f"Waiting for the run ({k})."} for k in range(3)),
        ])

        async def _work(tool_calls, agent, messages, execution_context, **k):
            execution_context.plan.todo_written = True
            if rejected:
                execution_context.edits.code_mutation_started = True
                execution_context.edits.dirty_written_files.add(rejected)

        async def _noop_async(*a, **k):
            return None

        events: list[dict] = []
        with capture_events(events.append), \
             patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _work), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None):
            answer = asyncio.run(turn_module.run_agent_query(agent=agent, query="measure it", max_steps=9))
        said = [e["category"] for e in events if e.get("type") == "nudge_injected"]
        return len(backend.calls), said, answer

    def test_a_turn_waiting_on_a_run_ends_as_it_was_told_to(self):
        calls, said, answer = self._run(lent(watched=lambda: [{"job_key": "7"}], resumes=True))
        self.assertEqual((calls, said), (2, []))
        self.assertTrue(answer.startswith("Waiting for the run (0)."))
        self.assertNotIn("Checklist incomplete", answer)

    def test_a_concluding_turn_hears_of_its_open_steps_once(self):
        for what, host in {
            "no run left": lent(watched=lambda: [], resumes=True),
            "nothing resumes the work": lent(watched=lambda: [{"job_key": "7"}]),
            "a watcher that cannot be read": lent(watched=lambda: 1 / 0, resumes=True),
            "no watcher": lent(),
        }.items():
            with self.subTest(what):
                calls, said, answer = self._run(host)
                self.assertEqual((calls, said), (3, ["unfinished_plan"]))
                self.assertIn("Checklist incomplete: 1 step(s) unchecked", answer)

    def test_waiting_excuses_the_checklist_and_nothing_else(self):
        broken = os.path.join(tempfile.mkdtemp(), "broken.py")
        self.addCleanup(shutil.rmtree, os.path.dirname(broken), True)
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("def f(:\n")
        _calls, said, answer = self._run(
            lent(watched=lambda: [{"job_key": "7"}], resumes=True), rejected=broken)
        self.assertIn("validation", said)
        self.assertNotIn("unfinished_plan", said)
        self.assertIn("broken.py", answer)


class NormalizeModeTests(unittest.TestCase):
    """Mode names as every front-end hands them in."""
    def test_accepts_every_valid_mode_case_insensitively(self) -> None:
        for mode in ("agent", "plan", "ask"):
            self.assertEqual(normalize_mode(mode), mode)
            self.assertEqual(normalize_mode(f"  {mode.upper()} "), mode)

    def test_rejects_unknown_mode_and_names_the_valid_ones(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            normalize_mode("chat")
        for mode in ("agent", "plan", "ask"):
            self.assertIn(mode, str(ctx.exception))


class AskModeInLoopTests(RunAgentQueryNonInteractiveTests):
    """Ask mode runs the ordinary agent loop with a read-only tool surface.

    Unlike plan mode it has no checklist requirement, no explore phase, and no
    approval prompt — it just explores and answers.
    """

    def _ask_agent(self):
        agent = self._query_agent()
        agent.mode = "ask"
        # The shared stub's _normalize_arguments is an identity; the guard needs the
        # real one, which parses the JSON-string arguments a backend actually emits.
        agent.tool_caps = {
            "write_file": ToolCaps(name="write_file", capabilities=frozenset({PLAN_BLOCKED})),
            "bash_run": ToolCaps(name="bash_run", capabilities=frozenset({PLAN_READONLY}),
                                scope={"args": ["command"], "kind": "command_prefix"}),
            "read_file": ToolCaps(name="read_file", capabilities=frozenset()),
        }
        agent.tools = [{"function": {"name": n}} for n in agent.tool_caps]
        return agent

    def _run(self, script):
        agent = self._ask_agent()
        backend = ScriptedBackend(script)
        dispatched: list[list[dict]] = []

        async def _dispatch(tool_calls, agent_, messages, execution_context, *, bound):
            dispatched.append(list(tool_calls))

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _dispatch), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             capture_events(lambda ev: None), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(turn_module.run_agent_query(agent=agent, query="how does X work?", mode="ask"))
        return result, backend, dispatched

    def test_write_tools_are_never_advertised(self) -> None:
        result, backend, _ = self._run([{"content": "the answer"}])
        self.assertEqual(result, "the answer")
        advertised = {t["function"]["name"] for t in backend.calls[0]["tools"]}
        self.assertEqual(advertised, {"bash_run", "read_file"})

    def test_hallucinated_write_call_is_dropped_before_dispatch(self) -> None:
        result, _, dispatched = self._run([
            {"content": "looking", "tool_calls": [
                _tool_call("write_file", '{"path": "a.py"}', "1"),
                _tool_call("read_file", '{"path": "a.py"}', "2"),
            ]},
            {"content": "the answer"},
        ])
        self.assertEqual(result, "the answer")
        self.assertEqual(
            [tc["function"]["name"] for tc in dispatched[0]], ["read_file"],
        )

    def test_exec_command_is_dropped_but_discovery_survives(self) -> None:
        _, _, dispatched = self._run([
            {"content": "looking", "tool_calls": [
                _tool_call("bash_run", '{"command": "python train.py"}', "1"),
                _tool_call("bash_run", '{"command": "rg foo src"}', "2"),
            ]},
            {"content": "the answer"},
        ])
        self.assertEqual([tc["id"] for tc in dispatched[0]], ["2"])

    def test_no_plan_checklist_or_approval_pressure(self) -> None:
        # A bare no-tool-call turn ends the query immediately: unlike plan mode there
        # is no todo tool to call first and no Accept/Reject prompt afterwards.
        result, backend, dispatched = self._run([{"content": "the answer"}])
        self.assertEqual(result, "the answer")
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(dispatched, [])


class MidQueryModeSwitchTests(RunAgentQueryNonInteractiveTests):
    """The mode is live: flipping it mid-run lands on the very next step.

    The flip is performed from inside the dispatch stub, which is where a real
    user's click lands — while the current step's tool call is running.
    """

    _CAPS = {
        "write_file": ToolCaps(name="write_file", capabilities=frozenset({PLAN_BLOCKED})),
        "read_file": ToolCaps(name="read_file", capabilities=frozenset()),
    }

    def _agent(self, start_mode="agent"):
        agent = self._query_agent()
        agent.mode = start_mode
        agent.tool_caps = dict(self._CAPS)
        agent.tools = [{"function": {"name": n}} for n in self._CAPS]
        return agent

    def _run(self, agent, script, switch_to, extra_patches=()):
        backend = ScriptedBackend(script)
        emitted: list[dict] = []

        async def _dispatch(tool_calls, agent_, messages, execution_context, *, bound):
            # The user flips the mode while this step's tool call is in flight.
            agent.mode = switch_to

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        patches = [
            patch.object(streaming_module, "get_backend", lambda: backend),
            patch.object(loop_base_module, "dispatch_tool_calls", _dispatch),
            patch.object(loop_base_module, "post_dispatch_inject", _noop_async),
            patch.object(history_module, "_trim_tool_history", lambda *a, **k: None),
            patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None),
            capture_events(lambda ev: emitted.append(ev)),
            patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False),
            *extra_patches,
        ]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            result = asyncio.run(turn_module.run_agent_query(agent=agent, query="do a thing", max_steps=5))
        return result, backend, emitted

    def _names(self, call):
        return {t["function"]["name"] for t in call["tools"]}

    def test_agent_to_ask_revokes_write_tools_on_the_next_step(self) -> None:
        agent = self._agent("agent")
        result, backend, emitted = self._run(
            agent,
            [
                {"content": "editing", "tool_calls": [_tool_call("read_file")]},
                {"content": "the answer"},
            ],
            switch_to="ask",
        )
        self.assertEqual(result, "the answer")
        # Step 1 had the full surface; step 2 is read-only.
        self.assertIn("write_file", self._names(backend.calls[0]))
        self.assertNotIn("write_file", self._names(backend.calls[1]))
        # The switch is reported, and the front-end toggle is synced.
        self.assertIn({"type": "mode", "mode": "ask"}, emitted)
        self.assertTrue(any(
            e["type"] == "notice" and e["notice"] == "mode_switched" and e["mode"] == "ask"
            for e in emitted
        ))

    def test_switch_rebuilds_the_system_prompt_for_the_new_mode(self) -> None:
        agent = self._agent("agent")
        built: list[str] = []

        async def _build(**kwargs):
            built.append(kwargs["active_mode"])
            return f"system:{kwargs['active_mode']}"

        agent.build_system_content = _build
        _, backend, _ = self._run(
            agent,
            [
                {"content": "working", "tool_calls": [_tool_call("read_file")]},
                {"content": "the answer"},
            ],
            switch_to="ask",
        )
        self.assertEqual(built, ["agent", "ask"])
        self.assertEqual(backend.calls[1]["messages"][0]["content"], "system:ask")

    def test_switch_to_plan_hands_the_run_to_the_plan_loop(self) -> None:
        agent = self._agent("agent")
        handoff: dict = {}

        async def _fake_plan(**kwargs):
            handoff.update(kwargs)
            return "the plan"

        result, backend, emitted = self._run(
            agent,
            [
                {"content": "working", "tool_calls": [_tool_call("read_file")]},
                {"content": "never reached"},
            ],
            switch_to="plan",
            extra_patches=[patch.object(plan_loop_module.PlanLoop, "run", as_loop_run(_fake_plan))],
        )
        self.assertEqual(result, "the plan")
        # Handed off before a second agent-loop model call.
        self.assertEqual(len(backend.calls), 1)
        # The conversation so far travels with it, prompt already rebuilt for plan.
        self.assertEqual(handoff["query"], "do a thing")
        self.assertEqual(handoff["messages"][0]["role"], "system")
        self.assertTrue(any(m["role"] == "assistant" for m in handoff["messages"]))
        self.assertIn({"type": "mode", "mode": "plan"}, emitted)

    def test_explicit_mode_override_is_not_a_user_switch(self) -> None:
        # Sub-agents and the runner pass mode= for one query without touching
        # agent.mode; that must not read as the user flipping the mode mid-run.
        agent = self._agent("agent")
        backend = ScriptedBackend([{"content": "the answer"}])
        emitted: list[dict] = []

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             capture_events(lambda ev: emitted.append(ev)), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(
                turn_module.run_agent_query(agent=agent, query="q", mode="ask", max_steps=5)
            )

        self.assertEqual(result, "the answer")
        # Ran as ask (write tools stripped) without ever reporting a switch.
        self.assertNotIn("write_file", self._names(backend.calls[0]))
        self.assertEqual([e for e in emitted if e["type"] == "mode"], [])


class EmptyTurnTests(unittest.TestCase):
    """A turn with neither prose nor a tool call is a failure, not an answer."""

    def _run(self, script):
        # Same non-interactive stub the step-budget tests drive the loop with.
        agent = RunAgentQueryNonInteractiveTests._query_agent(self)
        backend = ScriptedBackend(script)
        emitted: list[dict] = []

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             capture_events(lambda ev: emitted.append(ev)), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(turn_module.run_agent_query(agent=agent, query="q", max_steps=8))
        return result, backend, emitted

    def test_empty_turn_is_retried_not_taken_as_the_answer(self) -> None:
        result, backend, emitted = self._run([{"content": ""}, {"content": "the answer"}])
        self.assertEqual(result, "the answer")
        self.assertEqual(len(backend.calls), 2)
        # The empty turn is gone from history and the retry is announced.
        retry = backend.calls[1]["messages"]
        self.assertTrue(all(m.get("content") != "" for m in retry if m["role"] == "assistant"))
        from mimir.client.guardrails.nudges.messages import EMPTY_TURN_OPENING
        self.assertIn(EMPTY_TURN_OPENING, retry[-1]["content"])
        self.assertTrue(any(
            e.get("notice") == "empty_turn_retry" for e in emitted
        ))

    def test_retries_are_bounded(self) -> None:
        result, backend, _ = self._run([{"content": ""}] * 10)
        self.assertEqual(len(backend.calls), AGENT_EMPTY_TURN_RETRIES + 1)
        self.assertIn("empty turns", result)


class ProviderStopTests(unittest.TestCase):
    """How a step ends when the provider, not the model, stopped it."""

    def _run(self, script, backend=None):
        agent = RunAgentQueryNonInteractiveTests._query_agent(self)
        backend = backend or ScriptedBackend(script)
        emitted: list[dict] = []
        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             capture_events(lambda ev: emitted.append(ev)), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(turn_module.run_agent_query(agent=agent, query="q", max_steps=8))
        return result, backend, emitted

    def test_a_call_the_output_limit_cut_is_not_run(self) -> None:
        cut = {"content": "", "finish_reason": "length",
               "tool_calls": [_tool_call("write_file", '{"path": "a.py", "content": "def f(')]}
        with patch.object(dispatch_module, "dispatch_tool_calls") as dispatched:
            result, backend, emitted = self._run([cut, {"content": "the answer"}])
        self.assertEqual(result, "the answer")
        dispatched.assert_not_called()
        refusal = backend.calls[1]["messages"][-1]
        self.assertEqual((refusal["role"], refusal["tool_call_id"]), ("tool", "1"))
        self.assertIn("output limit", refusal["content"])
        self.assertIn("in later calls", refusal["content"])

    def test_a_refusal_ends_the_turn_instead_of_being_retried(self) -> None:
        result, backend, _ = self._run([
            {"content": "I can't help", "finish_reason": "content_filter"},
            {"content": "never reached"},
        ])
        self.assertEqual(len(backend.calls), 1)
        self.assertIn("I can't help", result)
        self.assertIn("declined", result)

    def test_a_prompt_refused_as_too_long_is_fitted_and_sent_once_more(self) -> None:
        from mimir.client.llm.base import PromptTooLongError

        class OverflowOnce(ScriptedBackend):
            def chat(self, *args, **kwargs):
                if not self.calls:
                    self.calls.append({"messages": list(kwargs.get("messages") or args[1])})
                    raise PromptTooLongError("prompt is too long: 300000 tokens > 200000")
                return super().chat(*args, **kwargs)

        backend = OverflowOnce([{"content": "the answer"}])
        # Recorded rather than run: a one-line conversation has nothing to evict.
        fitted: list[int | None] = []

        def spy(loop, tools):
            fitted.append(loop.context_ceiling)

        with patch.object(loop_base_module.StepLoop, "enforce_budget", spy):
            result, _, emitted = self._run(None, backend=backend)
        self.assertEqual(result, "the answer")
        self.assertEqual(len(backend.calls), 2)
        # The second call is measured against a ceiling below what was refused.
        self.assertIsNone(fitted[0])
        self.assertIsNotNone(fitted[-1])
        overflow = [e for e in emitted
                    if e.get("notice") == "context" and e.get("kind") == "overflow"]
        self.assertEqual(len(overflow), 1)
        self.assertLess(overflow[0]["after"], overflow[0]["before"])


class PlanLoopModeSwitchTests(unittest.TestCase):
    """Leaving plan mode mid-draft hands the run to the agent loop."""

    def test_switch_out_of_plan_tail_calls_the_agent_loop(self) -> None:
        handoff: dict = {}

        async def _fake_agent_loop(**kwargs):
            handoff.update(kwargs)
            return "executed"

        async def _build(**kwargs):
            return f"system:{kwargs['active_mode']}"

        agent = fake_agent(
            model="m", tools=[], tool_caps={}, mode="agent",
            build_system_content=_build,turn=TurnState())
        messages = [{"role": "system", "content": "system:plan"},
                    {"role": "user", "content": "plan it"}]
        # The user already flipped to agent: the loop was entered observing "plan".
        ec = build_execution_context(observed_agent_mode="plan")
        backend = ScriptedBackend([{"content": "unused"}])

        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(agent_loop_module.AgentLoop, "run", as_loop_run(_fake_agent_loop)), \
             capture_events(lambda ev: None), \
             patch.object(plan_loop_module, "tools_for_plan_mode", lambda tools, caps, **kw: []):
            result = asyncio.run(
                run_plan(
                    agent=agent, query="q", messages=messages, execution_context=ec,
                    max_steps=10, thinking=False, streaming=False, logger=None,
                    cb={"think_token_callback": None},
                )
            )

        self.assertEqual(result, "executed")
        # Handed off before any plan-mode model call, with the prompt rebuilt.
        self.assertEqual(len(backend.calls), 0)
        self.assertEqual(handoff["active_mode"], "agent")
        self.assertEqual(handoff["system_content"], "system:agent")
        self.assertEqual(messages[0]["content"], "system:agent")


class ForceFitToWindowTests(unittest.TestCase):
    """The deterministic hard-fit backstop that guarantees a prompt fits."""

    # Word-count token counter keeps the arithmetic obvious and stable.
    @staticmethod
    def _tok(text: str) -> int:
        return len(text.split())

    def test_truncates_largest_and_preserves_protected(self) -> None:
        msgs = [
            {"role": "system", "content": "sys " * 50},
            {"role": "user", "content": "first " * 10},
            {"role": "assistant", "content": "",
             "tool_calls": [_tool_call("read", "{}", "c1")]},
            {"role": "tool", "tool_call_id": "c1", "content": "BIG " * 5000},
            {"role": "assistant", "content": "analysis " * 100},
            {"role": "user", "content": "latest " * 20},  # active query (protected)
        ]
        fit = history_module.force_fit_to_window(msgs, 400, self._tok)
        total = sum(self._tok(m.get("content", "")) for m in msgs)
        self.assertTrue(fit)
        self.assertLessEqual(total, 400)
        # System prompt and the most recent user message are never reduced.
        self.assertTrue(msgs[0]["content"].startswith("sys"))
        self.assertTrue(msgs[-1]["content"].startswith("latest"))
        # The oversized tool result was the thing that got cut.
        self.assertIn("truncated", msgs[3]["content"])

    def test_returns_false_when_core_exceeds_target(self) -> None:
        # System + active user message alone are larger than the target, so the
        # list cannot be made to fit — caller/backend must surface a clear error.
        msgs = [
            {"role": "system", "content": "x " * 300},
            {"role": "user", "content": "y " * 300},
        ]
        self.assertFalse(history_module.force_fit_to_window(msgs, 100, self._tok))

    def test_noop_when_already_fits(self) -> None:
        msgs = [
            {"role": "system", "content": "a b c"},
            {"role": "user", "content": "d e"},
        ]
        snapshot = [dict(m) for m in msgs]
        self.assertTrue(history_module.force_fit_to_window(msgs, 1000, self._tok))
        self.assertEqual(msgs, snapshot)  # unchanged


class UnknownArgumentGuardTests(unittest.TestCase):
    """A call naming a parameter its tool does not have is refused, not run.

    A server drops what its schema does not name and answers ok: in a session, a
    bench's ``python_executable`` "updated" this way was never stored.
    """

    def _run(self, args: str, schema: dict | None):
        ran: list[dict] = []

        async def run_tool(name, a, execution_context=None, run_auto_validation=True, call_id=""):
            ran.append(a)
            return '{"status": "ok"}'

        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(
            record_snapshot=lambda p: None, snapshots={}))
        agent = fake_agent(
            tool_caps={"bench_setup": ToolCaps(name="bench_setup")},
            get_tool_file_targets=lambda n, a: [], approvals=approvals, run_tool=run_tool,
            rewrite_tool_for_context=lambda n, a: (n, a), turn=TurnState())
        agent.tools = [{"type": "function", "function": {
            "name": "bench_setup", "parameters": schema}}] if schema is not None else []
        msgs: list[dict] = []
        emitted: list[dict] = []
        with capture_events(emitted.append):
            asyncio.run(dispatch_module.dispatch_tool_calls(
                [_tool_call("bench_setup", args)], agent, msgs, build_execution_context(),
                bound=list))
        return ran, msgs, emitted

    _SCHEMA = {"type": "object", "properties": {"op": {}, "name": {}, "doing": {}}}

    def test_an_unknown_argument_is_refused_with_the_known_ones(self) -> None:
        ran, msgs, emitted = self._run(
            '{"op": "update", "name": "p", "python_executable": "/x/python"}', self._SCHEMA)
        self.assertEqual(ran, [])
        payload = json.loads(msgs[0]["content"])
        self.assertEqual(payload["status"], "error")
        self.assertIn("python_executable", payload["error"])
        self.assertIn("op, name", payload["hint"])
        refused = [e for e in emitted if e.get("notice") == "call_refused"]
        self.assertEqual(refused[0]["why"], "unknown_args")
        self.assertEqual(refused[0]["args"], ["python_executable"])

    def test_known_arguments_and_the_description_run(self) -> None:
        ran, _, _ = self._run('{"op": "update", "name": "p", "doing": "x"}', self._SCHEMA)
        self.assertEqual(ran, [{"op": "update", "name": "p"}])

    def test_a_schema_that_admits_more_is_not_judged(self) -> None:
        ran, _, _ = self._run('{"anything": 1}', {**self._SCHEMA, "additionalProperties": True})
        self.assertEqual(len(ran), 1)

    def test_a_tool_without_a_known_schema_is_not_judged(self) -> None:
        ran, _, _ = self._run('{"anything": 1}', None)
        self.assertEqual(len(ran), 1)


class RepeatedFailingCallGuardTests(unittest.TestCase):
    """The dispatch-level guard for repeated identical FAILING non-write calls.

    Verifies the soft corrective (staged after SOFT_REPEAT_THRESHOLD failures) and the
    hard backstop (the call is no longer executed once HARD_REPEAT_LIMIT failures are
    recorded) — the mid-tool-loop spin that the regular nudges cannot reach.
    """

    def _agent(self, run_tool):
        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(
            record_snapshot=lambda p: None, snapshots={}))
        return fake_agent(
            tool_caps={"code_check_file": ToolCaps(name="code_check_file")},
            get_tool_file_targets=lambda n, a: [],
            approvals=approvals,
            run_tool=run_tool,
            rewrite_tool_for_context=lambda n, a: (n, a),turn=TurnState())

    def _dispatch(self, agent, ec):
        msgs: list[dict] = []
        tc = [_tool_call("code_check_file", '{"filepath": "a.py"}')]
        asyncio.run(dispatch_module.dispatch_tool_calls(tc, agent, msgs, ec, bound=list))
        return msgs

    def test_warns_then_blocks_repeated_failure(self) -> None:
        calls = {"n": 0}

        async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
            calls["n"] += 1
            return '{"status": "error", "error": "ModuleNotFoundError: No module named x"}'

        agent = self._agent(run_tool)
        ec = build_execution_context()
        key = ("code_check_file", make_hashable({"filepath": "a.py"}))

        # Failure 1: counted, no corrective yet.
        self._dispatch(agent, ec)
        self.assertEqual(ec.bookkeeping.loop_control.call_fails[key], 1)
        self.assertFalse(ec.nudges.repeat_alert)

        # Failure 2: crosses SOFT_REPEAT_THRESHOLD → corrective staged once.
        self._dispatch(agent, ec)
        self.assertEqual(ec.bookkeeping.loop_control.call_fails[key], 2)
        self.assertEqual(ec.nudges.repeat_alert[0], "code_check_file")
        ec.take("repeat_alert")

        # Failure 3: reaches HARD_REPEAT_LIMIT; still executed, not re-warned.
        self._dispatch(agent, ec)
        self.assertEqual(ec.bookkeeping.loop_control.call_fails[key], HARD_REPEAT_LIMIT)
        self.assertFalse(ec.nudges.repeat_alert)
        executed_before = calls["n"]

        # 4th attempt: hard-blocked — the tool is NOT executed, a synthetic error is returned.
        emitted: list[dict] = []
        with capture_events(emitted.append):
            msgs = self._dispatch(agent, ec)
        self.assertEqual(calls["n"], executed_before)            # no further execution
        # Said by its notice, never as a row: a row opened for a call that never runs
        # gets no result, and stays on screen as running.
        self.assertEqual([e["type"] for e in emitted if e["type"].startswith("tool_")], [])
        self.assertIn("call_refused", [e.get("notice") for e in emitted])
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["role"], "tool")
        self.assertIn("blocked", msgs[0]["content"].lower())

    def test_a_write_makes_the_failed_call_a_new_attempt(self) -> None:
        """Test, fix, test: the re-run after an edit is never refused as a repeat."""
        calls = {"n": 0}

        async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
            calls["n"] += 1
            if name == "write_file":
                return '{"status": "ok"}'
            return '{"status": "error", "error": "1 failed"}'

        agent = self._agent(run_tool)
        agent.tool_caps["write_file"] = ToolCaps(name="write_file", capabilities=frozenset({EDIT}))
        ec = build_execution_context()
        for _ in range(HARD_REPEAT_LIMIT):
            self._dispatch(agent, ec)
        asyncio.run(dispatch_module.dispatch_tool_calls(
            [_tool_call("write_file", '{"path": "a.py"}')], agent, [], ec, bound=list))
        executed = calls["n"]
        msgs = self._dispatch(agent, ec)
        self.assertEqual(calls["n"], executed + 1, "the re-run after the fix was refused")
        self.assertNotIn("blocked", msgs[0]["content"].lower())

    def test_raised_exception_becomes_tool_error_not_turn_crash(self) -> None:
        """A tool whose MCP call *raises* (e.g. the server subprocess died and the
        session broke) must be converted into a normal tool-error message. The
        exception must NOT bubble out of dispatch and kill the whole turn."""
        async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
            raise ConnectionError("Connection closed")

        agent = self._agent(run_tool)
        ec = build_execution_context()

        # Dispatch must complete without raising.
        msgs = self._dispatch(agent, ec)

        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["role"], "tool")
        payload = json.loads(msgs[0]["content"])
        self.assertEqual(payload["status"], "error")
        self.assertIn("failed to execute", payload["error"])
        self.assertIn("Connection closed", payload["error"])
        self.assertIn("Retry once", payload["hint"])

    def test_a_dead_transport_is_told_not_to_retry(self) -> None:
        """``ClosedResourceError`` reaching the dispatch: the server is gone for good.

        Every later call to any of its tools fails identically, so "retry once" would
        spend the rest of the turn on calls that cannot work.
        """
        import anyio

        async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
            raise anyio.ClosedResourceError()

        agent = self._agent(run_tool)
        agent.tool_owner = {"code_check_file": "code", "code_outline": "code",
                            "bash_run": "bash"}
        payload = json.loads(self._dispatch(agent, build_execution_context())[0]["content"])

        self.assertEqual(payload["status"], "error")
        self.assertIn("'code' server is gone", payload["hint"])
        self.assertIn("code_outline", payload["hint"], "said nothing of its other tools")
        self.assertNotIn("bash_run", payload["hint"], "blamed a server that is fine")
        self.assertIn("Do not retry", payload["hint"])


class WriteDiffEmitTests(unittest.TestCase):
    """The diff card reflects the *outcome* of the write: a failed write emits none, since
    its baseline may predate an earlier successful edit.
    """

    def _agent(self, run_tool, snapshots):
        def record_snapshot(path: str) -> None:
            if path in snapshots:
                return
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    snapshots[path] = fh.read()
            except FileNotFoundError:
                snapshots[path] = None

        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(
            record_snapshot=record_snapshot, snapshots=snapshots))
        return fake_agent(
            tool_caps={"replace_in_file": ToolCaps(name="replace_in_file",
                                                   capabilities=frozenset({EDIT}))},
            get_tool_file_targets=lambda n, a: [a["path"]],
            approvals=approvals,
            run_tool=run_tool,
            rewrite_tool_for_context=lambda n, a: (n, a),turn=TurnState())

    def _dispatch_capture(self, agent, path: str):
        events: list[dict] = []
        ec = build_execution_context()
        tc = [_tool_call("replace_in_file", json.dumps({"path": path}))]
        with event_sink_module.event_sink(events.append):
            asyncio.run(dispatch_module.dispatch_tool_calls(tc, agent, [], ec, bound=list))
        return events

    def test_failed_edit_on_prechanged_file_emits_no_diff(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("edited by a prior successful call\n")

            snapshots = {path: "original content\n"}  # baseline predates that edit

            async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
                return '{"status": "error", "error": "old_text not found"}'

            agent = self._agent(run_tool, snapshots)
            events = self._dispatch_capture(agent, path)

            self.assertFalse([e for e in events if e.get("type") == "diff"])
            result = [e for e in events if e.get("type") == "tool_result"][-1]
            self.assertFalse(result["ok"])

    def test_successful_edit_emits_diff(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("original content\n")

            snapshots: dict[str, str | None] = {}

            async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
                with open(args["path"], "w", encoding="utf-8") as fh:
                    fh.write("new content\n")
                return '{"status": "ok", "operation": "replaced"}'

            agent = self._agent(run_tool, snapshots)
            events = self._dispatch_capture(agent, path)

            diffs = [e for e in events if e.get("type") == "diff"]
            self.assertEqual(len(diffs), 1)
            self.assertIn("new content", diffs[0]["patch"])

    def test_a_read_is_never_snapshotted_for_undo(self) -> None:
        """Undo puts back what the turn wrote; a file it only read is not its to restore."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("content\n")
            snapshots: dict[str, str | None] = {}

            async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
                return '{"status": "ok", "content": "content"}'

            agent = self._agent(run_tool, snapshots)
            agent.tool_caps["read_file"] = ToolCaps(name="read_file")
            events: list[dict] = []
            tc = [_tool_call("read_file", json.dumps({"path": path}))]
            with event_sink_module.event_sink(events.append):
                asyncio.run(dispatch_module.dispatch_tool_calls(
                    tc, agent, [], build_execution_context(), bound=list))
            self.assertEqual(snapshots, {})

    def test_slow_post_write_validation_never_fails_the_write(self) -> None:
        """A slow post-write validator drops its advisory; the write stays ``ok`` and its diff
        still emits.
        """
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("original content\n")

            snapshots: dict[str, str | None] = {}

            async def run_tool(name, args, execution_context=None, run_auto_validation=True, call_id=""):
                with open(args["path"], "w", encoding="utf-8") as fh:
                    fh.write("new content\n")
                # The real executor would append AUTO_VALIDATION here when
                # run_auto_validation is True; the dispatcher passes False and runs
                # it separately (mocked via auto_validate_written_file below).
                return '{"status": "ok", "operation": "replaced"}'

            async def _hanging_validate(p, ec):
                await asyncio.sleep(10)  # far beyond the patched budget
                return "should never be appended"

            agent = self._agent(run_tool, snapshots)
            # replace_in_file must carry EDIT so the dispatcher runs validation.
            agent.tool_caps = {
                "replace_in_file": ToolCaps(
                    name="replace_in_file", capabilities=frozenset({"edit"})
                )
            }
            agent.normalize_workspace_path = lambda p: p
            agent.auto_validate_written_file = _hanging_validate

            with patch.object(dispatch_execution, "_AUTO_VALIDATION_TIMEOUT_SECS", 0.05):
                events = self._dispatch_capture(agent, path)

            result = [e for e in events if e.get("type") == "tool_result"][-1]
            self.assertTrue(result["ok"])                       # write not failed
            self.assertNotIn("should never be appended", result.get("summary", ""))
            diffs = [e for e in events if e.get("type") == "diff"]
            self.assertEqual(len(diffs), 1)
            self.assertIn("new content", diffs[0]["patch"])


class HeldDraftTests(RunAgentQueryNonInteractiveTests):
    """A turn the loop is about to refuse never reaches the screen: the prose is held while
    a guardrail could still fire.
    """

    def _run(self, responses, *, pending, nudge_fires):
        agent = self._query_agent()
        backend = ScriptedBackend(responses)
        streamed: list[str] = []
        fired = {"n": 0}

        def _nudge(**kwargs):
            if fired["n"] >= nudge_fires:
                return False
            fired["n"] += 1
            kwargs["messages"].append({"role": "user", "content": "check it first"})
            return True

        async def _noop_async(*a, **k):
            return None

        m = agent_loop_module
        with patch.object(streaming_module, "get_backend", lambda: backend), \
             patch.object(loop_base_module, "dispatch_tool_calls", _noop_async), \
             patch.object(loop_base_module, "post_dispatch_inject", _noop_async), \
             patch.object(history_module, "_trim_tool_history", lambda *a, **k: None), \
             patch.object(history_module, "_maybe_compact_intra_query", lambda *a, **k: None), \
             patch.object(m, "nudge_pending", lambda **k: pending), \
             patch.object(m, "maybe_append_nudge", _nudge), \
             patch.object(m, "needs_incomplete_finalization", lambda ec, **k: False):
            result = asyncio.run(
                turn_module.run_agent_query(
                    agent=agent,
                    query="do a thing",
                    max_steps=5,
                    token_callback=streamed.append,
                )
            )
        return result, "".join(streamed)

    def test_a_refused_turn_streams_nothing(self) -> None:
        result, streamed = self._run(
            [{"content": "doomed answer"}, {"content": "real answer"}],
            pending=True, nudge_fires=1,
        )
        self.assertEqual(result, "real answer")
        self.assertNotIn("doomed answer", streamed)

    def test_nothing_pending_streams_live(self) -> None:
        result, streamed = self._run(
            [{"content": "final answer"}], pending=False, nudge_fires=0,
        )
        self.assertEqual(result, "final answer")
        self.assertIn("final answer", streamed)

    def test_a_held_turn_that_acts_releases_its_narration(self) -> None:
        """Prose written before a tool call is narration, not a refusable answer."""
        result, streamed = self._run(
            [
                {"content": "narration", "tool_calls": [_tool_call("noop")]},
                {"content": "real answer"},
            ],
            pending=True, nudge_fires=0,
        )
        self.assertEqual(result, "real answer")
        self.assertIn("narration", streamed)


class IdenticalSuccessRepeatTests(unittest.TestCase):
    """A call that keeps returning the same answer is told so, and never blocked.

    The note goes on the result; nothing is withheld, since withholding only sends the
    model to fetch the same thing another way.
    """

    def _agent(self, result: str = "(no output)"):
        calls = {"n": 0}

        async def run_tool(name, args, **kw):
            calls["n"] += 1
            return result() if callable(result) else result

        agent = fake_agent(
            tool_caps={},
            approvals=types.SimpleNamespace(batch=types.SimpleNamespace(
            record_snapshot=lambda p: None, snapshots={})),
            get_tool_file_targets=lambda name, args: [],
            rewrite_tool_for_context=lambda name, args: (name, args),
            run_tool=run_tool,turn=TurnState())
        return agent, calls

    def _dispatch(self, agent, messages, ec, name="bash_run", args=None):
        call = {"id": f"c{len(messages)}", "function": {
            "name": name, "arguments": args if args is not None else {"command": "find . -name '*.x'"}}}
        asyncio.run(dispatch_module.dispatch_tool_calls([call], agent, messages, ec, bound=list))
        return messages[-1]["content"]

    def test_the_third_identical_result_is_annotated(self) -> None:
        agent, calls = self._agent()
        ec, messages = build_execution_context(), []
        first = self._dispatch(agent, messages, ec)
        second = self._dispatch(agent, messages, ec)
        third = self._dispatch(agent, messages, ec)
        self.assertNotIn("IDENTICAL_REPEAT", first)
        self.assertNotIn("IDENTICAL_REPEAT", second)
        self.assertIn("IDENTICAL_REPEAT", third)
        self.assertIn("3 times", third)
        # Nothing withheld: the call still ran and its own output is still there.
        self.assertEqual(calls["n"], 3)
        self.assertIn("(no output)", third)

    def test_it_is_said_once_and_then_drops_quiet(self) -> None:
        agent, _ = self._agent()
        ec, messages = build_execution_context(), []
        for _ in range(3):
            self._dispatch(agent, messages, ec)
        fourth = self._dispatch(agent, messages, ec)
        self.assertNotIn("IDENTICAL_REPEAT", fourth)

    def test_a_changing_result_never_annotates(self) -> None:
        counter = {"n": 0}

        def _varying():
            counter["n"] += 1
            return f"result {counter['n']}"

        agent, _ = self._agent(result=_varying)
        ec, messages = build_execution_context(), []
        outs = [self._dispatch(agent, messages, ec) for _ in range(5)]
        self.assertFalse(any("IDENTICAL_REPEAT" in out for out in outs))

    def test_a_different_call_keeps_its_own_count(self) -> None:
        agent, _ = self._agent()
        ec, messages = build_execution_context(), []
        for _ in range(3):
            self._dispatch(agent, messages, ec, args={"command": "find . -name '*.x'"})
        other = self._dispatch(agent, messages, ec, args={"command": "find . -name '*.y'"})
        self.assertNotIn("IDENTICAL_REPEAT", other)



class BatchReviewTests(unittest.TestCase):
    """Both ways out of the loop review a batch the same way."""

    def test_an_empty_batch_ends_the_turn_untouched(self) -> None:
        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(pending=[], flush=lambda: True))
        messages: list[dict] = []
        answer = agent_loop_module._review_batch(fake_agent(approvals=approvals), "done", messages)
        self.assertEqual((answer, messages), ("done", []))

    def test_a_pending_batch_is_reviewed_and_its_outcome_told(self) -> None:
        approvals = types.SimpleNamespace(batch=types.SimpleNamespace(
            pending=[{"tool": "write_file"}], flush=lambda: False))
        messages: list[dict] = []
        answer = agent_loop_module._review_batch(
            fake_agent(approvals=approvals), "done", messages)
        self.assertEqual(answer, "done\nChanges reverted.")
        self.assertEqual(messages[-1]["content"], "Changes reverted.")



class StreamRetryTests(unittest.TestCase):
    def test_a_retry_drops_what_the_failed_attempt_streamed(self) -> None:
        # The held draft kept the failed attempt's tokens, and the retry's were
        # appended behind them: the answer appeared with its opening twice.
        shown: list[str] = []
        hold = streaming_module.DraftHold(shown.append)
        attempts = {"n": 0}

        class _Flaky:
            def chat(self, **kw):
                attempts["n"] += 1
                kw["token_callback"]("partial ")
                if attempts["n"] == 1:
                    raise ConnectionError("dropped")
                kw["token_callback"]("whole answer")
                return {"content": "partial whole answer"}

        with patch.object(streaming_module, "get_backend", return_value=_Flaky()), \
             patch.object(streaming_module.time, "sleep", lambda _s: None), \
             patch.object(streaming_module, "emit", lambda _e: None):
            streaming_module.stream_chat(
                "m", [], [], False, True, {}, token_callback=hold.capture,
                on_retry=hold.discard)
        hold.flush()
        self.assertEqual(shown, ["partial whole answer"])

if __name__ == "__main__":
    unittest.main()
