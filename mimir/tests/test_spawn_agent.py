"""Contracts of the sub-agent spawn server.

The tool is the delegation channel: a broad sweep the orchestrator sends out instead of
paying for it in its own window. What is tested here is what makes that channel usable —
which tools a child may be given, the toolkit an exploration gets by default, the
anti-recursion, and the time budget it declares to its caller — none of which any
other test covered.
"""
from mimir.tests.support.agents import FakeAgent
from mimir.servers.agent_state.subagent import (
    brief, build, caller, human, jobs, limits, outcome, output, run, worktree,
)
from mimir.servers.agent_state.subagent.watcher import ChildWatcher
import asyncio
import contextlib
import tempfile
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock
from pathlib import Path
from mimir.client.core.turn_state import TurnState
from mimir.client.context.carry import CarryContext
from mimir.tests.support.modules import spec_for
from mimir.tests.support.agents import fake_agent, lent
from mimir.tests.support.state import pin_state_dir

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"


def _load(name: str, path: Path):
    spec = spec_for(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spawn = _load("server_spawn_agent", SERVERS_DIR / "agent_state" / "server_spawn_agent.py")


# What each fake server advertises when the child connects it: the tools, and the one
# capability that decides whether the child works or only reads. Connecting a server
# brings its siblings, which is exactly what the pruning has to undo.
_SERVER_TOOLS: dict[str, list[tuple[str, set]]] = {
    "files": [("read_file_lines", set()), ("write_file", {"plan_blocked"})],
    "search": [("grep_files", set())],
    "code_intel": [("find_definition", set())],
    "bash": [("bash_run", {"plan_readonly"})],
    "todo": [("todo_write", {"task_planning"}), ("todo_read", set())],
}

_GRANTABLE = {name: server for server, tools in _SERVER_TOOLS.items() for name, _ in tools}
# What the client marks as changing the tree: the caller knows, the spawn server does
# not. A child granted one of these gets a copy of the repository.
_WRITERS = sorted(name for _, tools in _SERVER_TOOLS.items() for name, caps in tools
                  if caps & {"plan_blocked", "plan_readonly"})


class _FakeAgent(FakeAgent):
    """A MimirAgent stand-in recording what the spawn server does to it."""

    def __init__(self, answer: str = "done", session_id: str | None = None):
        super().__init__()
        self.turn = TurnState()
        self.connected: list[str] = []
        self.model = "parent/model"
        # Taken at construction, as MimirAgent takes it: the approval manager below is
        # built here and captures the session it resolves its allowlist against, so a
        # stand-in that accepted it later would not exercise that ordering at all.
        self.session_id: str | None = session_id
        self.server_env: dict = {}
        self.tools: list[dict] = []
        self.tool_owner: dict = {}
        self.tool_caps: dict = {}
        self.mode = "agent"
        self.thinking_depth = 99
        self.run_kwargs: dict = {}
        self.carry = CarryContext({
            "read_files": {"/w/a.py", "/w/b.py"},
            "last_query_written_files": set(),
        })
        self._answer = answer

        # The real manager, not a stand-in: what a session grant is worth is decided
        # by its scope logic, and a namespace with a `approved_scopes` set would agree
        # with whatever the server did to it.
        from mimir.client.guardrails.policy.approval import ApprovalManager
        self.approvals = ApprovalManager(session_id=session_id)

    def approval_scope(self, tool_name: str, arguments: dict) -> str:
        """As MimirAgent derives it — the key a session grant is recorded under."""
        try:
            return self.approvals._approval_scope(
                tool_name, self.tool_owner.get(tool_name, "unknown"), arguments)
        except Exception:
            return ""

    # As MimirAgent does: the agent asks through whoever answers for the user.
    def request_tool_approval(self, tool_name, arguments, max_attempts=3):
        return self.host.human.approve_tool(self, tool_name, arguments, max_attempts)

    def request_path_approval(self, paths, tool_name, arguments=None):
        return self.host.human.approve_paths(self, paths, tool_name, arguments)

    def request_user_question(self, questions, origin=None, timeout_secs=None):
        return self.host.human.ask(self, questions, origin, timeout_secs)

    def apply_setting(self, name, value):
        if name == "approval_mode":
            self.approvals.approval_mode = value
        else:
            setattr(self, name, value)

    def seed_classification_from_caps(self): pass

    async def connect_servers(self, registry, on_error=None):
        from mimir.client.tools.capabilities import ToolCaps
        self.connected.extend(registry)
        for name in registry:
            for tool, caps in _SERVER_TOOLS.get(name, []):
                self.tools.append({"type": "function", "function": {"name": tool}})
                self.tool_owner[tool] = name
                self.tool_caps[tool] = ToolCaps(name=tool, capabilities=frozenset(caps))

    async def cleanup(self):
        pass

    def tool_names(self) -> set:
        return {t["function"]["name"] for t in self.tools}

    async def run(self, **kwargs):
        self.run_kwargs = kwargs
        return self._answer


def _run_child(tools: list[str] | None = None, answer: str = "done",
               agent: _FakeAgent | None = None, on_event=None,
               approval_mode: str = "manual", level: str = "build"):
    """Drive run_sub_agent against a fake agent and the real server catalog."""
    agent = agent or _FakeAgent(answer)
    with _patched_agent(agent):
        result = asyncio.run(build.run_sub_agent(
            "find X", "", list(tools or []), dict(_GRANTABLE), 5, approval_mode,
            on_event=on_event, level=level))
    return agent, result


@contextlib.contextmanager
def _patched_agent(agent: _FakeAgent):
    import mimir.client.agent_core as agent_core
    original = agent_core.MimirAgent

    def _factory(**kw):
        """The pre-built fake, told what the real constructor would have been told.

        The session has to be applied here rather than ignored: MimirAgent takes it as
        a constructor argument and hands it straight to its approval manager, so a
        stand-in that dropped it would let a regression in that wiring pass.
        """
        session_id = kw.get("session_id")
        if session_id is not None:
            agent.session_id = session_id
            agent.approvals.session_id = session_id
        return agent

    agent_core.MimirAgent = _factory
    # The tool points stdout at stderr on first use (its stdout is the JSON-RPC pipe);
    # under a test runner that would swallow the rest of the session's output.
    saved_stdout, output.stdout_silenced = sys.stdout, False
    try:
        yield agent
    finally:
        agent_core.MimirAgent = original
        sys.stdout = saved_stdout
        output.stdout_silenced = False


class ToolGrantTests(unittest.TestCase):
    """What the caller grants is what the child gets — no more, and nothing implied."""

    def test_naming_no_tool_explores_in_a_readonly_mode(self):
        """Read-only is the child's MODE, not a hand-kept list of servers.

        `files` is in an explorer's server set and carries the write tools; what stops
        it writing is the mode's capability filter and its dual-use call gate.
        """
        from mimir.client.config.models import READONLY_MODES
        agent, _ = _run_child()
        self.assertIn(agent.mode, READONLY_MODES)
        self.assertIn(agent.run_kwargs["mode"], READONLY_MODES)

    def test_a_writing_tool_puts_the_child_in_agent_mode(self):
        agent, _ = _run_child(["read_file_lines", "write_file"])
        self.assertEqual(agent.mode, "agent")
        self.assertEqual(agent.run_kwargs["mode"], "agent")

    def test_a_granted_shell_may_actually_run(self):
        """A child given the shell to build with, then held in a read-only mode, could
        not run the build it was delegated."""
        agent, _ = _run_child(["bash_run"])
        self.assertEqual(agent.mode, "agent")

    def test_reading_tools_alone_stay_read_only(self):
        from mimir.client.config.models import READONLY_MODES
        agent, _ = _run_child(["read_file_lines", "find_definition"])
        self.assertIn(agent.mode, READONLY_MODES)

    def test_only_the_granted_tools_survive_their_server(self):
        """Connecting a server brings its siblings; the grant has to be exact."""
        agent, _ = _run_child(["read_file_lines"])
        self.assertEqual(agent.tool_names(), {"read_file_lines"})
        self.assertEqual(set(agent.tool_owner), {"read_file_lines"})
        self.assertEqual(set(agent.tool_caps), {"read_file_lines"})

    def test_only_the_servers_the_grant_needs_are_started(self):
        agent, _ = _run_child(["read_file_lines"])
        self.assertEqual(agent.connected, ["files"])

    def test_an_exploration_gets_symbol_navigation_and_a_shell(self):
        """The set once said "code", which matches no server: an explorer with no
        symbol navigation and no grep is an explorer that reads whole files."""
        agent, _ = _run_child()
        self.assertIn("code_intel", agent.connected)
        self.assertIn("bash", agent.connected)
        self.assertIn("search", agent.connected)

    def test_no_child_ever_connects_the_spawn_server(self):
        """A child that can spawn its own children recurses without a budget."""
        for tools in (None, ["read_file_lines", "write_file"]):
            with self.subTest(tools=tools):
                agent, _ = _run_child(tools)
                self.assertNotIn("agent", agent.connected)

    def test_an_exploration_is_briefed_to_return_a_conclusion(self):
        agent, _ = _run_child()
        self.assertIn("CONCLUSION", agent.run_kwargs["query"])
        self.assertIn("find X", agent.run_kwargs["query"])

    def test_a_working_child_is_briefed_to_hand_over_before_its_time_runs_out(self):
        agent, _ = _run_child(["write_file"])
        query = agent.run_kwargs["query"]
        self.assertNotIn("CONCLUSION", query)
        self.assertIn("HANDOFF", query)

    def test_child_does_not_reason_out_loud(self):
        agent, _ = _run_child()
        self.assertEqual(agent.thinking_depth, 0)


class PayloadTests(unittest.TestCase):
    def test_files_read_comes_back_so_the_caller_can_record_the_evidence(self):
        _, result = _run_child()
        self.assertEqual(result["files_read"], ["/w/a.py", "/w/b.py"])

    def test_completed_is_false_when_the_step_budget_ran_out(self):
        _, result = _run_child(answer="Reached the maximum number of steps (5).")
        self.assertFalse(result["completed"])
        self.assertTrue(result["answer"])  # the partial answer is still informative

    def test_completed_is_true_on_a_clean_run(self):
        _, result = _run_child(None, answer="X is defined in a.py:12.")
        self.assertTrue(result["completed"])

    def test_an_empty_answer_is_not_a_completed_run(self):
        # The answer IS the payload: a blank one delegates nothing back, whatever the
        # child touched. Observed in the wild reported as ok/completed, which reads as
        # "ran, found nothing to say" — the parent then dropped delegation for the rest
        # of the run and did the whole sweep serially.
        _, result = _run_child(None, answer="   ")
        self.assertFalse(result["completed"])

    def test_an_empty_answer_reaches_the_caller_as_an_error(self):
        with _patched_agent(_FakeAgent(answer="")):
            out = asyncio.run(spawn.spawn_agent("find X"))
        self.assertEqual(out["status"], "error")
        self.assertFalse(out["completed"])
        # The files it did read still come back — that is where it got to.
        self.assertEqual(out["files_read"], ["/w/a.py", "/w/b.py"])


class ChildVisibilityTests(unittest.TestCase):
    """A child's events leave through a bound sink, never through ``emit()``'s print fallback
    into the JSON-RPC stdout.
    """

    def test_the_child_engine_gets_a_sink_instead_of_printing(self):
        seen: list = []
        agent, _ = _run_child(None, on_event=seen.append)
        self.assertIsNotNone(agent.run_kwargs["event_callback"])

    def test_the_tool_is_async_so_a_running_child_frees_the_loop(self):
        """FastMCP awaits a sync tool inline: a child blocking for its whole cap would
        block this server's loop, and a fan-out of calls would run one after another."""
        import inspect
        self.assertTrue(inspect.iscoroutinefunction(spawn.spawn_agent))

    def test_the_stream_itself_does_not_travel(self):
        """Tokens and diffs would cost far more than they show on a delegated run.

        Status used to be dropped with them, on the same reasoning. It does not belong
        with them: it is one line per step boundary, not one per token, and it is the
        only account of the model calls a step makes without calling a tool — see
        StatusForwardingTests."""
        self.assertIsNone(output.compact_event({"type": "token", "text": "hello"}))
        self.assertIsNone(output.compact_event({"type": "diff", "file": "a.py"}))

    def test_a_step_s_tokens_are_forwarded(self):
        self.assertEqual(
            output.compact_event({"type": "tool_tokens", "id": "c1", "call": 12, "result": 300}),
            {"v": 1, "t": "tk", "i": "c1", "c": 12, "r": 300})

    def test_a_forwarded_event_is_clipped_to_a_notification_sized_payload(self):
        out = output.compact_event({
            "type": "tool_call", "id": "c1", "name": "grep",
            "label": "x" * 500, "detail": "y" * 500,
        })
        self.assertEqual(out["t"], "tc")
        self.assertLessEqual(len(out["l"]), 120)
        self.assertLessEqual(len(out["d"]), 160)

    def test_a_full_queue_drops_the_event_rather_than_breaking_the_child(self):
        """Raising here would put the child's engine back on the print fallback."""
        import queue as _queue
        q = _queue.Queue(maxsize=1)
        counters: dict = {"dropped": 0}
        sink = output.make_child_sink(q, counters)
        sink({"type": "tool_call", "id": "c1", "name": "grep"})
        sink({"type": "tool_call", "id": "c2", "name": "grep"})  # no room left
        self.assertEqual(q.qsize(), 1)
        self.assertEqual(counters["dropped"], 1)


class _ElicitSession:
    """The long-lived MCP session a card rides on, recording what was put to the user."""

    def __init__(self, answer: str = ""):
        self.asked: list[dict] = []
        self._answer = answer

    async def elicit_form(self, message, requestedSchema):
        self.asked.append({"message": message, "schema": requestedSchema})
        if not self._answer:
            return types.SimpleNamespace(action="decline", content=None)
        return types.SimpleNamespace(
            action="accept",
            content={"answers": json.dumps([{"selected": [self._answer]}])},
        )


class _RecordingCtx:
    """A caller that listens: records what the tool reports while the child runs."""

    def __init__(self, fail: bool = False):
        self.reports: list[tuple] = []
        self._fail = fail
        # One per stdio connection, not one per request — which is the whole reason a
        # detached child can still raise a card.
        self.session = _ElicitSession()

    async def report_progress(self, progress, total=None, message=None):
        if self._fail:
            raise RuntimeError("broken pipe")
        self.reports.append((progress, message))


class _EmittingAgent(_FakeAgent):
    """A child that calls one tool before answering."""

    async def run(self, **kwargs):
        self.run_kwargs = kwargs
        sink = kwargs.get("event_callback")
        if sink:
            sink({"type": "tool_call", "id": "c1", "name": "grep",
                  "label": "Searching: ROUTER", "detail": "mimir/"})
            sink({"type": "tool_result", "id": "c1", "ok": True,
                  "summary": "3 matches", "duration_ms": 41})
        return self._answer


def run_tool(agent: _FakeAgent, ctx):
    with _patched_agent(agent):
        return asyncio.run(spawn.spawn_agent("find X", ctx=ctx))


class ProgressForwardingTests(unittest.TestCase):
    def test_the_child_s_tool_calls_reach_the_caller_in_order(self):
        ctx = _RecordingCtx()
        run_tool(_EmittingAgent("X is in a.py:12."), ctx)
        kinds = [json.loads(m)["t"] for _, m in ctx.reports]
        self.assertEqual(kinds, ["tc", "tr"])
        self.assertEqual(json.loads(ctx.reports[0][1])["n"], "grep")

    def test_the_progress_counter_only_moves_forward(self):
        ctx = _RecordingCtx()
        run_tool(_EmittingAgent(), ctx)
        counts = [p for p, _ in ctx.reports]
        self.assertEqual(counts, sorted(set(counts)))

    def test_the_answer_is_unchanged_by_any_of_this(self):
        ctx = _RecordingCtx()
        out = run_tool(_EmittingAgent("X is in a.py:12."), ctx)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["answer"], "X is in a.py:12.")
        self.assertTrue(out["completed"])
        self.assertEqual(out["files_read"], ["/w/a.py", "/w/b.py"])

    def test_a_caller_that_is_not_listening_changes_nothing(self):
        out = run_tool(_EmittingAgent("X is in a.py:12."), None)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["answer"], "X is in a.py:12.")

    def test_a_dead_channel_never_costs_the_run_its_answer(self):
        out = run_tool(_EmittingAgent("X is in a.py:12."), _RecordingCtx(fail=True))
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["answer"], "X is in a.py:12.")



class _MetaCtx(_RecordingCtx):
    """A caller that sends its approval mode in the request _meta, as the client does."""

    def __init__(self, mode):
        super().__init__()
        from mcp.types import RequestParams
        self.request_context = types.SimpleNamespace(
            meta=RequestParams.Meta(**{caller.APPROVAL_MODE_META: mode}))


class _BlockedAgent(_FakeAgent):
    """A child whose mode refused one action during its run."""

    async def run(self, **kwargs):
        self.run_kwargs = kwargs
        self.approvals.mode_blocked.append({"action": "Running: make", "needs": "auto"})
        return "Skipped the build: the approval mode does not allow it."


class ApprovalModeInheritanceTests(unittest.TestCase):
    def test_the_meta_key_matches_the_client_s(self):
        from mimir.client.guardrails.policy.approval import APPROVAL_MODE_META, ApprovalManager
        self.assertEqual(caller.APPROVAL_MODE_META, APPROVAL_MODE_META)
        self.assertEqual(caller.APPROVAL_MODES, ApprovalManager.APPROVAL_MODES)

    def test_the_child_runs_in_the_caller_s_mode(self):
        for mode in ("manual", "auto", "auto_all"):
            with self.subTest(mode=mode):
                agent = _FakeAgent()
                run_tool(agent, _MetaCtx(mode))
                self.assertEqual(agent.approvals.approval_mode, mode)


class _GrantsCtx(_RecordingCtx):
    """A caller sending its mode and the "always" scopes of the tools it may grant."""

    def __init__(self, scopes):
        super().__init__()
        from mcp.types import RequestParams
        self.request_context = types.SimpleNamespace(meta=RequestParams.Meta(**{
            caller.APPROVAL_MODE_META: "manual", caller.APPROVED_SCOPES_META: scopes}))


class ApprovedScopeInheritanceTests(unittest.TestCase):
    """An "always" the user gave the caller holds in its child: the same person."""

    def test_the_meta_key_matches_the_client_s(self):
        from mimir.client.config.models import APPROVED_SCOPES_META
        self.assertEqual(caller.APPROVED_SCOPES_META, APPROVED_SCOPES_META)

    def test_the_child_starts_with_the_caller_s_scopes(self):
        agent = _FakeAgent()
        run_tool(agent, _GrantsCtx(["bash:bash_run:make", "bench:bench_try"]))
        self.assertTrue({"bash:bash_run:make", "bench:bench_try"}
                        <= agent.approvals.approved_scopes)

    def test_without_them_the_child_starts_with_none(self):
        agent = _FakeAgent()
        run_tool(agent, _MetaCtx("manual"))
        self.assertEqual(agent.approvals.approved_scopes, set())


class UserChannelTests(unittest.TestCase):
    """What a sub-agent cannot decide reaches the person, or it does not run."""

    def test_a_blocking_child_can_reach_the_user(self):
        """Its call is still open, so its approvals and questions ride that session
        rather than being refused on the user's behalf."""
        agent = _FakeAgent()
        run_tool(agent, _MetaCtx("manual"))
        self.assertFalse(agent.approvals.unattended)
        # The person behind the child is the caller's user, reached through it.
        self.assertIsInstance(agent.host.human, human.RelayedHuman)

    def test_a_detached_child_can_reach_the_user_too(self):
        """A detached child can still raise a card: the elicitation callback belongs to the
        session, not the request.
        """
        agent = _FakeAgent()
        done = threading.Event()
        seen: dict = {}
        ctx = _GrantCtx()

        async def _drive(child, *a, **kw):
            seen["ask_session"] = kw.get("ask_session")
            seen["ask_loop"] = kw.get("ask_loop")
            done.set()
            return {"answer": "x", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive):
            asyncio.run(spawn.spawn_agent("axis", ctx=ctx, background=True))
            self.assertTrue(done.wait(5))
        self.assertIs(seen["ask_session"], ctx.session)
        self.assertIsNotNone(seen["ask_loop"])

    def test_a_caller_with_no_session_hands_over_no_channel(self):
        """Then the child runs unattended, exactly as it always did."""
        agent = _FakeAgent()
        done = threading.Event()
        seen: dict = {}

        async def _drive(child, *a, **kw):
            seen["ask_session"] = kw.get("ask_session")
            done.set()
            return {"answer": "x", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive):
            asyncio.run(spawn.spawn_agent("axis", ctx=None, background=True))
            self.assertTrue(done.wait(5))
        self.assertIsNone(seen["ask_session"])

    def test_the_cards_of_two_children_are_asked_one_at_a_time(self):
        """Several children work at once; several cards at once is a pile nobody can
        answer in order."""
        order: list[str] = []

        class _Ctx:
            def __init__(self, name):
                self.name = name
                self.session = self

            async def elicit_form(self, message, requestedSchema):
                order.append(f"{self.name}:in")
                await asyncio.sleep(0.05)
                order.append(f"{self.name}:out")
                return types.SimpleNamespace(action="decline", content=None)

        async def _both():
            await asyncio.gather(
                human.ask_the_user(_Ctx("a"), "h", "q", []),
                human.ask_the_user(_Ctx("b"), "h", "q", []),
            )

        asyncio.run(_both())
        self.assertIn(order, (["a:in", "a:out", "b:in", "b:out"],
                              ["b:in", "b:out", "a:in", "a:out"]))

    def test_allow_for_the_session_is_actually_recorded(self):
        """A grant has to outlive the card that asked for it.

        Recorded nowhere, "allow for the session" means the same question again at the
        next step — and the only sign of it is the user being asked twice.
        """
        answered: dict = {}

        class _Ctx:
            def __init__(self):
                self.session = self

            async def elicit_form(self, message, requestedSchema):
                answered["asked"] = True
                return types.SimpleNamespace(
                    action="accept",
                    content={"answers": json.dumps(
                        [{"selected": ["Allow for the session"]}])},
                )

        agent = _FakeAgent()
        agent.tool_owner["bash_run"] = "bash"
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True).start()
        human.install_user_channel(agent, _Ctx(), loop, "build the axis")
        approved, note = agent.request_tool_approval("bash_run", {"command": "make -j"})
        loop.call_soon_threadsafe(loop.stop)

        self.assertTrue(answered.get("asked"))
        self.assertTrue(approved)
        self.assertIn("session", note)
        # The next call of the same kind must not ask again: that is what the grant is.
        self.assertTrue(
            agent.approvals._is_scope_approved(
                "bash_run", "bash",
                agent.approval_scope("bash_run", {"command": "make -j"})),
            f"nothing was recorded: {agent.approvals.approved_scopes}")

    def test_a_card_says_which_sub_agent_is_asking(self):
        """A card names its sub-agent in ``x_mimir.origin``, as data the card renders as a badge."""
        session = _ElicitSession()
        agent = _FakeAgent()
        agent.session_id = "parent-1/subagents/sub-abc"
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True).start()
        human.install_user_channel(agent, session, loop, "vectorise the inner loop")
        approved, _ = agent.request_tool_approval("write_file", {"path": "/w/a.c"})
        loop.call_soon_threadsafe(loop.stop)

        self.assertFalse(approved)          # a declined card is not an approval
        origin = session.asked[0]["schema"]["x_mimir"]["origin"]
        self.assertEqual(origin["kind"], "subagent")
        self.assertEqual(origin["label"], "vectorise the inner loop")
        self.assertEqual(origin["session"], "parent-1/subagents/sub-abc")
        # The question is about the action; who is asking is the badge's job.
        self.assertIn("write_file", session.asked[0]["message"])

    def test_the_questions_of_a_child_carry_its_origin_too(self):
        """Not only approvals: a child that asks something must be attributable."""
        session = _ElicitSession(answer="Option A")
        agent = _FakeAgent()
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True).start()
        human.install_user_channel(agent, session, loop, "measure the tiling")
        out = agent.request_user_question(
            [{"header": "Layout", "question": "Row or column major?",
              "options": [{"label": "Option A"}]}])
        loop.call_soon_threadsafe(loop.stop)

        self.assertEqual(out["answers"][0]["selected"], ["Option A"])
        self.assertEqual(session.asked[0]["schema"]["x_mimir"]["origin"]["label"],
                         "measure the tiling")


class ParkedChildBudgetTests(unittest.TestCase):
    """Time a child spends waiting on the user is not counted against its budget."""

    def setUp(self):
        human.PAUSED.clear()
        self.addCleanup(human.PAUSED.clear)

    def _entry(self, elapsed: float):
        return {"state": "running", "started": time.time() - elapsed, "budget": 60,
                "session": "s/subagents/sub-1"}

    def test_a_child_past_its_budget_is_reported_lost(self):
        self.assertEqual(jobs.job_state(self._entry(120)), "unknown")

    def test_the_same_child_parked_on_a_card_is_not(self):
        human.record_pause("s/subagents/sub-1", 100)
        self.assertEqual(jobs.job_state(self._entry(120)), "running")

    def test_the_wait_is_added_up_across_cards(self):
        for _ in range(4):
            human.record_pause("s/subagents/sub-1", 30)
        self.assertEqual(human.paused_secs("s/subagents/sub-1"), 120)

    def test_another_child_s_wait_is_not_this_one_s(self):
        human.record_pause("s/subagents/sub-2", 100)
        self.assertEqual(jobs.job_state(self._entry(120)), "unknown")

    def test_no_or_unknown_mode_falls_back_to_manual(self):
        self.assertEqual(caller.approval_mode(None), "manual")
        self.assertEqual(caller.approval_mode(_MetaCtx("yolo")), "manual")
        agent = _FakeAgent()
        run_tool(agent, _RecordingCtx())
        self.assertEqual(agent.approvals.approval_mode, "manual")

    def test_what_the_mode_blocked_reaches_the_caller_and_the_run_is_not_complete(self):
        out = run_tool(_BlockedAgent(), _MetaCtx("manual"))
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["completed"])
        self.assertEqual(out["blocked_by_mode"],
                         [{"action": "Running: make", "needs": "auto"}])
        # What to do about it comes with it, not from the tool's description.
        self.assertIn("Tell the user which mode", out["blocked_note"])

    def test_a_clean_run_reports_nothing_blocked(self):
        _, result = _run_child(["write_file"], answer="done", approval_mode="auto")
        self.assertEqual(result["blocked_by_mode"], [])
        self.assertNotIn("blocked_note", result)
        self.assertTrue(result["completed"])


class _ModelCtx(_RecordingCtx):
    """A caller sending its current model in the request _meta, as the client does."""

    def __init__(self, model):
        super().__init__()
        from mcp.types import RequestParams
        self.request_context = types.SimpleNamespace(
            meta=RequestParams.Meta(**{caller.CALLER_MODEL_META: model}))


_SERVED = [{"id": "RedHatAI/GLM-5.3-Flash-NVFP4"},
           {"id": "deepseek-ai/DeepSeek-V4.1-Flash"},
           {"id": "Qwen/Qwen3-0.6B"}]


class SubAgentModelTests(unittest.TestCase):
    """The child runs on the caller's model, or on a served one the caller names."""

    def _spawn(self, ctx, **kwargs):
        built: list[str] = []
        agent = _FakeAgent()
        import mimir.client.agent_core as agent_core
        saved = spawn._SERVED_MODELS
        spawn._SERVED_MODELS = _SERVED
        try:
            with _patched_agent(agent):
                agent_core.MimirAgent = lambda **kw: built.append(kw.get("model")) or agent
                out = asyncio.run(spawn.spawn_agent("find X", ctx=ctx, **kwargs))
        finally:
            spawn._SERVED_MODELS = saved
        return out, built

    def test_the_meta_key_matches_the_client_s(self):
        from mimir.client.config.models import CALLER_MODEL_META
        self.assertEqual(caller.CALLER_MODEL_META, CALLER_MODEL_META)

    def test_without_a_model_the_child_follows_the_caller_s_current_one(self):
        """The env was frozen at spawn: a mid-session switch reaches the child via _meta."""
        out, built = self._spawn(_ModelCtx("deepseek-ai/DeepSeek-V4.1-Flash"))
        self.assertEqual(built, ["deepseek-ai/DeepSeek-V4.1-Flash"])
        self.assertEqual(out["model"], "deepseek-ai/DeepSeek-V4.1-Flash")

    def test_a_served_model_the_caller_names_runs_the_child(self):
        out, built = self._spawn(_ModelCtx("deepseek-ai/DeepSeek-V4.1-Flash"),
                                 model="RedHatAI/GLM-5.3-Flash-NVFP4")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(built, ["RedHatAI/GLM-5.3-Flash-NVFP4"])

    def test_an_unserved_model_is_refused_with_the_served_list(self):
        out, built = self._spawn(_ModelCtx("deepseek-ai/DeepSeek-V4.1-Flash"), model="glm")
        self.assertEqual(out["status"], "error")
        self.assertIn("RedHatAI/GLM-5.3-Flash-NVFP4", out["error"])
        self.assertNotIn("Qwen/Qwen3-0.6B", out["error"])
        self.assertEqual(built, [])

    def test_a_model_the_catalog_marks_not_delegable_is_refused(self):
        out, built = self._spawn(_ModelCtx("deepseek-ai/DeepSeek-V4.1-Flash"),
                                 model="Qwen/Qwen3-0.6B")
        self.assertEqual(out["status"], "error")
        self.assertIn("cannot run a sub-agent", out["error"])
        self.assertEqual(built, [])

    def test_naming_the_caller_s_own_model_needs_no_catalog_check(self):
        """Even when the endpoint lists nothing (Ollama, Anthropic) the own model runs."""
        saved = _SERVED[:]
        _SERVED.clear()
        try:
            out, built = self._spawn(_ModelCtx("m"), model="m")
        finally:
            _SERVED.extend(saved)
        self.assertEqual(built, ["m"])
        self.assertEqual(out["status"], "ok")


@contextlib.contextmanager
def _no_real_worktree():
    """Keep a child that writes from cutting an actual branch of this repository.

    Granting a writing tool is what earns a copy of the repository; tests about what
    else that grant earns (its budget, its detachment) have no business creating one.
    """
    wt = {"repo": "/repo", "branch": "mimir/sub-test", "path": "/tmp/copy", "base": "b0",
          "subdir": ""}
    # Where each is called from: the server cuts the copy, the run hands it back.
    with mock.patch.object(spawn, "create_worktree", return_value=(wt, "")), \
            mock.patch.object(build, "finish_worktree", return_value={"kept": True}):
        yield


class _GrantCtx(_RecordingCtx):
    """A caller sending what it may grant, its mode and its rung, as the client does."""

    def __init__(self, grantable=None, mode="agent", level="build"):
        super().__init__()
        from mcp.types import RequestParams
        self.request_context = types.SimpleNamespace(meta=RequestParams.Meta(**{
            caller.GRANTABLE_TOOLS_META: dict(_GRANTABLE if grantable is None else grantable),
            caller.GRANTABLE_WRITERS_META: list(_WRITERS),
            caller.CALLER_MODE_META: mode,
            caller.SUBAGENT_LEVEL_META: level,
        }))


class GrantRefusalTests(unittest.TestCase):
    """A name the caller cannot grant is refused, and nothing is started."""

    def _spawn(self, ctx, **kwargs):
        agent = _FakeAgent()
        with _patched_agent(agent):
            return asyncio.run(spawn.spawn_agent("find X", ctx=ctx, **kwargs)), agent

    def test_the_meta_keys_match_the_client_s(self):
        from mimir.client.config.models import CALLER_MODE_META, GRANTABLE_TOOLS_META
        self.assertEqual(caller.GRANTABLE_TOOLS_META, GRANTABLE_TOOLS_META)
        self.assertEqual(caller.CALLER_MODE_META, CALLER_MODE_META)

    def test_a_granted_tool_runs(self):
        out, agent = self._spawn(_GrantCtx(), tools=["read_file_lines"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["tools"], ["read_file_lines"])
        self.assertEqual(agent.tool_names(), {"read_file_lines"})

    def test_a_tool_the_caller_cannot_grant_is_refused_with_what_it_can(self):
        out, agent = self._spawn(_GrantCtx(), tools=["read_file_lines", "memory_add"])
        self.assertEqual(out["status"], "error")
        self.assertIn("memory_add", out["error"])
        self.assertIn("read_file_lines", out["error"])
        self.assertEqual(agent.connected, [])   # nothing was started

    def test_a_caller_in_a_readonly_mode_has_nothing_writing_to_grant(self):
        """Plan mode is not worked around by delegating: the table the caller sends is
        computed under its own mode, so the writing tools are simply not in it."""
        readonly = {k: v for k, v in _GRANTABLE.items() if k != "write_file"}
        out, _ = self._spawn(_GrantCtx(readonly, mode="plan"), tools=["write_file"])
        self.assertEqual(out["status"], "error")

    def test_without_a_table_only_an_exploration_runs(self):
        """An unknown caller vouches for nothing, so it grants nothing."""
        out, _ = self._spawn(_RecordingCtx(), tools=["read_file_lines"])
        self.assertEqual(out["status"], "error")
        out, agent = self._spawn(_RecordingCtx())
        self.assertEqual(out["status"], "ok")
        self.assertIn("files", agent.connected)


class SubAgentLevelTests(unittest.TestCase):
    """The rung the user set, read off the call rather than guessed."""

    def test_the_meta_keys_and_the_rungs_match_the_client_s(self):
        from mimir.client.config.settings import SUBAGENT_LEVELS
        from mimir.client.config.models import (
            GRANTABLE_WRITERS_META, SUBAGENT_LEVEL_META,
        )
        self.assertEqual(caller.SUBAGENT_LEVEL_META, SUBAGENT_LEVEL_META)
        self.assertEqual(caller.GRANTABLE_WRITERS_META, GRANTABLE_WRITERS_META)
        self.assertEqual(caller.SUBAGENT_LEVELS, SUBAGENT_LEVELS)

    def test_there_is_no_rung_for_writing_in_the_shared_tree(self):
        """Two sub-agents editing one tree overwrite each other in silence, and no
        instruction to a model prevents that. So writing means a copy, or nothing."""
        self.assertEqual(caller.SUBAGENT_LEVELS, ("explore", "build"))

    def test_an_absent_or_unknown_rung_is_the_weakest(self):
        self.assertEqual(caller.subagent_level(_RecordingCtx()), "explore")
        self.assertEqual(caller.subagent_level(_GrantCtx(level="everything")), "explore")

    def test_at_explore_a_writing_tool_does_not_buy_agent_mode(self):
        """The caller should not have been able to grant one; if one arrives anyway,
        the rung still decides how the child runs."""
        from mimir.client.config.models import READONLY_MODES
        agent, _ = _run_child(["write_file"], level="explore")
        self.assertIn(agent.mode, READONLY_MODES)

    def test_at_explore_a_reading_child_still_runs_in_the_shared_tree(self):
        """Nothing to isolate: it cannot write, so it costs no branch."""
        agent, _ = _run_child(["read_file_lines"], level="explore")
        self.assertEqual(agent.server_env.get("MCP_FILES_ROOT"), None)


class ForgottenJobTests(unittest.TestCase):
    """A detached sub-agent outlives the process that started it.

    ``_JOBS`` is this server's memory; the card the child left is the record. A spawn
    server restarted since the run was detached must answer from the card rather than
    claim the handle never existed — the answer it is being asked for is right there.
    """

    def _with_card(self, card: dict, job_key: str = "sub-abcd1234"):
        from mimir.shared.paths import state as state_paths
        tmp = tempfile.mkdtemp()
        directory = os.path.join(tmp, "sessions", "parent-1", "subagents", job_key)
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "subagent.json"), "w", encoding="utf-8") as fh:
            json.dump(card, fh)
        self.addCleanup(shutil.rmtree, tmp, True)
        return mock.patch.object(state_paths, "state_dir", return_value=tmp), \
            mock.patch.object(state_paths, "active_session_id", return_value="parent-1")

    def _ask(self, card: dict, op: str = "result", job_key: str = "sub-abcd1234"):
        state, session = self._with_card(card, job_key)
        with state, session, mock.patch.dict(jobs.JOBS, {}, clear=True):
            return spawn.subagent_job(op=op, job_key=job_key)

    def test_a_finished_run_answers_from_its_card(self):
        out = self._ask({
            "session": "parent-1/subagents/sub-abcd1234", "task": "measure the tiling",
            "state": "finished", "completed": True, "answer": "3.4x on the inner loop",
            "tools": ["bash_run"], "model": "m", "files_written": ["kernel.c"],
            "started_at": "2026-09-23T10:00:00", "ended_at": "2026-09-23T10:04:00",
        })
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["answer"], "3.4x on the inner loop")
        self.assertTrue(out["completed"])
        self.assertEqual(out["files_written"], ["kernel.c"])
        self.assertEqual(out["elapsed_secs"], 240)

    def test_the_cards_own_word_travels_beside_the_watchers(self):
        """"abandoned" is terminal and delivered nothing, which is "crashed" to a
        watcher — but a caller told only that would look for a crash there was not."""
        out = self._ask({"state": "abandoned", "answer": "got as far as X",
                         "task": "t", "started_at": "2026-09-23T10:00:00"})
        self.assertEqual(out["state"], "crashed")
        self.assertEqual(out["outcome"], "abandoned")

    def test_a_card_left_running_by_a_dead_process_is_not_still_running(self):
        """Its state is only ever written by the process that spawned it. Reported as
        running, a watcher would poll a thread that no longer exists for ever."""
        out = self._ask({"state": "running", "pid": 2 ** 22, "task": "t",
                         "started_at": "2026-09-23T10:00:00"})
        self.assertEqual(out["state"], "unknown")

    def test_a_card_left_running_by_a_living_process_still_is(self):
        out = self._ask({"state": "running", "pid": os.getpid(), "task": "t",
                         "started_at": "2026-09-23T10:00:00"}, op="status")
        self.assertEqual(out["state"], "running")

    def test_a_handle_with_no_card_at_all_is_still_refused(self):
        state, session = self._with_card({"state": "finished"}, "sub-aaaa1111")
        with state, session, mock.patch.dict(jobs.JOBS, {}, clear=True):
            out = spawn.subagent_job(op="result", job_key="sub-bbbb2222")
        self.assertEqual(out["status"], "error")
        self.assertIn("sub-bbbb2222", out["error"])

    def test_a_job_this_process_still_holds_is_never_read_off_disk(self):
        """The card is written once, at the end; the entry is live. Preferring the card
        would answer a running child's question with a blank."""
        entry = {"state": "running", "started": time.time(), "budget": 600,
                 "task": "live", "session": "s", "model": "m", "tools": [],
                 "phase": "reading", "result": None, "child": {}}
        state, session = self._with_card({"state": "finished", "answer": "stale"})
        with state, session, mock.patch.dict(
                jobs.JOBS, {"sub-abcd1234": entry}, clear=True):
            out = spawn.subagent_job(op="status", job_key="sub-abcd1234")
        self.assertEqual(out["state"], "running")
        self.assertEqual(out["phase"], "reading")


class _PollingAgent(_FakeAgent):
    """A child agent whose status op answers a scripted sequence of states."""

    def __init__(self, states: list[str], summary: dict | None = None) -> None:
        super().__init__(session_id="parent/subagents/sub-1a2b3c4d")
        self._states = list(states)
        self._summary = summary or {}
        self.polls = 0
        self.observed: list[bool] = []

    async def run_tool(self, tool: str, args: dict, execution_context=None,
                        record_observations: bool = True) -> str:
        self.observed.append(record_observations)
        if args.get("op") == "output":
            return json.dumps(self._summary)
        self.polls += 1
        return json.dumps({"state": self._states.pop(0) if self._states else "done"})


def _bash_descriptor(job_key: str = "k1") -> dict:
    """What the bash server hands a child out, its directory in the op args."""
    from mimir.shared.jobs import shell_descriptor
    return shell_descriptor(job_key,
                            f"/state/sessions/parent/subagents/sub-1a2b3c4d/jobs/{job_key}")


class AChildKeepsItsJournalTests(unittest.TestCase):
    """A child's session has the journal a conversation's has, in the same format."""

    def setUp(self) -> None:
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        pin_state_dir(self, state.name)

    def _run(self, session: str) -> None:
        async def _drive(*a, **kw):
            on_event = a[6]
            on_event({"type": "notice", "notice": "skill", "skill": "parser", "how": "loaded"})
            on_event({"type": "nudge_injected", "category": "todo"})
            return {"answer": "the parser is fine", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(_FakeAgent()), mock.patch.object(build, "drive_sub_agent", _drive):
            asyncio.run(build.run_sub_agent("check the parser", "", [], {}, 4,
                                            lambda ev: None, session=session))

    def test_the_task_its_events_and_its_answer_are_journaled_in_order(self) -> None:
        from mimir.client.session.journal import read_transcript
        self._run("parent/subagents/sub-1")
        events = read_transcript("parent/subagents/sub-1")
        self.assertEqual([e["type"] for e in events],
                         ["query", "notice", "nudge_injected", "answer"])
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4])
        self.assertEqual(events[0]["text"], "check the parser")
        self.assertEqual(events[-1]["text"], "the parser is fine")

    def test_its_nudges_count_with_its_conversation(self) -> None:
        from mimir.client.session.jobs_on_disk import subagent_sessions
        from mimir.client.session.journal import nudge_counts
        self._run("parent/subagents/sub-1")
        sessions = ["parent", *subagent_sessions("parent")]
        self.assertEqual(nudge_counts(sessions), {"todo": 1})


class AChildWatchesItsOwnRunsTests(unittest.TestCase):
    """A sub-agent holds its own detached runs with its own watcher, instead of waiting them
    out in-turn.
    """

    def setUp(self) -> None:
        # The child writes the runs it holds into its session directory.
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = state.name
        env = mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state.name})
        env.start()
        self.addCleanup(env.stop)
        self._intervals = (ChildWatcher.first_interval,
                           ChildWatcher.max_interval)
        # Long enough that a watch registered here is still in flight when the
        # assertion runs. The tests about a run *finishing* shorten it themselves.
        self._schedule(5.0)

    def tearDown(self) -> None:
        (ChildWatcher.first_interval,
         ChildWatcher.max_interval) = self._intervals

    @staticmethod
    def _schedule(seconds: float) -> None:
        ChildWatcher.first_interval = ChildWatcher.max_interval = seconds

    @staticmethod
    def _watcher(agent, **kw):
        return ChildWatcher(
            agent=agent, origin=human.child_origin(agent, "port the solver to AVX-512"),
            **kw)

    def _run(self, body) -> None:
        asyncio.run(body())

    def test_a_child_is_lent_a_watcher_and_a_steer_channel_as_a_conversation_is(self) -> None:
        """What makes the difference: with a watcher lent the launch is registered.

        ``background.maybe_register_background_job`` reads the host's watcher, so this is
        the whole of why a child ends its step instead of waiting.
        """
        async def _drive(*a, **kw):
            return {"answer": "", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(_FakeAgent()) as agent, \
             mock.patch.object(build, "drive_sub_agent", _drive):
            asyncio.run(build.run_sub_agent(
                "a task", "", [], {}, 4, lambda ev: None, session="parent/subagents/s1"))
        self.assertIsInstance(agent.host.watcher, ChildWatcher)
        self.assertTrue(callable(agent.host.steer))

    def _published(self) -> list[dict]:
        path = os.path.join(self.state, "sessions", "parent", "subagents",
                            "sub-1a2b3c4d", "runs.json")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["runs"]

    def test_the_runs_it_holds_are_written_for_the_callers_panel(self) -> None:
        """The child runs in the spawn server's process; the panel is drawn in the
        client's, so what it holds reaches the panel through its session directory —
        named after the child, and emptied once the caller takes them over."""
        os.makedirs(os.path.join(self.state, "sessions", "parent", "subagents",
                                 "sub-1a2b3c4d"))
        watcher = self._watcher(_PollingAgent(["running"] * 50))

        async def body():
            self.assertTrue(watcher.register(_bash_descriptor()))
            runs = self._published()
            self.assertEqual([r["job_key"] for r in runs], ["k1"])
            self.assertEqual(runs[0]["origin"]["kind"], "subagent")
            self.assertEqual(runs[0]["origin"]["label"], "port the solver to AVX-512")
            watcher.handover()
            self.assertEqual(self._published(), [])
            await watcher.close()

        self._run(body)

    def test_a_finished_run_reaches_the_child_as_a_steer(self) -> None:
        """And in the words every wake in the system is written in.

        ``jobs.wakes.wake_text`` relays what the server recorded rather than inventing a
        next step, which is exactly as true for a child as for the conversation.
        """
        self._schedule(0.0)
        agent = _PollingAgent(["running", "done"],
                              summary={"next_step": "Read the log, then re-measure."})
        watcher = self._watcher(agent)

        async def body():
            self.assertTrue(watcher.register(_bash_descriptor()))
            await asyncio.sleep(0.05)
            steers = watcher.drain_steers()
            self.assertEqual(len(steers), 1)
            self.assertIn("Read the log, then re-measure.", steers[0])
            self.assertEqual(watcher.drain_steers(), [])   # popped, not re-read
            await watcher.close()

        self._run(body)

    def test_a_run_going_wrong_reaches_the_child_at_once(self) -> None:
        """The conversation's check-ins, as steers: a build that fails at minute three is
        heard at minute three, not when it ends."""
        self._schedule(0.0)

        class _Failing(_PollingAgent):
            async def run_tool(self, tool, args, execution_context=None,
                               record_observations: bool = True) -> str:
                self.polls += 1
                if self.polls == 1:
                    return json.dumps({"state": "running",
                                       "log_tail": ["it 12 residual = nan"]})
                return json.dumps({"state": "running" if self.polls < 4 else "crashed"})

        watcher = self._watcher(_Failing([]))

        async def body():
            self.assertTrue(watcher.register(_bash_descriptor()))
            await asyncio.sleep(0.05)
            steers = watcher.drain_steers()
            # The alert while it runs, then its end: two steers, in that order.
            self.assertEqual(len(steers), 2, steers)
            self.assertIn("ALERT", steers[0])
            self.assertIn("carry on with what you were doing", steers[0])
            self.assertNotIn("ALERT", steers[1])
            await watcher.close()

        self._run(body)

    def test_a_watched_run_is_what_the_dispatch_guards_consult(self) -> None:
        """They used to abstain inside a child for want of anything to ask.

        So a child could be told to end its turn and then poll the run anyway, which is
        the one thing the note it is given says not to do.
        """
        agent = _PollingAgent(["running"] * 10)
        watcher = self._watcher(agent)

        async def body():
            watcher.register(_bash_descriptor())
            await asyncio.sleep(0.02)
            self.assertEqual([d["job_key"] for d in watcher.watched()], ["k1"])
            await watcher.close()
            self.assertEqual(watcher.watched(), [])

        self._run(body)

    def test_a_descriptor_naming_no_status_op_is_refused(self) -> None:
        """Nothing to poll is nothing to promise, and the refusal is the message.

        ``False`` is what sends the caller back to waiting in-turn; a silent accept is
        how a run finishes into nothing with no line anywhere to explain it.
        """
        watcher = self._watcher(_FakeAgent())
        self.assertFalse(watcher.register({"job_key": "k1"}))
        self.assertFalse(watcher.register({"status_op": {"tool": "bash_job"}}))
        self.assertFalse(watcher.register("not a descriptor"))
        self.assertEqual(watcher.watched(), [])

    def test_the_probes_are_never_credited_to_the_child(self) -> None:
        self._schedule(0.0)
        agent = _PollingAgent(["running", "done"])
        watcher = self._watcher(agent)

        async def body():
            watcher.register(_bash_descriptor())
            await asyncio.sleep(0.05)
            self.assertTrue(agent.observed)
            self.assertNotIn(True, agent.observed)
            await watcher.close()

        self._run(body)

    def test_a_handover_names_the_directory_the_parent_must_read(self) -> None:
        """A handover qualifies the job key with the child's session, or the parent would read it
        as ``unknown``.
        """
        agent = _PollingAgent(["running"] * 10)
        watcher = self._watcher(agent)

        async def body():
            watcher.register(_bash_descriptor())
            # A Slurm job needs no qualifying: its state lives in a controller that
            # answers any session, which is why this keys on run_dir and not on a name.
            watcher.register({"server": "hpc", "kind": "batch-job",
                              "job_key": "4100",
                              "status_op": {"tool": "cluster_job_status",
                                            "args": {"job_id": "4100"}}})
            await asyncio.sleep(0.02)
            handed = {d["job_key"]: d for d in watcher.handover()}
            self.assertEqual(
                handed["k1"]["status_op"]["args"]["run_dir"],
                "/state/sessions/parent/subagents/sub-1a2b3c4d/jobs/k1")
            self.assertEqual(handed["k1"]["summary_op"]["args"]["run_dir"],
                             handed["k1"]["run_dir"])
            self.assertEqual(handed["4100"]["status_op"]["args"],
                             {"job_id": "4100"})
            await watcher.close()

        self._run(body)

    def test_a_handed_over_run_names_the_child_that_launched_it(self) -> None:
        agent = _PollingAgent(["running"] * 10)
        watcher = self._watcher(agent)

        async def body():
            watcher.register(_bash_descriptor())
            await asyncio.sleep(0.02)
            origin = watcher.handover()[0]["origin"]
            self.assertEqual(origin["kind"], "subagent")
            self.assertEqual(origin["label"], "port the solver to AVX-512")
            self.assertEqual(origin["session"], "parent/subagents/sub-1a2b3c4d")
            await watcher.close()

        self._run(body)

    def test_once_handed_over_a_run_is_the_parents_and_only_the_parents(self) -> None:
        """One voice answers for one run.

        The child's answer has already been read by the time it hands over, so steering
        it about the same run would have two agents reporting it — and the one still
        working on it is the parent.
        """
        self._schedule(0.0)
        agent = _PollingAgent(["running", "done"])
        watcher = self._watcher(agent)

        async def body():
            watcher.register(_bash_descriptor())
            watcher.handover()
            await asyncio.sleep(0.05)
            self.assertEqual(watcher.drain_steers(), [])
            # And nothing new is taken on afterwards.
            self.assertFalse(watcher.register(_bash_descriptor("k2")))
            await watcher.close()

        self._run(body)

    def test_a_completion_is_also_an_activity_line(self) -> None:
        """A detached child is read through its activity file, and a run landing in one
        is precisely what was invisible there."""
        self._schedule(0.0)
        seen: list = []
        agent = _PollingAgent(["done"])
        watcher = self._watcher(agent, on_activity=seen.append)

        async def body():
            watcher.register(_bash_descriptor())
            await asyncio.sleep(0.05)
            self.assertEqual([e["type"] for e in seen], ["notice"])
            self.assertEqual(seen[0]["job_key"], "k1")
            await watcher.close()

        self._run(body)


class SubSessionTests(unittest.TestCase):
    """Each child writes under its own session, below the caller's."""

    def _session_of(self, ctx=None):
        agent = _FakeAgent()
        with _patched_agent(agent):
            out = asyncio.run(spawn.spawn_agent("find X", ctx=ctx or _GrantCtx()))
        return out, agent

    def test_the_child_hands_its_own_session_to_the_servers_it_starts(self):
        out, agent = self._session_of()
        self.assertTrue(out["session"])
        self.assertEqual(agent.server_env, {"MIMIR_SESSION_ID": out["session"]})

    def test_a_sub_session_is_stored_under_its_parent(self):
        from mimir.shared.paths import state as state_paths
        with mock.patch.object(state_paths, "active_session_id", return_value="parent-1"):
            out, _ = self._session_of()
        self.assertTrue(out["session"].startswith("parent-1/subagents/sub-"))

    def test_the_child_itself_knows_its_session(self):
        """Not only its servers: the agent resolves its own todo file and advertises its
        scratchpad from this, and several children share one process."""
        out, agent = self._session_of()
        self.assertEqual(agent.session_id, out["session"])

    def test_two_children_never_share_a_session(self):
        first, _ = self._session_of()
        second, _ = self._session_of()
        self.assertNotEqual(first["session"], second["session"])

    def test_the_run_is_recorded_for_the_panel(self):
        from mimir.shared.paths import state as state_paths
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(state_paths, "state_dir", return_value=tmp), \
                 mock.patch.object(state_paths, "active_session_id", return_value="parent-1"):
                out, _ = self._session_of()
            card = json.loads((Path(tmp) / "sessions" / out["session"] / "subagent.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(card["task"], "find X")
        self.assertEqual(card["state"], "finished")
        self.assertTrue(card["completed"])

    def test_the_card_is_titled_by_the_caller_s_sentence_about_the_call(self):
        from mcp.types import RequestParams
        from mimir.client.config.models import CALLER_DOING_META
        from mimir.shared.paths import state as state_paths
        self.assertEqual(caller.CALLER_DOING_META, CALLER_DOING_META)
        ctx = _GrantCtx()
        meta = ctx.request_context.meta.model_dump()
        meta[CALLER_DOING_META] = "  profiling the halo\n exchange  "
        ctx.request_context.meta = RequestParams.Meta(**meta)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(state_paths, "state_dir", return_value=tmp), \
                 mock.patch.object(state_paths, "active_session_id", return_value="parent-1"), \
                 _patched_agent(_FakeAgent()):
                out = asyncio.run(spawn.spawn_agent("find X", ctx=ctx))
                untitled = asyncio.run(spawn.spawn_agent("find Y", ctx=_GrantCtx()))
            card, bare = (json.loads((Path(tmp) / "sessions" / o["session"] / "subagent.json")
                                     .read_text(encoding="utf-8")) for o in (out, untitled))
        self.assertEqual(card["title"], "profiling the halo exchange")
        self.assertNotIn("title", bare)

    def test_the_card_keeps_what_the_caller_put_before_the_task(self):
        from mimir.shared.paths import state as state_paths
        agent = _FakeAgent()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(state_paths, "state_dir", return_value=tmp), \
                 mock.patch.object(state_paths, "active_session_id", return_value="parent-1"), \
                 _patched_agent(agent):
                out = asyncio.run(spawn.spawn_agent(
                    "find X", context="X was last seen in solver.c", ctx=_GrantCtx()))
            card = json.loads((Path(tmp) / "sessions" / out["session"] / "subagent.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(card["context"], "X was last seen in solver.c")


class TimeBudgetTests(unittest.TestCase):
    """A child's time budget follows its rung, through the same test that gives it a copy of
    the repository.
    """

    def _budget(self, ctx, **kwargs):
        """The budget the run was actually given.

        A long budget detaches the child, so its driver runs on a thread of its own:
        wait for it before reading, or the next test's patch catches a stray call from
        this one's thread and the two answers swap.
        """
        agent = _FakeAgent()
        seen: dict = {}
        entered = threading.Event()

        async def _drive(*a, **kw):
            seen.update(kw)
            entered.set()
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive), \
                _no_real_worktree():
            out = asyncio.run(spawn.spawn_agent("find X", ctx=ctx, **kwargs))
            self.assertTrue(entered.wait(5), "the sub-agent never started")
        return seen.get("budget"), out

    def test_a_reconnaissance_gets_an_hour(self):
        budget, _ = self._budget(_GrantCtx())
        self.assertEqual(budget, limits.SUBAGENT_EXPLORE_BUDGET_SECS)
        self.assertEqual(budget, 3600)

    def test_a_child_that_writes_gets_eight_hours(self):
        budget, _ = self._budget(_GrantCtx(level="build"), tools=["write_file"])
        self.assertEqual(budget, limits.SUBAGENT_WORKING_BUDGET_SECS)
        self.assertEqual(budget, 28800)

    def test_at_explore_a_writing_tool_buys_no_extra_time(self):
        """The rung is the user's decision; a grant that slipped through does not
        rewrite it, exactly as it does not buy a copy of the repository."""
        budget, _ = self._budget(_GrantCtx(level="explore"), tools=["write_file"])
        self.assertEqual(budget, limits.SUBAGENT_EXPLORE_BUDGET_SECS)

    def test_a_caller_may_ask_for_less(self):
        budget, _ = self._budget(_GrantCtx(), time_budget_secs=120)
        self.assertEqual(budget, 120)

    def test_but_not_for_more_than_its_rung_allows(self):
        budget, _ = self._budget(_GrantCtx(), time_budget_secs=99999)
        self.assertEqual(budget, limits.SUBAGENT_EXPLORE_BUDGET_SECS)

    def test_nor_for_less_than_a_run_can_use(self):
        budget, _ = self._budget(_GrantCtx(), time_budget_secs=1)
        self.assertEqual(budget, limits.SUBAGENT_MIN_BUDGET_SECS)

    def test_no_ceiling_on_tool_call_steps(self):
        """A step count cut long work off for a reason unrelated to its difficulty.
        The agent loop reads 0 as unbounded."""
        self.assertEqual(limits.SUBAGENT_MAX_STEPS, 0)
        agent = _FakeAgent()
        seen: dict = {}

        async def _drive(*a, **kw):
            seen["max_steps"] = a[5] if len(a) > 5 else kw.get("max_steps")
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive):
            asyncio.run(spawn.spawn_agent("find X", ctx=_GrantCtx()))
        self.assertEqual(seen["max_steps"], 0)

    def test_the_brief_no_longer_promises_a_step_ceiling(self):
        self.assertNotIn("tool-call steps:", brief.WORK_BRIEF)
        self.assertIn("as many tool-call steps as the work needs", brief.WORK_BRIEF)


class LongRunTests(unittest.TestCase):
    """A call waits on its child as long as it can; a child still working then carries on
    detached, and its budget stops it wherever it is."""

    def _spawn(self, ctx, drive_secs: float = 0.0, **kwargs):
        agent = _FakeAgent()
        done = threading.Event()

        async def _drive(*a, **kw):
            await asyncio.sleep(drive_secs)
            done.set()
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive), \
                _no_real_worktree():
            out = asyncio.run(spawn.spawn_agent("axis", ctx=ctx, **kwargs))
            done.wait(5)
        return out

    def test_a_child_with_hours_of_budget_still_answers_in_place(self):
        out = self._spawn(_GrantCtx(level="build"), tools=["write_file"])
        self.assertNotIn("background_job", out)
        self.assertEqual(out["answer"], "done")

    def test_a_child_still_working_when_the_call_can_wait_no_longer_carries_on(self):
        with mock.patch.object(limits, "SUBAGENT_BLOCKING_WAIT_SECS", 0.3):
            out = self._spawn(_GrantCtx(), drive_secs=1.0)
        self.assertEqual(out["status"], "ok")
        self.assertIn("background_job", out)
        self.assertIn("carries on in the background", out["note"])
        self.assertIn("about an hour", out["note"])

    def test_a_short_child_still_answers_in_place(self):
        out = self._spawn(_GrantCtx())
        self.assertNotIn("background_job", out)
        self.assertEqual(out["answer"], "done")

    def test_the_wait_stays_under_what_the_client_allows(self):
        """Or the dispatcher kills the call before this server can answer it."""
        from mimir.client.config.limits import TOOL_CALL_TIMEOUT_MAX_SECS
        self.assertLess(limits.SUBAGENT_BLOCKING_WAIT_SECS, TOOL_CALL_TIMEOUT_MAX_SECS)

    def test_a_detached_child_is_stopped_at_its_budget_with_nobody_asking(self):
        """The budget is a hard cap: no poll is needed for it to hold."""
        agent = _FakeAgent()
        stopped = threading.Event()

        async def _drive(*a, **kw):
            for _ in range(100):
                if agent.turn.cancel_flag.is_set():
                    stopped.set()
                    break
                await asyncio.sleep(0.05)
            return {"answer": "", "completed": False, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        async def body():
            out = await spawn.spawn_agent("axis", ctx=_GrantCtx(), background=True,
                                          time_budget_secs=1)
            for _ in range(60):
                if jobs.job_snapshot(out["background_job"]["job_key"])["state"] != "running":
                    break
                await asyncio.sleep(0.05)
            return out

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive), \
                mock.patch.object(limits, "SUBAGENT_MIN_BUDGET_SECS", 1), \
                mock.patch.object(run, "_BUDGET_CHECK_SECS", 0.05):
            out = asyncio.run(body())
        self.assertTrue(stopped.is_set(), "the child ran on past its budget")
        key = out["background_job"]["job_key"]
        self.assertEqual(jobs.job_snapshot(key)["state"], "unknown")
        result = spawn.subagent_job(op="result", job_key=key)
        self.assertTrue(result["ended_on_budget"])

    def test_a_child_out_of_time_hands_back_where_it_got_to(self):
        """Its answer is gone with the thread; what it touched is not, and that is what
        lets the caller carry the axis on instead of starting it again."""
        agent = _FakeAgent()
        agent.carry.fields["last_query_written_files"] = {"/w/solver.py"}

        async def _never(*a, **kw):
            await asyncio.sleep(5)
            return {}

        with _patched_agent(agent), \
             mock.patch.object(build, "drive_sub_agent", _never), \
             mock.patch.object(limits, "SUBAGENT_MIN_BUDGET_SECS", 1):
            out = asyncio.run(spawn.spawn_agent(
                "optimise", ctx=_GrantCtx(), time_budget_secs=1))
        self.assertEqual(out["status"], "error")
        self.assertIn("/w/solver.py", out["answer"])
        self.assertEqual(out["files_written"], ["/w/solver.py"])
        self.assertTrue(out["session"])


class BackgroundTests(unittest.TestCase):
    """A detached sub-agent: the caller gets a handle and goes on working."""

    def setUp(self):
        jobs.JOBS.clear()

    @contextlib.contextmanager
    def _launched(self, agent, drive):
        """A detached child outlives its call, so the fakes must outlive it too."""
        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", drive):
            yield asyncio.run(spawn.spawn_agent(
                "optimise the inner loop", ctx=_GrantCtx(), background=True))

    @staticmethod
    def _settled(job_key: str) -> dict:
        for _ in range(100):
            state = spawn.subagent_job(job_key=job_key).get("state")
            if state and state != "running":
                return spawn.subagent_job("result", job_key)
            time.sleep(0.05)
        raise AssertionError(f"job {job_key} never settled")

    def test_the_call_returns_a_handle_instead_of_an_answer(self):
        done = threading.Event()

        async def _drive(*a, **kw):
            done.wait(5)
            return {"answer": "3.2s → 1.9s", "completed": True, "files_read": [],
                    "files_written": ["/w/solver.py"], "blocked_by_mode": [], "error": None}

        with self._launched(_FakeAgent(), _drive) as out:
            self.assertEqual(out["status"], "ok")
            job = out["background_job"]
            self.assertEqual(job["kind"], "sub-agent")
            self.assertEqual(spawn.subagent_job(job_key=job["job_key"])["state"], "running")
            done.set()
            settled = self._settled(job["job_key"])
        self.assertEqual(settled["state"], "done")
        self.assertEqual(settled["answer"], "3.2s → 1.9s")
        self.assertTrue(settled["completed"])
        self.assertEqual(settled["files_written"], ["/w/solver.py"])

    def test_its_result_can_be_read_while_it_still_works(self):
        """Progress, not "are we there yet": what it has touched is real before its
        answer is."""
        release = threading.Event()
        started = threading.Event()
        agent = _FakeAgent()
        agent.carry.fields["last_query_written_files"] = {"/w/solver.py"}

        async def _drive(*a, **kw):
            # The child publishes itself just before this runs, so waiting here is what
            # makes "read it while it works" a defined moment rather than a race.
            started.set()
            release.wait(5)
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with self._launched(agent, _drive) as out:
            self.assertTrue(started.wait(5))
            try:
                partial = spawn.subagent_job("result", out["background_job"]["job_key"])
                self.assertEqual(partial["state"], "running")
                self.assertFalse(partial["completed"])
                self.assertIn("/w/solver.py", partial["answer"])
            finally:
                release.set()
            self._settled(out["background_job"]["job_key"])

    def test_a_child_that_crashes_settles_as_crashed(self):
        async def _drive(*a, **kw):
            raise RuntimeError("no such file")

        with self._launched(_FakeAgent(), _drive) as out:
            settled = self._settled(out["background_job"]["job_key"])
        self.assertEqual(settled["state"], "crashed")

    def test_an_unknown_handle_is_an_error_not_an_empty_state(self):
        out = spawn.subagent_job(job_key="sub-nope")
        self.assertEqual(out["status"], "error")

    def test_a_stopped_child_ends_and_says_it_was_stopped(self):
        """A run its caller gave up on stops at its next step, rather than spending its
        whole budget; its result says it was stopped, not that the clock ended it."""
        started = threading.Event()
        agent = _FakeAgent()
        agent.carry.fields["last_query_written_files"] = {"/w/solver.py"}

        async def _drive(*a, **kw):
            started.set()
            # Its loop: what it does at each step is read the flag.
            agent.turn.cancel_flag.wait(5)
            return {"answer": "half done", "completed": False, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with self._launched(agent, _drive) as out:
            key = out["background_job"]["job_key"]
            self.assertTrue(started.wait(5))
            stop = spawn.subagent_stop(key)
            self.assertEqual(stop["status"], "ok")
            self.assertTrue(stop["stopping"])
            # Asked twice: still a stop, not an error.
            self.assertEqual(spawn.subagent_stop(key)["status"], "ok")
            settled = self._settled(key)
        self.assertTrue(agent.turn.cancel_flag.is_set())
        self.assertFalse(settled["completed"])
        self.assertTrue(settled["stopped"])
        self.assertNotIn("ended_on_budget", settled)
        self.assertIn("stopped on your request", settled["answer"])
        self.assertIn("/w/solver.py", settled["answer"])
        # Ended: nothing left to stop.
        self.assertEqual(spawn.subagent_stop(key)["status"], "error")

    def test_stopping_an_unknown_handle_is_an_error(self):
        self.assertEqual(spawn.subagent_stop("sub-nope")["status"], "error")

    def test_the_client_refuses_polling_but_allows_reading_the_result(self):
        """The wake answers "is it done"; asking it again is the poll the watcher
        exists to replace. Reading what it has is a different question."""
        from mimir.client.query_engine.dispatch.admission import (
            _asks_whether_a_watched_run_is_done,
        )
        descriptor = jobs.job_descriptor("sub-ab12cd34")
        agent = fake_agent(host=lent(watched=lambda: [descriptor]))
        status = descriptor["status_op"]
        summary = descriptor["summary_op"]
        self.assertEqual(
            _asks_whether_a_watched_run_is_done(agent, status["tool"], status["args"]),
            "sub-ab12cd34")
        self.assertIsNone(
            _asks_whether_a_watched_run_is_done(agent, summary["tool"], summary["args"]))


class WorktreeTests(unittest.TestCase):
    """An axis working in a copy of its own: the copy survives, an empty branch does not."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="mimir-repo-")
        self.base = tempfile.mkdtemp(prefix="mimir-wt-")
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        # `git init -b` is git >= 2.28, and the clusters MIMIR runs on ship older
        # (RHEL 8 is on 2.27), which made this whole class unrunnable there rather
        # than failing on anything it tests. symbolic-ref names the unborn branch the
        # same way and has worked since long before either.
        for args in (["init", "-q"], ["symbolic-ref", "HEAD", "refs/heads/main"],
                     ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True,
                           capture_output=True)
        (Path(self.repo) / "solver.c").write_text("int main(){}\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=self.repo, check=True,
                       capture_output=True)
        self._env = mock.patch.dict(os.environ, {"MCP_FILES_ROOT": self.repo})
        self._env.start()
        self.addCleanup(self._env.stop)
        self._wt_base = mock.patch.object(worktree, "WORKTREE_BASE", self.base)
        self._wt_base.start()
        self.addCleanup(self._wt_base.stop)

    def test_a_pick_stopped_on_a_conflict_is_undone_not_committed(self) -> None:
        """A merge left on a conflict (its child stopped) must not commit its markers."""
        def git(*a):
            return subprocess.run(["git", *a], cwd=self.repo, capture_output=True, text=True)
        git("checkout", "-qb", "side")
        (Path(self.repo) / "solver.c").write_text("int main(){return 1;}\n", encoding="utf-8")
        git("commit", "-qam", "side")
        side = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "main")
        (Path(self.repo) / "solver.c").write_text("int main(){return 2;}\n", encoding="utf-8")
        git("commit", "-qam", "main")
        self.assertNotEqual(git("cherry-pick", side).returncode, 0)
        worktree.commit_copy(self.repo, "reclaimed")
        text = (Path(self.repo) / "solver.c").read_text(encoding="utf-8")
        self.assertNotIn("<<<<<<<", text)
        self.assertEqual(text, "int main(){return 2;}\n")
        self.assertEqual(git("log", "-1", "--format=%s").stdout.strip(), "main")

    def _branches(self) -> list[str]:
        out = subprocess.run(["git", "branch", "--format=%(refname:short)"],
                             cwd=self.repo, capture_output=True, text=True)
        return out.stdout.split()

    def _spawn(self, edit: str | None = "vectorised", fail: bool = False, root: str = ""):
        agent = _FakeAgent()

        async def _drive(child, *a, **kw):
            if edit is not None:
                Path(child.workspace_root, "solver.c").write_text(edit, encoding="utf-8")
            if fail:
                raise RuntimeError("the build died")
            return {"answer": "3.2s → 1.9s", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(agent), mock.patch.object(build, "drive_sub_agent", _drive):
            out = asyncio.run(spawn.spawn_agent(
                "vectorise the loop", tools=["write_file"], time_budget_secs=300, root=root,
                ctx=_GrantCtx(level="build")))
        self.assertNotIn("background_job", out)   # premise: this call waited
        return out, agent

    def _other_repo(self, name: str) -> str:
        """Another git repository, in a directory named *name*, its code under ``proj/``."""
        parent = tempfile.mkdtemp(prefix="mimir-other-")
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        repo = os.path.join(parent, name)
        os.makedirs(os.path.join(repo, "proj"))
        Path(repo, "proj", "solver.c").write_text("int k;\n", encoding="utf-8")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                     ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        return repo

    def test_a_copy_of_another_tree_works_where_that_tree_is(self):
        """Code living elsewhere: the copy is of its repository, and the child works at its
        tree's place there; its benches stay this workspace's."""
        other = self._other_repo("elsewhere")
        tree = os.path.join(other, "proj")
        out, agent = self._spawn(root=tree)
        path = out["workspace"]["path"]
        self.assertTrue(path.startswith(worktree.copies_dir(other)))
        self.assertEqual(agent.server_env["MCP_FILES_ROOT"], os.path.join(path, "proj"))
        self.assertNotIn("MIMIR_STATE_DIR", agent.server_env)
        self.assertEqual(out["workspace"]["files_changed"], ["proj/solver.c"])
        branches = subprocess.run(["git", "branch", "--format=%(refname:short)"], cwd=other,
                                  capture_output=True, text=True).stdout.split()
        self.assertIn(out["workspace"]["branch"], branches)

    def test_a_tree_git_does_not_hold_is_refused_by_name(self):
        plain = tempfile.mkdtemp(prefix="mimir-plain-")
        self.addCleanup(shutil.rmtree, plain, ignore_errors=True)
        wt, why = worktree.create_worktree("sub-plain", root=plain)
        self.assertIsNone(wt)
        self.assertIn(f"{plain} is not in a git repository", why)

    def test_two_repositories_of_one_name_keep_their_copies_apart(self):
        """A project and its clone elsewhere: sweeping one never takes the other's copy."""
        a, b = self._other_repo("proj"), self._other_repo("proj")
        self.assertNotEqual(worktree.copies_dir(a), worktree.copies_dir(b))
        wt, _ = worktree.create_worktree("sub-a", root=a)
        os.remove(worktree.marker_path(a, "sub-a"))
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.sweep_orphan_copies(b)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_root_names_a_copy_only_a_writing_child_gets(self):
        for kwargs, said in (({"tools": []}, "root names the copy"),
                             ({"tools": ["write_file"], "continue_from": "sub-x"}, "leave root empty")):
            with self.subTest(**kwargs):
                out = asyncio.run(spawn.spawn_agent("t", root=self.repo, ctx=_GrantCtx(level="build"), **kwargs))
                self.assertEqual(out["status"], "error")
                self.assertIn(said, out["error"])

    def test_the_copy_is_its_own_checkout_outside_the_scratchpad(self):
        out, agent = self._spawn()
        path = out["workspace"]["path"]
        self.assertTrue(path.startswith(self.base))
        # The scratchpad is writable without approval; a copy there would take every
        # edit the child makes out of the approval layer.
        from mimir.shared.paths.state import scratch_home
        self.assertFalse(path.startswith(scratch_home()))
        self.assertEqual(agent.server_env["MCP_FILES_ROOT"], path)
        self.assertEqual(agent.server_env["SEARCH_ROOT"], path)

    def test_a_finished_axis_is_committed_and_its_copy_kept(self):
        out, _ = self._spawn()
        work = out["workspace"]
        self.assertEqual(work["files_changed"], ["solver.c"])
        self.assertTrue(work["kept"])
        # The build tree is the reason: git never had it, and it is what the axis paid
        # its compile for.
        self.assertTrue(os.path.isdir(work["path"]))
        self.assertIn(work["branch"], self._branches())
        shown = subprocess.run(["git", "show", f"{work['branch']}:solver.c"],
                               cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(shown.stdout, "vectorised")

    def test_the_caller_is_told_the_branch_cannot_be_checked_out_elsewhere(self):
        # Git refuses a branch a worktree holds; a caller that does not know that reads
        # the refusal as the work having gone missing.
        out, _ = self._spawn()
        self.assertIn("cherry-pick", out["workspace"]["note"])

    def test_the_copy_carries_a_repo_so_it_can_be_reclaimed_later(self):
        out, _ = self._spawn()
        self.assertEqual(out["workspace"]["repo"], os.path.realpath(self.repo))

    def test_the_card_names_its_copy_before_the_child_runs(self):
        # A process killed mid-run never writes the card's ending; the copy it named at
        # the start is what a later reclaim, and the panel, still find.
        written: list[dict] = []
        real = build._write_record
        with mock.patch.object(build, "_write_record",
                               lambda session, record: (written.append(dict(record)),
                                                        real(session, record))):
            out, _ = self._spawn()
        first = written[0]
        self.assertEqual(first["state"], "running")
        self.assertEqual(first["workspace"]["path"], out["workspace"]["path"])
        self.assertEqual(first["workspace"]["repo"], os.path.realpath(self.repo))

    def test_a_failed_axis_keeps_its_copy_because_nothing_else_holds_it(self):
        out, _ = self._spawn(fail=True)
        work = out["workspace"]
        self.assertTrue(work["kept"])
        self.assertTrue(os.path.isdir(work["path"]))
        self.assertEqual(
            Path(work["path"], "solver.c").read_text(encoding="utf-8"), "vectorised")

    def test_an_axis_that_changed_nothing_leaves_no_branch_behind(self):
        # A branch still at the commit it was cut from says nothing HEAD does not, and
        # one was left in the repository by every child that only read.
        out, _ = self._spawn(edit=None)
        work = out["workspace"]
        self.assertEqual(work["files_changed"], [])
        self.assertEqual(work["branch"], "")
        self.assertEqual([b for b in self._branches() if b.startswith("mimir/")], [])
        # The copy still stands: it is detached, not deleted.
        self.assertTrue(os.path.isdir(work["path"]))

    def test_an_axis_that_wrote_code_keeps_its_branch(self):
        out, _ = self._spawn()
        self.assertIn(out["workspace"]["branch"], self._branches())

    def test_the_main_tree_is_untouched_while_the_axis_works(self):
        self._spawn()
        self.assertEqual(
            Path(self.repo, "solver.c").read_text(encoding="utf-8"), "int main(){}\n")

    def test_the_oldest_copy_goes_when_the_next_one_needs_room(self):
        # Kept copies are bounded by a count, and the bound is applied where the disk is
        # about to be wanted — otherwise nothing ever reclaims /tmp.
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state,
                                          "MIMIR_SESSION_ID": "parent-session"}), \
                mock.patch.object(worktree, "SUBAGENT_WORKTREES_KEPT", 1):
            first = self._spawn()[0]["workspace"]["path"]
            second = self._spawn()[0]["workspace"]["path"]
            third = self._spawn()[0]["workspace"]["path"]
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.isdir(second))   # still within the bound when third ran
        self.assertTrue(os.path.isdir(third))

    def _card(self, state_dir, name, card):
        directory = Path(state_dir, "sessions", "parent-session", "subagents", name)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "subagent.json").write_text(json.dumps(card), encoding="utf-8")

    def test_a_copy_still_running_is_never_reclaimed(self):
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        wt, _ = worktree.create_worktree("sub-live")
        self._card(state, "sub-live", {
            "state": "running", "pid": os.getpid(), "started_at": "2000-01-01T00:00:00",
            "workspace": wt,
        })
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_a_card_left_saying_running_by_a_dead_process_is_reclaimed(self):
        # A server killed mid-run never finishes its card. Taking the word at face value
        # would exempt that copy from reclamation for as long as the session lives.
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        wt, _ = worktree.create_worktree("sub-orphan")
        self._card(state, "sub-orphan", {
            "state": "running", "pid": dead.pid, "started_at": "2000-01-01T00:00:00",
            "workspace": wt,
        })
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertFalse(os.path.exists(wt["path"]))

    # ── continue_from: a new child carries an earlier one's axis on ──────────────

    def _state(self):
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        patch = mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state,
                                             "MIMIR_SESSION_ID": "parent-session"})
        patch.start()
        self.addCleanup(patch.stop)
        return state

    def _continue(self, previous: str, write: str = "", tools=("write_file",)):
        """Spawn a child continuing *previous*; ``(reply, what its driver saw)``."""
        seen: dict = {}

        async def _drive(child, *a, **kw):
            seen["root"] = child.workspace_root
            seen["kw"] = kw
            seen["solver"] = Path(child.workspace_root, "solver.c").read_text(encoding="utf-8")
            if write:
                Path(child.workspace_root, "notes.txt").write_text(write, encoding="utf-8")
            return {"answer": "carried on", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(_FakeAgent()), mock.patch.object(build, "drive_sub_agent", _drive):
            out = asyncio.run(spawn.spawn_agent(
                "finish vectorising", tools=list(tools), time_budget_secs=300,
                continue_from=previous, ctx=_GrantCtx(level="build")))
        return out, seen

    def _read_card(self, state, session):
        return json.loads(Path(state, "sessions", session, "subagent.json")
                          .read_text(encoding="utf-8"))

    def test_a_stopped_axis_is_continued_in_its_own_copy_on_its_own_branch(self):
        state = self._state()
        first, _ = self._spawn(fail=True)
        out, seen = self._continue(first["session"], write="next step")
        self.assertEqual(out["status"], "ok")
        # Same copy, same branch: what it left staged is there, and its build tree.
        self.assertEqual(seen["root"], first["workspace"]["path"])
        self.assertEqual(seen["solver"], "vectorised")
        self.assertEqual(out["workspace"]["branch"], first["workspace"]["branch"])
        # One branch carries both children's work: nothing to reconcile.
        shown = subprocess.run(
            ["git", "show", f"{first['workspace']['branch']}:solver.c"],
            cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(shown.stdout, "vectorised")
        self.assertEqual(
            [b for b in self._branches() if b.startswith("mimir/")],
            [first["workspace"]["branch"]])
        new_key = out["session"].rsplit("/", 1)[-1]
        old_key = first["session"].rsplit("/", 1)[-1]
        self.assertEqual(self._read_card(state, out["session"])["continues"], old_key)
        self.assertEqual(self._read_card(state, first["session"])["continued_by"], new_key)

    def test_the_continuing_child_is_told_what_is_already_there(self):
        self._state()
        first, _ = self._spawn(fail=True)
        _, seen = self._continue(first["session"])
        previous = seen["kw"]["continues"]
        self.assertEqual(previous["task"], "vectorise the loop")
        self.assertEqual(seen["kw"]["worktree"]["path"], first["workspace"]["path"])

    def test_the_brief_names_the_previous_child_its_branch_and_its_handoff(self):
        query = build.CONTINUE_BRIEF.format(
            previous="sub-1", state="abandoned", path="/c", branch="mimir/sub-1",
            base="abc", task="vectorise", answer="got to the inner loop")
        for part in ("sub-1", "mimir/sub-1", "git diff HEAD", "abc..HEAD",
                     "vectorise", "got to the inner loop"):
            self.assertIn(part, query)

    def test_its_checklist_is_carried_over(self):
        state = self._state()
        first, _ = self._spawn(fail=True)
        Path(state, "sessions", first["session"], "todo_list.md").write_text(
            "- [x] read\n- [ ] vectorise\n", encoding="utf-8")
        out, _ = self._continue(first["session"])
        self.assertEqual(
            Path(state, "sessions", out["session"], "todo_list.md").read_text(encoding="utf-8"),
            "- [x] read\n- [ ] vectorise\n")

    def test_a_reclaimed_copy_is_checked_out_again_from_its_branch(self):
        self._state()
        first, _ = self._spawn(fail=True)
        worktree.drop_copy(first["workspace"])      # commits what it held, then removes it
        self.assertFalse(os.path.exists(first["workspace"]["path"]))
        out, seen = self._continue(first["session"])
        self.assertEqual(out["status"], "ok")
        self.assertNotEqual(seen["root"], first["workspace"]["path"])
        self.assertEqual(seen["solver"], "vectorised")
        self.assertEqual(out["workspace"]["branch"], first["workspace"]["branch"])

    def test_a_child_killed_before_its_card_named_a_copy_is_found_by_its_marker(self):
        state = self._state()
        first, _ = self._spawn(fail=True)
        card = self._read_card(state, first["session"])
        card.pop("workspace")
        Path(state, "sessions", first["session"], "subagent.json").write_text(
            json.dumps(card), encoding="utf-8")
        out, seen = self._continue(first["session"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(seen["root"], first["workspace"]["path"])

    def test_a_child_still_running_cannot_be_continued(self):
        state = self._state()
        wt, _ = worktree.create_worktree("sub-live")
        self._card(state, "sub-live", {
            "state": "running", "pid": os.getpid(), "session": "parent-session/subagents/sub-live",
            "started_at": "2000-01-01T00:00:00", "workspace": wt})
        out, _ = self._continue("sub-live")
        self.assertEqual(out["status"], "error")
        self.assertIn("still running", out["error"])

    def test_a_branch_already_being_continued_is_not_continued_twice(self):
        self._state()
        first, _ = self._spawn(fail=True)
        branch = first["workspace"]["branch"]
        with mock.patch.object(worktree, "_CONTINUED", {branch}):
            out, _ = self._continue(first["session"])
        self.assertEqual(out["status"], "error")
        self.assertIn("already being continued", out["error"])

    def test_the_branch_is_free_again_once_the_continuing_child_ends(self):
        self._state()
        first, _ = self._spawn(fail=True)
        self.assertEqual(self._continue(first["session"])[0]["status"], "ok")
        self.assertEqual(worktree._CONTINUED, set())
        self.assertEqual(self._continue(first["session"])[0]["status"], "ok")

    def test_a_child_that_changed_nothing_has_nothing_to_continue(self):
        self._state()
        first, _ = self._spawn(edit=None)
        out, _ = self._continue(first["session"])
        self.assertEqual(out["status"], "error")
        self.assertIn("no branch", out["error"])

    def test_continuing_needs_a_tool_that_writes(self):
        self._state()
        first, _ = self._spawn(fail=True)
        out, _ = self._continue(first["session"], tools=())
        self.assertEqual(out["status"], "error")
        self.assertIn("continue_from", out["error"])

    def test_an_unknown_sub_agent_is_refused_by_name(self):
        self._state()
        out, _ = self._continue("sub-nothere")
        self.assertEqual(out["status"], "error")
        self.assertIn("sub-nothere", out["error"])

    def test_a_copy_a_running_child_continues_is_never_reclaimed_from_the_older_card(self):
        # The older card is finished and names the copy; the continuing one is running
        # in it. Only the latter's word counts.
        state = self._state()
        wt, _ = worktree.create_worktree("sub-old")
        self._card(state, "sub-old", {
            "state": "abandoned", "session": "parent-session/subagents/sub-old",
            "started_at": "2000-01-01T00:00:00", "workspace": wt})
        self._card(state, "sub-next", {
            "state": "running", "pid": os.getpid(), "session": "parent-session/subagents/sub-next",
            "started_at": "2000-01-01T00:00:01", "workspace": wt, "continues": "sub-old"})
        worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_copies_go_where_compute_nodes_see_them(self):
        """The setting, else the site's scratch; the temp dir is the fallback that
        compute nodes usually cannot read, and is said to be."""
        cases = [
            ({"MIMIR_SUBAGENT_COPIES_DIR": "/shared/copies", "SCRATCH": "/scratch/u"},
             ("/shared/copies", True)),
            ({"SCRATCH": "/scratch/u"}, ("/scratch/u", True)),
            ({"TMPDIR": "/local/tmp"}, ("/local/tmp", False)),
        ]
        for env, expected in cases:
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(worktree._copies_root(), expected)

    def test_the_copies_directory_is_made_private(self):
        # Under /tmp or a project's scratch, others could otherwise read or change a copy.
        wt, _ = worktree.create_worktree("sub-private")
        self.assertIsNotNone(wt)
        self.assertEqual(os.stat(self.base).st_mode & 0o777, 0o700)

    def test_no_copy_is_made_under_a_symlinked_copies_directory(self):
        # A directory at our name that is not ours — here a symlink to elsewhere — is
        # refused rather than written into.
        elsewhere = tempfile.mkdtemp(prefix="mimir-elsewhere-")
        self.addCleanup(shutil.rmtree, elsewhere, ignore_errors=True)
        link = os.path.join(tempfile.mkdtemp(prefix="mimir-link-"), "copies")
        self.addCleanup(shutil.rmtree, os.path.dirname(link), ignore_errors=True)
        os.symlink(elsewhere, link)
        with mock.patch.object(worktree, "WORKTREE_BASE", link):
            wt, refusal = worktree.create_worktree("sub-squatted")
        self.assertIsNone(wt)
        self.assertIn("not safely this user's", refusal)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_no_copy_is_made_inside_the_scratchpad(self):
        # Written there without approval, a copy's edits would escape the approval layer.
        with mock.patch.dict(os.environ, {"MIMIR_SCRATCH_DIR": self.base}):
            wt, refusal = worktree.create_worktree("sub-escape")
        self.assertIsNone(wt)
        self.assertIn("scratchpad", refusal)

    def _slurm_submission(self, state_dir, name, settled: str = ""):
        job_dir = Path(state_dir, "sessions", "parent-session", "subagents", name,
                       "hpc_jobs", "1")
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "slurm_job_id").write_text("4242", encoding="utf-8")
        if settled:
            (job_dir / "slurm_state").write_text(settled, encoding="utf-8")

    def test_a_copy_a_slurm_job_may_still_use_is_never_reclaimed(self):
        # The job reads and writes its copy after the child that submitted it ended.
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        wt, _ = worktree.create_worktree("sub-queued")
        self._card(state, "sub-queued", {
            "state": "done", "started_at": "2000-01-01T00:00:00", "workspace": wt,
            "session": "parent-session/subagents/sub-queued",
        })
        self._slurm_submission(state, "sub-queued")
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_a_copy_whose_jobs_all_settled_is_reclaimed(self):
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        wt, _ = worktree.create_worktree("sub-settled")
        self._card(state, "sub-settled", {
            "state": "done", "started_at": "2000-01-01T00:00:00", "workspace": wt,
            "session": "parent-session/subagents/sub-settled",
        })
        self._slurm_submission(state, "sub-settled", settled="done")
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertFalse(os.path.exists(wt["path"]))

    def test_reclaiming_a_copy_commits_what_it_had_not_committed(self):
        # The copy most worth reclaiming is the one a failed run left, and that is
        # exactly the one whose work exists nowhere else. --force would take it silently.
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        wt, _ = worktree.create_worktree("sub-halfway")
        Path(wt["path"], "solver.c").write_text("half done", encoding="utf-8")
        self._card(state, "sub-halfway", {
            "state": "finished", "started_at": "2000-01-01T00:00:00", "workspace": wt,
        })
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.reclaim_worktrees("parent-session/subagents/sub-new", keep=0)
        self.assertFalse(os.path.exists(wt["path"]))
        shown = subprocess.run(["git", "show", f"{wt['branch']}:solver.c"],
                               cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(shown.stdout, "half done")   # the branch kept what the copy had

    def test_an_empty_branch_goes_even_after_the_repository_moved_on(self):
        # `git branch -d` asks whether the branch is merged into whatever HEAD is now,
        # and answers "no" for an empty branch as soon as the main tree commits again.
        # The recorded base commit is the question that actually holds.
        wt, _ = worktree.create_worktree("sub-quiet")
        Path(self.repo, "other.c").write_text("moved on", encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-qm", "main moved on"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        report = worktree.finish_worktree(wt, "read the mesh", succeeded=True)
        self.assertEqual(report["branch"], "")
        self.assertNotIn("mimir/sub-quiet", self._branches())

    def test_the_report_does_not_claim_a_branch_went_when_it_did_not(self):
        wt, _ = worktree.create_worktree("sub-stuck")
        with mock.patch.object(worktree, "drop_branch_if_empty", return_value=False):
            report = worktree.finish_worktree(wt, "read the mesh", succeeded=True)
        self.assertEqual(report["branch"], "mimir/sub-stuck")
        self.assertIn("still where it was cut from", report["note"])


    def test_a_copy_whose_session_was_deleted_is_swept(self):
        # The cards are stored with the session: deleting the conversation takes the
        # registry and used to leave the copy on disk with nothing able to reach it.
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            wt, _ = worktree.create_worktree("sub-gone", "deleted-session/subagents/sub-gone")
            worktree.write_marker(worktree.marker_path(self.repo, "sub-gone"),
                                {**wt, "session": "deleted-session/subagents/sub-gone",
                                 "pid": dead.pid})
            worktree.sweep_orphan_copies(self.repo)
        self.assertFalse(os.path.exists(wt["path"]))

    def test_a_copy_whose_session_still_has_its_card_is_left_to_that_rule(self):
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        session = "parent-session/subagents/sub-held"
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            wt, _ = worktree.create_worktree("sub-held", session)
            worktree.write_marker(worktree.marker_path(self.repo, "sub-held"),
                                {**wt, "session": session, "pid": dead.pid})
            Path(state, "sessions", session).mkdir(parents=True)
            worktree.sweep_orphan_copies(self.repo)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_a_copy_whose_owner_is_still_alive_is_never_swept(self):
        # A copy is made before its card is written; a sweep in that window must not
        # take a copy a child is about to work in.
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            wt, _ = worktree.create_worktree("sub-young", "no-card-yet/subagents/sub-young")
            worktree.sweep_orphan_copies(self.repo)
        self.assertTrue(os.path.isdir(wt["path"]))

    def test_a_directory_git_never_registered_is_not_a_copy_of_ours(self):
        state = tempfile.mkdtemp(prefix="mimir-state-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        junk = Path(worktree.copies_dir(self.repo), "leftover")
        junk.mkdir(parents=True)
        (junk / "stale.o").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": state}):
            worktree.sweep_orphan_copies(self.repo)
        self.assertFalse(junk.exists())

    def test_the_marker_sits_beside_the_copy_and_never_inside_it(self):
        # Inside, `git add -A` would commit it into the axis.
        wt, _ = worktree.create_worktree("sub-marked", "s/subagents/sub-marked")
        self.assertTrue(os.path.exists(worktree.marker_path(self.repo, "sub-marked")))
        self.assertFalse(os.path.exists(os.path.join(wt["path"], "sub-marked.mimir.json")))
        status = subprocess.run(["git", "status", "--porcelain"], cwd=wt["path"],
                                capture_output=True, text=True)
        self.assertEqual(status.stdout.strip(), "")

    def test_outside_a_git_repository_the_copy_is_refused(self):
        plain = tempfile.mkdtemp(prefix="mimir-plain-")
        self.addCleanup(shutil.rmtree, plain, ignore_errors=True)
        agent = _FakeAgent()
        with mock.patch.dict(os.environ, {"MCP_FILES_ROOT": plain}), \
             _patched_agent(agent):
            out = asyncio.run(spawn.spawn_agent(
                "axis", tools=["write_file"], ctx=_GrantCtx(level="build")))
        self.assertEqual(out["status"], "error")
        self.assertIn("git repository", out["error"])
        self.assertEqual(agent.connected, [])

    def test_a_reading_child_creates_no_branch_at_all(self):
        """The copy is the price of writing, not of delegating."""
        agent = _FakeAgent()
        with _patched_agent(agent):
            asyncio.run(spawn.spawn_agent("axis", tools=["read_file_lines"],
                                          ctx=_GrantCtx(level="build")))
        self.assertEqual(self._branches(), ["main"])


class ReportedPathTests(unittest.TestCase):
    """What a child says it touched, said the way the repository names it."""

    def test_a_path_inside_the_copy_comes_back_relative_to_the_repo(self):
        wt = {"path": "/tmp/wt/child"}
        self.assertEqual(
            outcome.repo_relative(["/tmp/wt/child/src/solver.c"], wt), ["src/solver.c"])

    def test_a_path_outside_the_copy_is_left_alone(self):
        wt = {"path": "/tmp/wt/child"}
        self.assertEqual(outcome.repo_relative(["/tmp/notes.txt"], wt), ["/tmp/notes.txt"])

    def test_a_child_without_a_copy_reports_what_it_read(self):
        self.assertEqual(outcome.repo_relative(["/repo/src/a.c"], None), ["/repo/src/a.c"])

    def test_a_handoff_past_the_budget_uses_the_same_names(self):
        # The evidence of a child that overran is read off the agent, not its result —
        # the other half of the report, and it must not speak a different language.
        agent = fake_agent(carry=CarryContext({
            "read_files": ["/tmp/wt/child/src/solver.c"],
            "last_query_written_files": ["/tmp/wt/child/src/solver.c"],
        }))
        out = outcome.partial_handoff({"agent": agent, "worktree": {"path": "/tmp/wt/child"}})
        self.assertEqual(out["files_read"], ["src/solver.c"])
        self.assertEqual(out["files_written"], ["src/solver.c"])

class AbandonedChildTests(unittest.TestCase):
    """What becomes of a child whose caller stopped waiting.

    It runs on a thread of its own that nothing can kill, so the only lever is the
    cooperative cancel flag — and the only honest record is one that says the answer
    was never delivered, however cleanly the thread went on to finish.
    """

    def test_abandoning_sets_the_flag_the_child_s_loop_reads(self):
        flag = threading.Event()
        child = {"agent": types.SimpleNamespace(turn=TurnState(cancel_flag=flag))}
        outcome.abandon_child(child)
        self.assertTrue(flag.is_set())
        self.assertTrue(child["abandoned"])

    def test_a_child_too_early_to_have_an_agent_is_still_marked(self):
        # The thread publishes its agent a moment after it starts; a budget that
        # expires inside that window must not raise in the caller's timeout branch.
        child: dict = {}
        outcome.abandon_child(child)
        self.assertTrue(child["abandoned"])

    def test_an_abandoned_run_is_not_recorded_as_finished(self):
        self.assertEqual(
            outcome.final_state({"abandoned": True}, {"completed": True}), "abandoned")

    def test_a_run_nobody_abandoned_keeps_its_own_verdict(self):
        self.assertEqual(outcome.final_state({}, {"completed": True}), "finished")
        self.assertEqual(outcome.final_state({}, None), "failed")
        self.assertEqual(outcome.final_state(None, {"completed": False}), "finished")


class NoticeForwardingTests(unittest.TestCase):
    """The step-level notices that make a silent gap readable.

    A step is not one model call: an empty turn is retried, a nudge is answered, a
    checklist refresh re-asks. None is a tool call, and each can run for the child's
    whole per-step ceiling — so dropped, they left minutes of log with nothing in them.
    """

    def test_a_notice_is_forwarded_as_its_own_row(self):
        out = output.compact_event(
            {"type": "notice", "notice": "empty_turn_retry", "attempt": 1, "of": 3})
        self.assertEqual(out["t"], "nt")
        self.assertEqual(out["n"], "empty_turn_retry")
        self.assertEqual(out["f"], {"attempt": 1, "of": 3})

    def test_a_status_is_no_longer_a_row(self):
        self.assertIsNone(output.compact_event({"type": "status", "text": "anything"}))

    def test_a_long_field_is_clipped_like_every_other_field(self):
        out = output.compact_event({"type": "notice", "notice": "model_failed", "error": "x" * 500})
        self.assertLessEqual(len(out["f"]["error"]), 160)

    def test_tokens_and_thinking_still_do_not_travel(self):
        for kind in ("token", "thinking", "diff"):
            self.assertIsNone(output.compact_event({"type": kind, "text": "..."}))


class BudgetTimeoutAdviceTests(unittest.TestCase):
    """What a caller is told when a run ends on its clock rather than on its work."""

    def test_it_says_the_clock_ended_it_and_not_the_work(self):
        """A handoff read as a conclusion is the failure this guards against:
        `completed: False` alone is a flag a reader skims past."""
        note = outcome.overrun_note(7200)
        self.assertIn("about 2 hours", note)
        self.assertIn("time budget, not the end of its work", note)
        self.assertIn("not a conclusion", note)

    def test_it_refuses_an_identical_respawn(self):
        """The caller reads this line and acts on it. Told only to use a fresh
        sub-agent, it respawned the same task verbatim and burned a second budget on
        it — so the line has to say that repeating it unchanged is the wrong move."""
        note = outcome.overrun_note(600)
        self.assertIn("rather than starting the task again", note)
        self.assertIn("nothing about it has changed", note)

    def test_a_detached_run_that_overran_says_it_in_those_words_too(self):
        """A detached run that overran says so in the same words as a blocking one."""
        child = {"agent": types.SimpleNamespace(
            carry=CarryContext({"read_files": {"/w/a.py"}, "last_query_written_files": set()}),
            turn=TurnState())}
        entry = {"state": "running", "started": time.time() - 9000, "budget": 7200,
                 "task": "optimise the kernel", "session": "s/subagents/sub-1",
                 "model": "m", "tools": ["write_file"], "phase": "", "result": None,
                 "child": child}
        with mock.patch.dict(jobs.JOBS, {"sub-1": entry}, clear=True):
            out = spawn.subagent_job(op="result", job_key="sub-1")

        self.assertEqual(out["state"], "unknown")
        self.assertFalse(out["completed"])
        self.assertTrue(out["ended_on_budget"])
        self.assertIn("about 2 hours", out["answer"])
        self.assertIn("not a conclusion", out["answer"])
        # And it is stopped, rather than left spending model calls on an answer nobody
        # will read: that was the whole cost of the silence.
        self.assertTrue(child["abandoned"])


class DeclaredBudgetTests(unittest.TestCase):
    def _descriptor(self):
        from mimir.tests.support import golden_caps as golden
        return golden.build_declared_registry()["spawn_agent"]

    def test_declared_wall_exceeds_the_tool_s_own_cap(self):
        """Whichever fires first owns the outcome. The inner cap hands back the child's
        partial answer; the dispatcher's timeout hands back a failure line."""
        self.assertGreater(self._descriptor().timeout_secs, limits.SUBAGENT_BLOCKING_WAIT_SECS)

    def test_the_dispatcher_reads_that_wall_and_not_the_global_default(self):
        from mimir.client.tools.capabilities import timeout_for
        from mimir.client.config.limits import TOOL_CALL_TIMEOUT_SECS
        registry = {"spawn_agent": self._descriptor()}
        self.assertGreater(timeout_for("spawn_agent", registry), TOOL_CALL_TIMEOUT_SECS)
        self.assertEqual(timeout_for("other_tool", registry), TOOL_CALL_TIMEOUT_SECS)

    def test_the_declared_timeout_covers_the_wait(self):
        """The declared timeout stays above the longest a call waits, and under the client's."""
        from mimir.client.config.limits import TOOL_CALL_TIMEOUT_MAX_SECS
        self.assertGreater(self._descriptor().timeout_secs, limits.SUBAGENT_BLOCKING_WAIT_SECS)
        self.assertLessEqual(self._descriptor().timeout_secs, TOOL_CALL_TIMEOUT_MAX_SECS)

    def test_delegation_is_no_longer_dual_use_by_argument(self):
        """Its read-only-ness is not an argument any more: in a read-only mode the
        caller simply has nothing writing in the table it may grant."""
        self.assertIsNone(self._descriptor().readonly_when)

    def test_plan_and_ask_let_a_delegation_through(self):
        """Dual-use with no read-only form, every call was refused there as a command
        that runs code."""
        from mimir.client.query_engine.readonly_guard import filter_readonly_tool_calls
        agent = mock.Mock(tool_caps={"spawn_agent": self._descriptor()})
        call = {"id": "1", "function": {"name": "spawn_agent",
                                        "arguments": {"task": "map the parser"}}}
        for mode in ("plan", "ask"):
            with self.subTest(mode=mode):
                messages: list[dict] = []
                kept = filter_readonly_tool_calls([call], agent=agent, messages=messages,
                                                  mode_label=mode)
                self.assertEqual(kept, [call])
                self.assertEqual(messages, [])

    def test_a_delegation_is_not_sent_again_after_its_server_died(self):
        """Twice would be two children, each with its copy and its clock."""
        from mimir.client.tool_execution.executor import _safe_to_resend
        registry = {"spawn_agent": self._descriptor()}
        self.assertFalse(_safe_to_resend("spawn_agent", {"task": "t"}, registry))




def _drain_child_threads(timeout: float = 10.0) -> None:
    """Wait for every sub-agent thread to end, so no slot release is still in flight."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = [t for t in threading.enumerate()
                 if t.name.startswith(jobs.THREAD_NAME_PREFIX) and t.is_alive()]
        if not alive:
            return
        for t in alive:
            t.join(max(0.0, deadline - time.monotonic()))


class ConcurrencyBoundTests(unittest.TestCase):
    """How many sub-agents may work at once."""

    def setUp(self):
        # Before rebinding the semaphore, not after: a child releases its slot from its
        # own thread, which by design outlives the call that started it (a detached one
        # holds its slot for its whole life). A release still in flight from an earlier
        # test would land on the semaphore installed here and raise its count above the
        # bound — which is a bound that never failed, measured against a semaphore that
        # was no longer the one being tested.
        _drain_child_threads()
        self._saved = jobs.SUBAGENT_MAX_CONCURRENT
        jobs.SUBAGENT_MAX_CONCURRENT = 2
        jobs.SLOTS = threading.Semaphore(2)
        jobs.SLOT_HOLDERS.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        _drain_child_threads()
        jobs.SUBAGENT_MAX_CONCURRENT = self._saved
        jobs.SLOTS = threading.Semaphore(self._saved)
        jobs.SLOT_HOLDERS.clear()

    def _spawn_many(self, count: int, hold: float = 0.4):
        """*count* children at once, each holding its slot for *hold* seconds."""
        inside = {"now": 0, "peak": 0}
        guard = threading.Lock()

        async def _drive(*a, **kw):
            with guard:
                inside["now"] += 1
                inside["peak"] = max(inside["peak"], inside["now"])
            await asyncio.sleep(hold)
            with guard:
                inside["now"] -= 1
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        async def _all():
            return await asyncio.gather(*[
                spawn.spawn_agent(f"axis {i}", ctx=_GrantCtx()) for i in range(count)
            ])

        with _patched_agent(_FakeAgent()), \
                mock.patch.object(build, "drive_sub_agent", _drive):
            results = asyncio.run(_all())
        return inside["peak"], results

    def test_never_more_than_the_bound_run_at_once(self):
        peak, results = self._spawn_many(4)
        self.assertLessEqual(peak, 2)
        self.assertTrue(all(r["status"] == "ok" for r in results), results)

    def test_the_ones_that_waited_still_run(self):
        """Bounded, not dropped: the fan-out is slower, not smaller."""
        _, results = self._spawn_many(4)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r["answer"] == "done" for r in results))

    def test_a_slot_is_given_back_when_a_child_fails(self):
        async def _boom(*a, **kw):
            raise RuntimeError("the child blew up")

        with _patched_agent(_FakeAgent()), \
                mock.patch.object(build, "drive_sub_agent", _boom):
            for _ in range(3):        # more runs than slots
                out = asyncio.run(spawn.spawn_agent("axis", ctx=_GrantCtx()))
                self.assertEqual(out["status"], "error")
        self.assertEqual(jobs.SLOT_HOLDERS, {})

    def test_a_slot_is_given_back_when_the_child_cannot_start(self):
        with _patched_agent(_FakeAgent()), \
                mock.patch.object(jobs, "register_job",
                                  side_effect=RuntimeError("registry unavailable")):
            for _ in range(3):        # more attempts than slots
                with self.assertRaises(RuntimeError):
                    asyncio.run(spawn.spawn_agent("axis", ctx=_GrantCtx(), background=True))
        self.assertEqual(jobs.SLOT_HOLDERS, {})

    def test_a_full_house_is_refused_rather_than_queued_for_ever(self):
        """Working children run for hours, so a full house can stay full for hours; a
        caller that simply queued would freeze its turn with nothing to explain it."""
        jobs.SLOTS = threading.Semaphore(0)         # every slot taken
        jobs.SLOT_HOLDERS["s/subagents/sub-1"] = ("optimise the kernel", time.time())
        with mock.patch.object(jobs, "SUBAGENT_SLOT_WAIT_SECS", 0.2):
            out = asyncio.run(spawn.spawn_agent("another axis", ctx=_GrantCtx()))
        self.assertEqual(out["status"], "error")
        self.assertIn("no room to start another sub-agent", out["error"])
        # It names what is running, so the caller can decide rather than guess.
        self.assertIn("optimise the kernel", out["error"])
        self.assertIn("Do not retry this call immediately", out["error"])

    def test_a_detached_child_keeps_its_slot_after_its_call_returns(self):
        """The call returning is not the run ending — that is the whole point of
        detaching, and a slot handed back at the call would bound nothing."""
        started, release = threading.Event(), threading.Event()

        async def _drive(*a, **kw):
            started.set()
            release.wait(5)
            return {"answer": "done", "completed": True, "files_read": [],
                    "files_written": [], "blocked_by_mode": [], "error": None}

        with _patched_agent(_FakeAgent()), \
                mock.patch.object(build, "drive_sub_agent", _drive):
            out = asyncio.run(spawn.spawn_agent("axis", ctx=_GrantCtx(), background=True))
            self.assertIn("background_job", out)
            self.assertTrue(started.wait(5))
            self.assertEqual(len(jobs.SLOT_HOLDERS), 1)   # still held
            release.set()
            for _ in range(50):
                if not jobs.SLOT_HOLDERS:
                    break
                time.sleep(0.05)
        self.assertEqual(jobs.SLOT_HOLDERS, {})


if __name__ == "__main__":
    unittest.main()


class NoGitTests(unittest.TestCase):
    """A writing sub-agent without a repository is told how to get one, not only around it."""

    def test_the_refusal_says_how_to_put_the_project_under_git(self) -> None:
        from mimir.servers.agent_state.subagent import worktree
        with mock.patch.object(worktree, "repo_root", return_value=""):
            wt, why = worktree.create_worktree("sub-x")
        self.assertIsNone(wt)
        self.assertIn("git init", why)
        self.assertIn("Ask the user", why)
