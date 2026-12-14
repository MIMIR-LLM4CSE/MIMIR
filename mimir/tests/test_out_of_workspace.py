"""Out-of-workspace access approval: the client decision, sidecar propagation, and the
engine gate. The servers' half is in ``test_read_roots.py``.
"""
from mimir.tests.support.context import build_execution_context

import asyncio
import json
import os
import tempfile
import shutil
import unittest
from unittest import mock

from mimir.client.tools.capabilities import ToolCaps, CODE_EXEC, READ, EDIT
from mimir.client.guardrails.policy import approval as approval_mod
from mimir.client.guardrails.policy import engine, gates
import mimir.client.config.paths as paths
from mimir.tests.support.agents import FakeAgent


class _TmpStateDir(unittest.TestCase):
    """Point the client sidecar (and the server reader) at a temp state dir."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_state = paths.STATE_DIR
        paths.STATE_DIR = self._tmp.name
        self._old_env = os.environ.get("MIMIR_STATE_DIR")
        os.environ["MIMIR_STATE_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        paths.STATE_DIR = self._old_state
        if self._old_env is None:
            os.environ.pop("MIMIR_STATE_DIR", None)
        else:
            os.environ["MIMIR_STATE_DIR"] = self._old_env
        self._tmp.cleanup()

    def _sidecar(self) -> str:
        return os.path.join(self._tmp.name, "approved_paths.json")


class GrantPathTests(_TmpStateDir):
    def _mgr(self):
        return approval_mod.ApprovalManager(sensitive_tools=set())

    def test_allow_once_writes_sidecar_but_not_scope(self) -> None:
        m = self._mgr()
        m.paths.grant("/tmp/data/run.log", always=False)
        self.assertFalse(m.paths.covers("/tmp/data/run.log"))   # re-prompts next time
        self.assertTrue(os.path.isfile(self._sidecar()))
        import json
        self.assertIn(os.path.realpath("/tmp/data/run.log"),
                      json.load(open(self._sidecar())))

    def test_always_records_scope_and_sidecar(self) -> None:
        m = self._mgr()
        m.paths.grant("/tmp/data/run.log", always=True)
        self.assertTrue(m.paths.covers("/tmp/data/run.log"))    # no re-prompt
        import json
        self.assertIn(os.path.realpath("/tmp/data/run.log"),
                      json.load(open(self._sidecar())))

    def test_always_on_a_dir_covers_paths_under_it(self) -> None:
        # The sidecar hands the server a *root*, so a child of a granted directory
        # is already allowed there — re-prompting for it could deny nothing.
        m = self._mgr()
        m.paths.grant("/tmp/data", always=True)
        self.assertTrue(m.paths.covers("/tmp/data/sub/run.log"))
        self.assertFalse(m.paths.covers("/tmp/data-other/run.log"))

    def test_reset_clears_paths_and_sidecar(self) -> None:
        m = self._mgr()
        m.paths.grant("/tmp/data/run.log", always=True)
        m.paths.reset()
        self.assertFalse(m.paths.covers("/tmp/data/run.log"))
        import json
        self.assertEqual(json.load(open(self._sidecar())), [])

    def test_server_reads_client_sidecar(self) -> None:
        # End-to-end propagation: what the client writes, the server helper reads.
        import importlib
        from mimir.shared.paths import approved_roots as ar
        importlib.reload(ar)  # ensure it resolves state_dir() fresh
        m = self._mgr()
        m.paths.grant("/tmp/data/run.log", always=True)
        self.assertIn(os.path.realpath("/tmp/data/run.log"), ar.approved_roots())


class _FakeAgent(FakeAgent):
    def __init__(self, mgr, *, cap, script) -> None:
        super().__init__()
        self.approvals = mgr
        self.tool_caps = {"read_file_lines": ToolCaps(name="read_file_lines",
                                                       capabilities=frozenset({cap}))}
        self._script = script          # (approved, always) returned by the prompt
        self.prompts: list[str] = []          # every path asked about, flattened
        self.prompt_calls: int = 0            # how many cards the user actually saw
        self.prompt_args: list[dict | None] = []

    def get_tool_file_targets(self, tool_name, arguments):
        p = arguments.get("path")
        return [p] if isinstance(p, str) and p else []

    def request_path_approval(self, paths, tool_name, arguments=None):
        # Every outside path of the call arrives in one prompt; the call's own
        # arguments travel with them so the card can describe what the tool is
        # doing, not just which paths it touches.
        self.prompt_calls += 1
        self.prompts.extend(paths)
        self.prompt_args.append(arguments)
        return self._script


class OutOfWorkspaceGateTests(_TmpStateDir):
    def _agent(self, cap=READ, script=(True, False)):
        return _FakeAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                          cap=cap, script=script)

    def test_in_workspace_path_never_prompts(self) -> None:
        agent = self._agent()
        # A path under the workspace root (cwd) — no prompt, no violation.
        rel = "some/in_workspace_file.py"
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": rel}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [])

    def test_out_of_workspace_deny_returns_violation(self) -> None:
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "/etc/passwd"}, {}))
        self.assertIsNotNone(out)
        self.assertIn("outside the workspace", out)
        self.assertEqual(agent.prompts, [os.path.realpath("/etc/passwd")])

    def test_prompt_receives_the_calls_own_arguments(self) -> None:
        """The prompt must be able to say what the tool is doing, not just where.

        A card built from the path alone ("Out-of-workspace access: /a/b") tells the
        user nothing about the operation being approved, so the front-ends need the
        real arguments to render the usual tool description alongside it.
        """
        agent = self._agent(script=(True, False))
        args = {"path": "/etc/passwd", "start_line": 1}
        asyncio.run(gates.check_out_of_workspace_access(agent, "read_file_lines", args, {}))
        self.assertEqual(agent.prompt_args, [args])

    def test_out_of_workspace_allow_once_grants_then_reprompts(self) -> None:
        agent = self._agent(script=(True, False))
        out1 = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "/tmp/x/f.log"}, {}))
        self.assertIsNone(out1)
        # allow-once did NOT record the scope → a second call prompts again.
        out2 = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "/tmp/x/f.log"}, {}))
        self.assertIsNone(out2)
        self.assertEqual(len(agent.prompts), 2)

    def test_out_of_workspace_always_skips_second_prompt(self) -> None:
        agent = self._agent(script=(True, True))
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "/tmp/x/f.log"}, {}))
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "/tmp/x/f.log"}, {}))
        self.assertEqual(len(agent.prompts), 1)   # "always" → no re-prompt

    def test_trusted_read_root_not_prompted_for_reads(self) -> None:
        """A job log the agent itself produced is read without asking.

        The state dir is the one trusted root, which is where everything the agent
        produces lives: the bench store and both kinds of job directory, per session. Nothing of MIMIR's is in ``~/.cache``.
        """
        agent = self._agent(cap=READ)
        log = os.path.join(self._tmp.name, "sessions", "s1", "jobs", "k", "job.log")
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": log}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [])

    def test_a_bench_store_moved_elsewhere_is_read_without_asking(self) -> None:
        """``MIMIR_BENCH_DIR`` moves the benches out of the state dir; a trial's log there is
        the agent's own record, read as the state dir is."""
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        with mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": store}):
            agent = self._agent(cap=READ)
            log = os.path.join(store, "solver", "campaigns", "c1", "trials", "1", "run.log")
            out = asyncio.run(gates.check_out_of_workspace_access(
                agent, "read_file_lines", {"path": log}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [])

    def test_no_home_cache_root_is_trusted_any_more(self) -> None:
        """MIMIR writes under its state dir, the workspace and /tmp — nowhere else."""
        from mimir.shared.paths.trusted_read_roots import trusted_read_roots
        home = os.path.expanduser("~")
        for root in trusted_read_roots():
            self.assertFalse(
                os.path.realpath(root).startswith(os.path.join(home, ".cache")), root)

    def test_state_dir_is_trusted_without_the_env_var(self) -> None:
        """The client trusts its state dir from its own config; ``MIMIR_STATE_DIR`` is only in the
        servers' environment, so it is removed here.
        """
        old = os.environ.pop("MIMIR_STATE_DIR", None)
        try:
            agent = self._agent(cap=READ)
            plan = os.path.join(paths.STATE_DIR, "sessions", "s1", "plans", "p.md")
            out = asyncio.run(gates.check_out_of_workspace_access(
                agent, "read_file_lines", {"path": plan}, {}))
            self.assertIsNone(out)
            self.assertEqual(agent.prompts, [])
        finally:
            if old is not None:
                os.environ["MIMIR_STATE_DIR"] = old

    def test_scratchpad_writes_are_never_prompted(self) -> None:
        """Scratchpad writes never prompt, with or without ``MIMIR_STATE_DIR``."""
        from mimir.client.context.paths import scratch_roots
        old = os.environ.pop("MIMIR_STATE_DIR", None)
        try:
            agent = self._agent(cap=EDIT, script=(False, False))  # would DENY if asked
            probe = os.path.join(scratch_roots()[0], "probe.py")
            out = asyncio.run(gates.check_out_of_workspace_access(
                agent, "write_file", {"path": probe}, {}))
            self.assertIsNone(out)
            self.assertEqual(agent.prompts, [])
        finally:
            if old is not None:
                os.environ["MIMIR_STATE_DIR"] = old

    def test_a_bench_s_own_files_are_written_without_asking_and_its_records_are_not(self) -> None:
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        os.makedirs(os.path.join(store, "solver", "files"))
        with mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": store}):
            agent = self._agent(cap=EDIT, script=(False, False))  # would DENY if asked
            wrapper = os.path.join(store, "solver", "files", "run.sh")
            self.assertIsNone(asyncio.run(gates.check_out_of_workspace_access(
                agent, "write_file", {"path": wrapper}, {})))
            self.assertEqual(agent.prompts, [])
            ledger = os.path.join(store, "solver", "campaigns", "c1", "ledger.jsonl")
            self.assertIsNotNone(asyncio.run(gates.check_out_of_workspace_access(
                agent, "write_file", {"path": ledger}, {})))

    def test_scratchpad_grant_does_not_widen_to_its_parent(self) -> None:
        # The exemption must be the scratchpad specifically, not "the temp dir is
        # writable now" — nor a prefix match that admits a same-named sibling.
        from mimir.client.context.paths import scratch_roots
        home = scratch_roots()[0]
        agent = self._agent(cap=EDIT, script=(False, False))
        for path in (
            os.path.join(os.path.dirname(home), "someone_else.py"),
            home + "_evil/probe.py",
            os.path.join(paths.STATE_DIR, "sessions", "s1", "plans", "p.md"),
        ):
            with self.subTest(path=path):
                out = asyncio.run(gates.check_out_of_workspace_access(
                    agent, "write_file", {"path": path}, {}))
                self.assertIsNotNone(out)


class _FakeExecAgent(_FakeAgent):
    """A shell-command tool: paths arrive inside the command string.

    Its ``command_prefix`` scope makes the extractor parse the arguments as shell; every
    call starts at the workspace root.
    """

    def __init__(self, mgr, *, script) -> None:
        super().__init__(mgr, cap=CODE_EXEC, script=script)
        self.tool_caps = {
            "run_shell": ToolCaps(name="run_shell",
                                  capabilities=frozenset({CODE_EXEC}),
                                  scope={"args": ["command"], "kind": "command_prefix"})
        }

    def get_tool_file_targets(self, tool_name, arguments):
        return []


class ShellPathApprovalTests(_TmpStateDir):
    """Every out-of-workspace path a shell command names goes to the user.

    A shell command carries its paths inside a string, so the file-target extractor
    cannot see them. Without this the server refused them and no prompt was ever
    shown — leaving the user unable to grant an access they might well have wanted.
    """

    def _agent(self, script=(True, False)):
        return _FakeExecAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                              script=script)

    def test_file_operand_outside_workspace_prompts(self) -> None:
        agent = self._agent(script=(True, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cat /etc/passwd"}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [os.path.realpath("/etc/passwd")])

    def test_exec_operand_outside_workspace_prompts(self) -> None:
        # The half that used to slip through entirely: an interpreter's file operand.
        for cmd, target in (("python /tmp/evil.py", "/tmp/evil.py"),
                            ("gcc /tmp/x.c -o out.o", "/tmp/x.c"),
                            ("cp /etc/hosts here.txt", "/etc/hosts")):
            agent = self._agent(script=(True, False))
            asyncio.run(gates.check_out_of_workspace_access(agent, "run_shell", {"command": cmd}, {}))
            self.assertIn(os.path.realpath(target), agent.prompts, cmd)

    def test_denied_path_blocks_the_call(self) -> None:
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cat /etc/passwd"}, {}))
        self.assertIsNotNone(out)
        self.assertIn("outside the workspace", out)

    def test_commands_that_raise_no_prompt(self) -> None:
        # Flags (`-I/usr/include`), in-workspace paths and cds, search patterns, an
        # expansion in path position (the guard refuses it) and `$(...)` (the server
        # refuses it): none names a path the user could usefully grant.
        agent = self._agent(script=(False, False))
        for cmd in ("gcc -I/usr/include a.c -o a.out -lm", "python -m pytest",
                    "ls *.py | head", "make -j4",
                    "cat notes.txt", "python mimir/x.py", "cp a.py b.py",
                    "cd sub && ls", "cd sub/deeper && cat f.py", "ls",
                    "grep /etc/passwd notes.txt", 'sed "s|/etc/passwd|x|" f.txt',
                    "cat $CUDA_HOME/version.txt",
                    "cat $(which python)", "cat `echo /etc/passwd`"):
            with self.subTest(cmd):
                out = asyncio.run(gates.check_out_of_workspace_access(
                    agent, "run_shell", {"command": cmd}, {}))
                self.assertIsNone(out)
                self.assertEqual(agent.prompts, [])

    def test_path_beside_a_flag_expansion_still_reaches_the_user(self) -> None:
        # A bare $VAR makes a command opaque to *classification*. Letting that stop target
        # extraction has a real out-of-workspace path sitting beside the flag refused by
        # the server with no way for the user to grant it.
        agent = self._agent(script=(True, False))
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "gcc -I$CUDA_HOME/include /tmp/x.c -o a.out"}, {}))
        self.assertIn(os.path.realpath("/tmp/x.c"), agent.prompts)

    def test_quoted_metacharacter_does_not_hide_the_path(self) -> None:
        # A metacharacter inside quotes is text to bash, so the command parses and the
        # server confines its operands. Extraction has to see the same paths the server
        # will, or the one path that matters is refused there with no prompt to grant it:
        # the whole command yields no target, and the mode is never even consulted.
        agent = self._agent(script=(True, False))
        for cmd in ('ls /tmp/outside/q; echo "(absent)"',
                    "cat /tmp/outside/q && echo 'cost: $5'",
                    'grep "a>b" /tmp/outside/q'):
            agent.prompts = []
            asyncio.run(gates.check_out_of_workspace_access(
                agent, "run_shell", {"command": cmd}, {}))
            self.assertIn(os.path.realpath("/tmp/outside/q"), agent.prompts, cmd)

    def test_path_after_an_out_of_workspace_cd_asks_once(self) -> None:
        # `cd /etc && cat passwd`: the relative operand resolves under the new base,
        # so the file *is* seen — but granting the destination admits it to the
        # server as a root, so asking again for a path under it decides nothing.
        agent = self._agent(script=(True, True))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd /etc && cat passwd"}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [os.path.realpath("/etc")])

    def test_cd_outside_workspace_prompts(self) -> None:
        agent = self._agent(script=(True, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd /tmp/elsewhere && ls"}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [os.path.realpath("/tmp/elsewhere")])

    def test_cd_outside_workspace_denied_blocks_the_call(self) -> None:
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd /etc && cat passwd"}, {}))
        self.assertIsNotNone(out)
        self.assertIn("outside the workspace", out)

    def test_escape_via_relative_cd_is_caught(self) -> None:
        # `cd ..` leaves the workspace just as surely as an absolute path.
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd ../.. && ls"}, {}))
        self.assertIsNotNone(out)

    def test_chained_cds_accumulate(self) -> None:
        # Each hop resolves against the previous one, mirroring the server walk:
        # the first stays inside, the second escapes and must prompt.
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd sub && cd ../../.. && ls"}, {}))
        self.assertIsNotNone(out)

    def test_approval_is_recorded_for_the_server(self) -> None:
        # The grant must reach the sidecar the server reads per call, or the
        # approved cd would still be refused server-side.
        agent = self._agent(script=(True, True))
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cd /tmp/granted && ls"}, {}))
        from mimir.shared.paths import approved_roots as approved_roots
        self.assertIn(os.path.realpath("/tmp/granted"), approved_roots.approved_roots())

    def test_non_exec_tool_is_not_scanned_for_cd(self) -> None:
        # The gate is capability-scoped: a command-looking string in a READ tool's
        # argument is not a chdir.
        agent = _FakeAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                           cap=READ, script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "read_file_lines", {"path": "notes.txt", "q": "cd /etc"}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompts, [])


class _FakeEngineAgent(_FakeExecAgent):
    """Enough of the agent surface for the full precondition pipeline."""

    def __init__(self, mgr, *, script) -> None:
        super().__init__(mgr, script=script)
        self.tool_owner = {"run_shell": "code"}
        self.tool_approvals: list[str] = []

    def normalize_tool_arguments(self, tool_name, arguments):
        return dict(arguments)

    def rewrite_tool_for_context(self, tool_name, arguments):
        return tool_name, dict(arguments)

    def request_tool_approval(self, tool_name, arguments):
        self.tool_approvals.append(tool_name)
        return True, "approved once"

    def approval_scope(self, tool_name, arguments):
        return f"fake:{tool_name}"

    def record_denied_tool_call(self, tool_name, arguments, execution_context, note="") -> None:
        pass

    def denied_tool_result(self, tool_name, arguments, note="", execution_context=None):
        return f"denied:{tool_name}:{note}"

    def normalize_workspace_path(self, path):
        return path or ""

    def is_code_filepath(self, path):
        return str(path).endswith(".py")


class SingleApprovalPerCallTests(_TmpStateDir):
    """One call, one question: the out-of-workspace prompt subsumes the sensitive-tool one."""

    def _agent(self, script=(True, False)):
        return _FakeEngineAgent(
            approval_mod.ApprovalManager(sensitive_tools={"run_shell"}), script=script)

    def _evaluate(self, agent, command):
        return asyncio.run(engine.evaluate_tool_preconditions(
            agent=agent, tool_name="run_shell", arguments={"command": command},
            execution_context=build_execution_context(searched=True),
        ))

    def test_outside_workspace_asks_once(self) -> None:
        agent = self._agent()
        out = self._evaluate(agent, "mkdir /tmp/outside/build")
        self.assertIsNone(out.violation)
        self.assertEqual(agent.prompts, [os.path.realpath("/tmp/outside/build")])
        self.assertEqual(agent.tool_approvals, [])   # no second card

    def test_inside_workspace_still_asks_the_sensitive_card(self) -> None:
        # Nothing outside → the ordinary approval is the only one, and must remain.
        agent = self._agent()
        out = self._evaluate(agent, "mkdir build")
        self.assertIsNone(out.violation)
        self.assertEqual(agent.prompts, [])
        self.assertEqual(agent.tool_approvals, ["run_shell"])

    def test_denied_outside_path_still_blocks(self) -> None:
        agent = self._agent(script=(False, False))
        out = self._evaluate(agent, "mkdir /tmp/outside/build")
        self.assertIsNotNone(out.violation)
        self.assertIn("outside the workspace", out.violation)
        self.assertEqual(agent.tool_approvals, [])


class OneCardPerCallTests(_TmpStateDir):
    """A command naming several outside paths raises exactly ONE approval.

One per path would put three cards in front of the user for
    ``cd /data && python /opt/x.py > /var/log/y.log``, in sequence, for a decision they
    have already taken by the time they read the command.
    """

    COMMAND = "cd /tmp/one && python /opt/one/x.py > /var/tmp/one/y.log"

    def _agent(self, script=(True, False)):
        return _FakeExecAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                              script=script)

    def _expected(self) -> set[str]:
        return {os.path.realpath(p) for p in
                ("/tmp/one", "/opt/one/x.py", "/var/tmp/one/y.log")}

    def test_every_path_arrives_in_a_single_prompt(self) -> None:
        agent = self._agent()
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": self.COMMAND}, {}))
        self.assertIsNone(out)
        self.assertEqual(agent.prompt_calls, 1)
        self.assertEqual(set(agent.prompts), self._expected())

    def test_one_allow_grants_all_of_them(self) -> None:
        agent = self._agent()
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": self.COMMAND}, {}))
        # allow-once records the sidecar grant the servers read (not an "always" scope)
        for path in self._expected():
            self.assertIn(path, agent.approvals.paths.allowed)

    def test_one_deny_blocks_and_grants_nothing(self) -> None:
        agent = self._agent(script=(False, False))
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": self.COMMAND}, {}))
        self.assertIsNotNone(out)
        self.assertEqual(agent.prompt_calls, 1)
        # The refusal names the paths it refused, not just the first one it saw.
        for path in self._expected():
            self.assertIn(path, out)
            self.assertNotIn(path, agent.approvals.paths.allowed)


class ApprovalModeTests(_TmpStateDir):
    """manual / auto / auto_all — what each cran stops asking about."""

    def _agent(self, mode):
        agent = _FakeEngineAgent(
            approval_mod.ApprovalManager(sensitive_tools={"run_shell"}),
            script=(True, False))
        agent.approvals.approval_mode = mode
        return agent

    def _evaluate(self, agent, command):
        return asyncio.run(engine.evaluate_tool_preconditions(
            agent=agent, tool_name="run_shell", arguments={"command": command},
            execution_context=build_execution_context(searched=True),
        ))

    def test_manual_asks_for_both(self) -> None:
        inside = self._agent("manual")
        self._evaluate(inside, "mkdir build")
        self.assertEqual(inside.tool_approvals, ["run_shell"])
        outside = self._agent("manual")
        self._evaluate(outside, "mkdir /tmp/outside/manual")
        self.assertEqual(outside.prompt_calls, 1)

    def test_auto_passes_tools_but_still_asks_to_leave_the_workspace(self) -> None:
        inside = self._agent("auto")
        out = self._evaluate(inside, "mkdir build")
        self.assertIsNone(out.violation)
        self.assertEqual(inside.tool_approvals, [])     # no card built
        outside = self._agent("auto")
        self._evaluate(outside, "mkdir /tmp/outside/auto")
        self.assertEqual(outside.prompt_calls, 1)       # the boundary still asks

    def test_auto_all_asks_nothing_and_still_grants_the_paths(self) -> None:
        agent = self._agent("auto_all")
        out = self._evaluate(agent, "mkdir /tmp/outside/autoall")
        self.assertIsNone(out.violation)
        self.assertEqual(agent.prompt_calls, 0)
        self.assertEqual(agent.tool_approvals, [])
        self.assertIn(os.path.realpath("/tmp/outside/autoall"),
                      agent.approvals.paths.allowed)

    def test_auto_all_grants_a_path_beside_a_quoted_metacharacter(self) -> None:
        # The grant is reached through the target list, so a command whose paths went
        # unextracted bypasses the mode entirely: auto_all asks nothing, grants nothing,
        # and the server then refuses the access the mode was meant to have allowed.
        agent = self._agent("auto_all")
        out = self._evaluate(agent, 'mkdir /tmp/outside/autoallq; echo "(done)"')
        self.assertIsNone(out.violation)
        self.assertEqual(agent.prompt_calls, 0)
        self.assertIn(os.path.realpath("/tmp/outside/autoallq"),
                      agent.approvals.paths.allowed)

    def test_the_mode_is_read_afresh_at_every_call(self) -> None:
        # The switch has to work in the middle of a run: the engine reads the manager
        # at each call, so flipping it between two calls changes the second one.
        agent = self._agent("manual")
        self._evaluate(agent, "mkdir build")
        self.assertEqual(agent.tool_approvals, ["run_shell"])
        agent.approvals.approval_mode = "auto"
        self._evaluate(agent, "mkdir build2")
        self.assertEqual(agent.tool_approvals, ["run_shell"])   # no second card
        agent.approvals.approval_mode = "manual"
        self._evaluate(agent, "mkdir build3")
        self.assertEqual(agent.tool_approvals, ["run_shell", "run_shell"])

    def test_auto_does_not_revive_a_settled_refusal(self) -> None:
        # A scope already refused twice stays refused: auto mode decides what is
        # *asked*, it does not overturn an answer the user has already given.
        agent = self._agent("auto")
        ctx = build_execution_context(searched=True, denial_history=[{"scope": "fake:run_shell", "kind": "denied"}] * 2)
        out = asyncio.run(engine.evaluate_tool_preconditions(
            agent=agent, tool_name="run_shell", arguments={"command": "mkdir build"},
            execution_context=ctx,
        ))
        self.assertIsNotNone(out.violation)
        self.assertEqual(agent.tool_approvals, [])

    def test_auto_asks_about_no_command_inside_the_workspace(self) -> None:
        for command in ("pkill -f solver", "git config user.name x",
                        "ln -s build/out latest && cat latest", "rm -rf build"):
            with self.subTest(command):
                agent = self._agent("auto")
                self.assertIsNone(self._evaluate(agent, command).violation)
                self.assertEqual((agent.tool_approvals, agent.prompt_calls), ([], 0))


    def test_auto_asks_about_the_git_configuration_every_repository_reads(self) -> None:
        home = os.path.realpath(tempfile.mkdtemp(dir=self._tmp.name))
        with mock.patch.dict(os.environ, {"HOME": home}):
            for var in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
                os.environ.pop(var, None)
            agent = self._agent("auto")
            self._evaluate(agent, "git config --global user.name x")
            self.assertEqual(agent.prompts, [os.path.join(home, ".gitconfig")])
            for mode, command in (("auto", "git config --global --get user.name"),
                                  ("auto_all", "git config --global user.name x")):
                agent = self._agent(mode)
                self.assertIsNone(self._evaluate(agent, command).violation)
                self.assertEqual(agent.prompt_calls, 0)


class UnattendedModeTests(_TmpStateDir):
    """A sub-agent has no one to ask: its mode decides, and nothing prompts.

    Its stdin is the spawn server's JSON-RPC pipe, so a card there either hangs until
    the cap or reads a protocol message as the user's answer.
    """

    def _agent(self, mode):
        agent = _FakeEngineAgent(
            approval_mod.ApprovalManager(sensitive_tools={"run_shell"}),
            script=(True, False))
        agent.approvals.approval_mode = mode
        agent.approvals.unattended = True
        return agent

    def _evaluate(self, agent, command, ctx=None):
        return asyncio.run(engine.evaluate_tool_preconditions(
            agent=agent, tool_name="run_shell", arguments={"command": command},
            execution_context=ctx if ctx is not None else build_execution_context(searched=True),
        ))

    def test_manual_refuses_a_sensitive_tool_without_asking(self) -> None:
        agent = self._agent("manual")
        out = self._evaluate(agent, "mkdir build")
        self.assertIsNotNone(out.violation)
        self.assertEqual(agent.tool_approvals, [])
        payload = json.loads(out.violation)
        self.assertEqual(payload["needs_mode"], "auto")
        self.assertIn("skip", payload["hint"])
        self.assertIn("stop", payload["hint"])
        self.assertEqual(agent.approvals.mode_blocked[0]["needs"], "auto")
        self.assertNotIn("run_shell", agent.approvals.mode_blocked[0]["action"])

    def test_auto_refuses_leaving_the_workspace_without_asking(self) -> None:
        agent = self._agent("auto")
        out = self._evaluate(agent, "mkdir /tmp/outside/unattended")
        self.assertIsNotNone(out.violation)
        self.assertEqual(agent.prompt_calls, 0)
        self.assertEqual(json.loads(out.violation)["needs_mode"], "auto_all")
        self.assertNotIn(os.path.realpath("/tmp/outside/unattended"),
                         agent.approvals.paths.allowed)

    def test_the_mode_it_inherited_still_lets_through_what_it_covers(self) -> None:
        agent = self._agent("auto")
        self.assertIsNone(self._evaluate(agent, "mkdir build").violation)
        agent = self._agent("auto_all")
        self.assertIsNone(self._evaluate(agent, "mkdir /tmp/outside/all").violation)
        self.assertEqual(agent.approvals.mode_blocked, [])

    def test_a_repeat_is_still_the_mode_s_refusal_not_the_user_s(self) -> None:
        agent = self._agent("manual")
        ctx = build_execution_context(searched=True, denial_history=[{"scope": "fake:run_shell", "kind": "mode_denied"}] * 2)
        out = self._evaluate(agent, "mkdir build", ctx)
        self.assertEqual(json.loads(out.violation)["denial_kind"], "mode_denied")
        self.assertEqual(len(agent.approvals.mode_blocked), 1)

    def test_the_mode_note_maps_to_its_own_kind(self) -> None:
        self.assertEqual(approval_mod.denial_kind(approval_mod.MODE_DENIED_NOTE),
                         approval_mod.DENIAL_MODE)


if __name__ == "__main__":
    unittest.main()


class _FakeWriteAgent(_FakeAgent):
    """A file tool that writes, in a workspace at a temporary root."""

    def __init__(self, mgr, *, root, script) -> None:
        super().__init__(mgr, cap=EDIT, script=script)
        self.workspace_root = root
        self.tool_caps = {"write_file": ToolCaps(name="write_file",
                                                  capabilities=frozenset({EDIT}))}


class ProtectedWorkspacePathTests(_TmpStateDir):
    """A write where code runs later is asked about in manual; the auto modes answer for it.

    ``.mimir/plugins`` runs at the next start, ``.git/config`` on the next ``git
    status``: writing there is running code, deferred.
    """

    def setUp(self) -> None:
        super().setUp()
        self._root = tempfile.mkdtemp(dir=self._tmp.name)

    def _writer(self, script=(False, False), mode="manual"):
        mgr = approval_mod.ApprovalManager(sensitive_tools=set())
        mgr.approval_mode = mode
        return _FakeWriteAgent(mgr, root=self._root, script=script)

    def _shell(self, script=(False, False)):
        agent = _FakeExecAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                               script=script)
        agent.workspace_root = self._root
        return agent

    def _write(self, agent, rel):
        return asyncio.run(gates.check_out_of_workspace_access(
            agent, "write_file", {"path": os.path.join(self._root, rel)}, {}))

    def test_writing_a_plugin_or_git_config_is_asked_in_manual_alone(self) -> None:
        for rel in (".mimir/plugins/x.py", ".git/config", ".vscode/tasks.json",
                    "sub/.git/hooks/pre-commit"):
            with self.subTest(rel=rel):
                agent = self._writer()
                self.assertIn("code runs later", self._write(agent, rel) or "")
                self.assertEqual(agent.prompt_calls, 1)
                for mode in ("auto", "auto_all"):
                    agent = self._writer(mode=mode)
                    self.assertIsNone(self._write(agent, rel))
                    self.assertEqual(agent.prompt_calls, 0)

    def test_auto_asks_about_the_outside_path_of_a_call_alone(self) -> None:
        agent = self._shell()
        agent.approvals.approval_mode = "auto"
        asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "cp .git/config /opt/elsewhere"}, {}))
        self.assertEqual(agent.prompts, ["/opt/elsewhere"])

    def test_a_child_with_nobody_to_ask_is_told_auto_is_enough(self) -> None:
        agent = self._writer()
        agent.approvals.unattended = True
        self.assertEqual(json.loads(self._write(agent, ".git/config"))["needs_mode"], "auto")

    def test_an_ordinary_write_and_a_read_are_not(self) -> None:
        agent = self._writer()
        self.assertIsNone(asyncio.run(gates.check_out_of_workspace_access(
            agent, "write_file", {"path": os.path.join(self._root, "src/a.py")}, {})))
        reader = _FakeAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                            cap=READ, script=(False, False))
        reader.workspace_root = self._root
        self.assertIsNone(asyncio.run(gates.check_out_of_workspace_access(
            reader, "read_file_lines", {"path": os.path.join(self._root, ".git/config")}, {})))
        self.assertEqual(agent.prompt_calls + reader.prompt_calls, 0)

    def test_a_shell_write_is_asked_and_a_shell_read_is_not(self) -> None:
        agent = self._shell()
        out = asyncio.run(gates.check_out_of_workspace_access(
            agent, "run_shell", {"command": "echo x > .git/config"}, {}))
        self.assertIsNotNone(out)
        quiet = self._shell()
        self.assertIsNone(asyncio.run(gates.check_out_of_workspace_access(
            quiet, "run_shell", {"command": "cat .git/config"}, {})))
        self.assertEqual(quiet.prompt_calls, 0)

    def test_the_card_says_why(self) -> None:
        from mimir.shared.paths.protected import PROTECTED_TAG, OUTSIDE_TAG, boundary_tag
        root = os.path.realpath(self._root)
        self.assertEqual(boundary_tag(root, [os.path.join(root, ".mimir/x")]), PROTECTED_TAG)
        self.assertEqual(boundary_tag(root, ["/etc/passwd"]), OUTSIDE_TAG)
        self.assertEqual(boundary_tag(root, [os.path.join(root, ".git/x"), "/etc/x"]),
                         OUTSIDE_TAG)


class ServerRegistryTests(_TmpStateDir):
    """The server's registry holds its connection token: no tool reads it, asked or not."""

    def test_reading_the_registry_is_refused(self) -> None:
        registry = os.path.join(paths.STATE_DIR, paths.SERVER_REGISTRY_FILENAME)
        reader = _FakeAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                            cap=READ, script=(True, True))
        self.assertIn("connection token",
                      gates.check_secret_paths(reader, "read_file_lines", {"path": registry}))
        shell = _FakeExecAgent(approval_mod.ApprovalManager(sensitive_tools=set()),
                               script=(True, True))
        self.assertIsNotNone(gates.check_secret_paths(
            shell, "run_shell", {"command": f"cat {registry}"}))
        self.assertIsNone(gates.check_secret_paths(
            reader, "read_file_lines", {"path": os.path.join(paths.STATE_DIR, "x.json")}))
