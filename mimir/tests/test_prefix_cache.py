"""Where the task checklist lives, and prompt-prefix stability.

A block of *state* in the last position before the generation prompt empties turns on a
served model (37/108 draws with it, 0/84 without; 0/40 once the same text sits in
messages[0]), and rewriting messages[0] mid-turn voids the prompt prefix for every step
after. So the checklist is rendered into messages[0] as the turn starts, and within the turn
it comes back in the checklist tool's own reply, pinned.
"""
from mimir.tests.support.context import build_execution_context
import asyncio
import json
import os
import tempfile
import types
import unittest

from mimir.client.prompt.system_prompt import (
    CHECKLIST_NOTE_HEAD, build_system_content, checklist_note,
)
from mimir.client.guardrails.policy import toollist as pe
from mimir.tests.support.golden_caps import build_declared_registry
import mimir.client.query_engine.loop_base as loop_base_module


class _FakeAgent:
    """Builds a real system prompt from a real todo file, and counts the builds."""

    def __init__(self, todo_fp: str) -> None:
        self.todo_fp = todo_fp
        self.builds = 0

    async def build_system_content(self, active_mode: str) -> str:
        self.builds += 1
        return build_system_content(
            active_mode=active_mode, tool_owner={}, sensitive_tools=set(),
        )


def _todo_file(test: unittest.TestCase, body: str) -> str:
    d = tempfile.mkdtemp()
    fp = os.path.join(d, "todo_list.md")
    with open(fp, "w", encoding="utf-8") as fh:
        fh.write(body)
    test.addCleanup(lambda: (os.path.exists(fp) and os.remove(fp), os.rmdir(d)))
    return fp


class ChecklistWithinTurnTests(unittest.TestCase):
    """The checklist is said in the conversation, never in the system message.

    Before the query when it changed since the conversation last said it; within the
    turn a change comes back in the checklist tool's own reply, whose latest copy is
    pinned. The system message, and the prompt prefix with it, holds across ticks.
    """

    def test_the_system_message_is_the_same_either_side_of_a_tick(self):
        fp = _todo_file(self, "- [ ] one\n- [ ] two\n")
        kw = dict(active_mode="agent", tool_owner={}, sensitive_tools=set())
        before = build_system_content(**kw)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("- [x] one\n- [ ] two\n")
        self.assertEqual(build_system_content(**kw), before)

    def test_the_note_is_said_once_then_again_when_it_changed(self):
        from mimir.client.query_engine.turn import _say_checklist
        fp = _todo_file(self, "- [x] one\n- [ ] two\n")
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
        _say_checklist(messages, fp)
        self.assertTrue(messages[1]["content"].startswith(CHECKLIST_NOTE_HEAD))
        self.assertEqual(messages[-1]["content"], "go")
        # The next turn, nothing changed: nothing said.
        messages += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "next"}]
        _say_checklist(messages, fp)
        self.assertEqual(len(messages), 5)
        # Ticked: said again, before the query.
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("- [x] one\n- [x] two\n")
        _say_checklist(messages, fp)
        self.assertIn("Finished", messages[-2]["content"])
        # Cleared: said to be gone, once.
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("")
        messages += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "x"}]
        _say_checklist(messages, fp)
        self.assertIn("None now", messages[-2]["content"])
        messages += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "y"}]
        _say_checklist(messages, fp)
        self.assertEqual(messages[-2]["role"], "assistant")

    def test_the_reply_renders_the_list_as_the_note_does(self):
        # One rendering, so the model reads the same lines in both places.
        from mimir.servers.agent_state import server_todo
        items = [{"index": 0, "text": "one", "done": True},
                 {"index": 1, "text": "two", "done": False}]
        reply = server_todo._checklist_reply(items, item=items[0])
        self.assertEqual(reply["pending"], 1)
        self.assertIn(reply["checklist"],
                      checklist_note(_todo_file(self, "- [x] one\n- [ ] two\n")))

    def _pin(self, ctx, call_id, reply, name="todo_update"):
        from mimir.client.query_engine import dispatch as dispatch_module
        agent = types.SimpleNamespace(tool_caps=build_declared_registry())
        dispatch_module._pin_checklist(agent, name, call_id, reply, ctx)

    _OK = json.dumps({"status": "ok", "pending": 1, "checklist": "[x] one\n[ ] two"})

    def test_each_reply_takes_the_pin_from_the_last(self):
        ctx = build_execution_context()
        self._pin(ctx, "c1", self._OK)
        self._pin(ctx, "c2", self._OK)
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"c2"})
        self.assertEqual(ctx.plan.checklist_call_id, "c2")

    def test_a_failed_update_leaves_the_last_list_pinned(self):
        ctx = build_execution_context()
        self._pin(ctx, "c1", self._OK)
        self._pin(ctx, "c2", json.dumps({"status": "error", "error": "Index 9 out of range"}))
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"c1"})

    def test_a_tool_that_does_not_carry_the_checklist_is_not_pinned(self):
        ctx = build_execution_context()
        self._pin(ctx, "c1", self._OK, name="read_file_lines")
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, set())

    def test_the_checklist_pin_leaves_a_skill_pin_alone(self):
        ctx = build_execution_context(skills_loaded={"fix-bug": "s1"}, pinned_call_ids={"s1"})
        self._pin(ctx, "c1", self._OK)
        self._pin(ctx, "c2", self._OK)
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"s1", "c2"})


class RebuildRuleTests(unittest.TestCase):
    """``messages[0]`` is the mode's prompt plus the folded skill block at every rebuild: mode
    switch, thinking rung, plan→agent handoff.
    """

    def _agent(self):
        d = tempfile.mkdtemp()
        fp = os.path.join(d, "todo_list.md")
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("- [ ] one\n")
        self.addCleanup(lambda: (os.remove(fp), os.rmdir(d)))
        return _FakeAgent(fp)

    def test_the_helper_reapplies_the_skill_block(self):
        ctx = build_execution_context(skill_suffix="\n\nSKILL CONTEXT (SUBORDINATE). xyz")
        out = asyncio.run(loop_base_module.rebuild_system_content(self._agent(), "agent", ctx))
        self.assertTrue(out.endswith("SKILL CONTEXT (SUBORDINATE). xyz"))
        self.assertIn("Task checklist", out)

    def test_no_skill_block_adds_nothing(self):
        out = asyncio.run(loop_base_module.rebuild_system_content(self._agent(), "agent", build_execution_context()))
        self.assertNotIn("SKILL CONTEXT", out)

    def test_a_mode_switch_keeps_the_skill_block(self):
        # The site the plan→agent handoff and the /mode toggle both land on.
        ctx = build_execution_context(skill_suffix="\n\nSKILL CONTEXT (SUBORDINATE). xyz")
        messages = [{"role": "system", "content": "OLD"}]
        out = asyncio.run(loop_base_module._apply_mode_switch(
            self._agent(), messages, new_mode="agent", execution_context=ctx,
        ))
        self.assertTrue(messages[0]["content"].endswith("SKILL CONTEXT (SUBORDINATE). xyz"))
        self.assertEqual(out, messages[0]["content"])

    def test_a_thinking_rung_change_keeps_the_skill_block(self):
        from mimir.client.config.settings import THINKING_DEPTH_AUTO
        agent = self._agent()
        agent.thinking_depth = THINKING_DEPTH_AUTO
        ctx = build_execution_context(skill_suffix="\n\nSKILL CONTEXT (SUBORDINATE). xyz")
        messages = [{"role": "system", "content": "OLD"}]
        auto, out = asyncio.run(loop_base_module._sync_thinking_directive(
            agent, messages, "agent", False, "OLD", ctx,
        ))
        self.assertTrue(auto)
        self.assertTrue(messages[0]["content"].endswith("SKILL CONTEXT (SUBORDINATE). xyz"))
        self.assertEqual(out, messages[0]["content"])


class PulledSkillLeavesThePrefixAloneTests(unittest.TestCase):
    """A skill the model pulls mid-run stays a tool result in the tail, protected there, so
    the prompt prefix is kept; a /name skill is folded into ``messages[0]``.
    """

    def _agent(self):
        d = tempfile.mkdtemp()
        fp = os.path.join(d, "todo_list.md")
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("- [ ] one\n")
        self.addCleanup(lambda: (os.remove(fp), os.rmdir(d)))
        return _FakeAgent(fp)

    def test_a_pull_does_not_touch_the_system_message_or_the_suffix(self):
        from mimir.client.query_engine import dispatch as dispatch_module
        agent = self._agent()
        agent.tool_caps = {}   # the only thing the pin helper reads off the agent
        ctx = build_execution_context(skills_loaded={"fix-bug": "pending"})
        messages = [{"role": "system", "content": "SYS"}]
        before = messages[0]["content"]

        dispatch_module._pin_loaded_skill(
            agent, "load_skill", {"name": "fix-bug"}, "call-1",
            '{"status": "ok", "instructions": "METHOD BODY"}', ctx,
        )

        # Not even reassigned: the same string object is still there.
        self.assertIs(messages[0]["content"], before)
        self.assertFalse(ctx.bookkeeping.skill_suffix)
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"call-1"})

    def test_a_rebuild_after_a_pull_carries_no_skill_block(self):
        """Because there is nothing in the suffix to carry: the body is in the tail."""
        ctx = build_execution_context(skills_loaded={"fix-bug": "call-1"}, pinned_call_ids={"call-1"})
        out = asyncio.run(loop_base_module.rebuild_system_content(self._agent(), "agent", ctx))
        self.assertNotIn("SKILL CONTEXT", out)


class JoinedSkillTests(unittest.TestCase):
    """A tool that declares the skill its work follows brings it with its first successful
    reply in a conversation: in the tail, pinned like a loaded skill, never twice."""

    _OK = json.dumps({"status": "ok", "verdict": "baseline"})

    def _agent(self, *, enabled=True, invocable=True):
        skills = {"proxy-optimize": {"content": "METHOD BODY", "description": "d",
                                     "model_invocable": invocable}}
        return types.SimpleNamespace(
            tool_caps=build_declared_registry(), skills=skills,
            model_invocable_skills=lambda: [
                (n, m["description"]) for n, m in skills.items()
                if enabled and m["model_invocable"]],
        )

    def _join(self, agent, ctx, call_id="c1", result=None, name="proxy_eval"):
        from mimir.client.query_engine import dispatch as dispatch_module
        return dispatch_module._join_skill(agent, name, call_id, result or self._OK, ctx)

    def test_the_first_reply_brings_the_skill_pinned(self):
        ctx = build_execution_context()
        out = self._join(self._agent(), ctx)
        self.assertTrue(out.startswith(self._OK))
        self.assertIn("SKILL CONTEXT (SUBORDINATE): proxy-optimize", out)
        self.assertTrue(out.endswith("METHOD BODY"))
        self.assertEqual(ctx.bookkeeping.skills_loaded, {"proxy-optimize": "c1"})
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"c1"})

    def test_it_is_joined_once(self):
        agent, ctx = self._agent(), build_execution_context()
        self._join(agent, ctx, "c1")
        self.assertEqual(self._join(agent, ctx, "c2"), self._OK)
        self.assertEqual(ctx.bookkeeping.pinned_call_ids, {"c1"})

    def test_a_failed_reply_brings_nothing(self):
        ctx = build_execution_context()
        failed = json.dumps({"status": "error", "error": "no session"})
        self.assertEqual(self._join(self._agent(), ctx, result=failed), failed)
        self.assertEqual(ctx.bookkeeping.skills_loaded, {})

    def test_a_skill_already_loaded_is_not_joined(self):
        ctx = build_execution_context(skills_loaded={"proxy-optimize": "s1"})
        self.assertEqual(self._join(self._agent(), ctx), self._OK)

    def test_a_skill_the_user_invoked_is_not_joined(self):
        from mimir.client.query_engine.skill_invocation import skill_block
        ctx = build_execution_context(skill_suffix=skill_block("proxy-optimize", "METHOD BODY"))
        self.assertEqual(self._join(self._agent(), ctx), self._OK)

    def test_a_skill_switched_off_or_the_users_alone_is_not_joined(self):
        for agent in (self._agent(enabled=False), self._agent(invocable=False)):
            ctx = build_execution_context()
            self.assertEqual(self._join(agent, ctx), self._OK)

    def test_a_tool_that_declares_none_brings_none(self):
        ctx = build_execution_context()
        self.assertEqual(self._join(self._agent(), ctx, name="read_file_lines"), self._OK)


class ToolListStabilityTest(unittest.TestCase):
    """The tools payload is byte-identical whenever nothing the user controls moved, so it is
    cached once per session.
    """

    TOOLS = [{"function": {"name": n}} for n in
             ("read_file_lines", "replace_in_file", "grep", "find_definition")]

    def _build(self, ec, query="update the parser module"):
        return pe.tools_for_context(
            query=query, execution_context=ec,
            tools=self.TOOLS, tool_caps=build_declared_registry(),
        )

    def test_tool_list_is_identical_across_discovery_state(self):
        before = self._build({})
        after = self._build(build_execution_context(searched=True, read_files={"x.py"}))
        self.assertEqual(before, after)

    def test_tool_list_is_identical_across_different_queries(self):
        """Cross-*query* stability, which the domain pruning used to break by design.

        A session's second request about a different subject must reuse the first's
        tokenized tool block, not invalidate it.
        """
        self.assertEqual(
            self._build({}, query="optimise ce solveur"),
            self._build({}, query="write a poem about the sea"),
        )

    def test_the_whole_advertised_surface_is_passed_through(self):
        # Nothing is dropped: the guarantee the removal of the two filters bought.
        self.assertEqual(self._build({}), self.TOOLS)

    def test_serialization_is_byte_identical(self):
        # Equality of dicts is not enough for a cache that hashes tokens: the rendered
        # JSON must match too, which it does only if key order is preserved as well.
        import json
        self.assertEqual(
            json.dumps(self._build({})),
            json.dumps(self._build(build_execution_context(searched=True, read_files={"x.py"}))),
        )


if __name__ == "__main__":
    unittest.main()
