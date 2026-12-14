"""Read-only classifier + approval exemption for the dual-use bash tool.

``bash_command_is_readonly`` classifies a command as read-only discovery vs
build/execution/write. Plan mode uses it to stay side-effect-free; the approval
exemption uses it to run read-only discovery unattended in **any** mode. Writes
like ``sed -i`` are not read-only and keep the approval prompt. See
``bash_classify.bash_command_is_readonly`` / ``readonly_exempt.is_readonly_invocation``.
"""
import unittest

from mimir.client.tools.bash_classify import bash_command_is_readonly
from mimir.client.guardrails.policy.readonly_exempt import is_readonly_invocation
from mimir.client.guardrails.policy.toollist import (
    tools_for_plan_mode,
    tools_for_readonly_mode,
)
from mimir.client.query_engine.readonly_guard import filter_readonly_tool_calls
from mimir.client.tools.capabilities import (
    ToolCaps,
    PLAN_BLOCKED,
    PLAN_READONLY,
    SENSITIVE,
    TASK_PLANNING,
)
from mimir.tests.support.agents import fake_agent


class BashCommandReadonlyTests(unittest.TestCase):
    def test_read_only_inspection_commands_allowed(self):
        for cmd in [
            "ls -la",
            "rg FastMCP mcp",
            "find . -name '*.py'",
            "cat file.py | head -20",
            "grep -n foo bar.py",
            "wc -l *.py",
            "which nvcc",
            "ls src && cat src/main.py",
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_build_and_exec_commands_are_not_read_only(self):
        for cmd in [
            "gcc solver.c -o solver.out -lm",
            "python -m pytest tests/",
            "python3 script.py",
            "make",
            "cmake --build .",
            "nvcc kernel.cu -o kernel.out",
            "node app.js",
            "pytest -q",
            "./solver.out",
            "chmod +x build.sh",        # a mode change is a write, not discovery
            "rg foo && python bar.py",  # one exec segment poisons the chain
            "pdflatex main.tex",        # a TeX engine writes its artefacts: an exec
            "cat foo > out.txt",        # redirection to a file
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_an_unplaced_command_is_not_read_only(self):
        # The default the denylist rests on: a head the taxonomy does not place runs,
        # but never unattended and never while planning. Which is why widening what
        # bash accepts widens what the user is *asked* about, not what slips through.
        for cmd in [
            "git commit -m wip",        # git is placed by subcommand; this one writes
            "git push",
            "rm -rf build",
            "curl -sL https://example.com",
            "tar -xzf archive.tar.gz",
            "ls && tox -e py311",       # one unplaced segment poisons the chain
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_reading_a_repository_is_read_only(self):
        """`git status` and `git log` are how you find out what a repo is.

        Left unplaced they classify as runs, and plan mode — the mode whose whole job is
        finding things out — refuses them. Observed three times in one planning phase,
        which then went looking for the same facts by walking the filesystem instead.
        """
        for cmd in [
            "git status",
            "git log --oneline -10",
            "git -C /repo status",                       # global flag eats its value
            "cd /r && git status | head -30; git log -5",  # the shape that was refused
            "git diff HEAD~1",
            "git show abc123",
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_writing_to_a_repository_is_not(self):
        """A multiplexer is only as safe as its narrowest reading."""
        for cmd in [
            "git commit -am x", "git push", "git checkout -- .", "git stash",
            "git reset --hard", "git clean -fd", "git config user.name x",
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_a_reading_head_that_runs_or_writes_is_not_read_only(self):
        """A read-only head is exempt from approval, so its arguments must keep it one.

        Each of these runs a program or writes outside the workspace while its head
        reads: GNU sed's ``e``/``w``/``r``, git's configuration and output options, a
        deletion, an environment that loads code.
        """
        for cmd in [
            "sed -n '1e touch /tmp/x' README.md",
            "sed '1!G;h;$!d;e id' f",
            "sed -ne '1e id' f",
            "sed 's/a/b/e' f", "sed 's/a/b/w out' f",
            "sed -n 'w /home/u/.bashrc' README.md",
            "sed -n '/x/{r /etc/passwd\n}' f",
            "sed -f script.sed f",
            "find . -exec sed -n '1e id' {} \\;",
            "find . -delete",
            "git -c core.fsmonitor=x status", "git -c diff.external=x diff",
            "git --git-dir=/elsewhere log",
            "git log --output=/home/u/.bashrc --format=x", "git diff --output=x",
            "git grep -Ox foo", "git grep --open-files-in-pager=x foo",
            "git branch -D main", "git branch new", "git tag v1",
            "git reflog expire --all", "git remote add o URL",
            "env GIT_EXTERNAL_DIFF=x git diff", "GIT_EXTERNAL_DIFF=x git diff",
            "env LD_PRELOAD=x cat f", "env -S 'bash -c id'",
            "sort --compress-program=./x f",
            "cat list | xargs sed -n p",
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_reading_with_those_heads_stays_read_only(self):
        for cmd in [
            "sed -n '1,20p' f.py", "sed 's|/a|/b|g' f", "sed -n '/start/,/end/p' f",
            "sed -n '5p;10p' f", "sed '1!G;h;$!d' f", "sed -E 's/(a)\\1/x/2' f",
            "git branch", "git branch -a", "git branch --list 'feat*'",
            "git branch --contains abc", "git tag -l 'v*'", "git remote -v",
            "git remote show origin", "git reflog",
            "find . -exec grep -l x {} \\;", "env LC_ALL=C sort f",
            "cat list | xargs grep -l x",
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_fd_redirection_stays_read_only(self):
        # Silencing or merging a stream adds no side effect, so it must not push a
        # discovery command out of plan mode. `which X 2>/dev/null [|| true]` is the
        # capability probe — rejecting it leaves no way to ask "is this available?"
        # except running commands that fail.
        for cmd in [
            "which nvcc 2>/dev/null",
            "which pdflatex 2>/dev/null || true",
            "grep -rn foo src 2>/dev/null",
            "module avail 2>&1 | grep -i tex",
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_inplace_and_output_write_flags_rejected(self):
        # sed -i / sort -o mutate the filesystem without a redirection, so they
        # are writes, not read-only discovery — even though their leading command
        # is filed as a read.
        for cmd in [
            "sed -i 's/x/y/' file.py",
            "sed -i.bak 's/x/y/' file.py",
            "sed --in-place 's/x/y/' file.py",
            "sed -ni 's/x/y/' file.py",
            "sort -o out.txt in.txt",
            "sort --output=out.txt in.txt",
            "cat a.py && sed -i s/x/y/ b.py",  # one write segment poisons the chain
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_sed_without_inplace_is_read_only(self):
        for cmd in [
            "sed -n '1,20p' file.py",
            "sed 's/x/y/' file.py",  # writes to stdout, not the file
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_separators_accepted_when_all_segments_read_only(self):
        for cmd in [
            "ls; pwd",
            "rg foo | grep bar | wc -l",
            "cat a.py && cat b.py",
            "grep x f || echo missing",
            "find . -name '*.c'; ls -la; cat main.c",
        ]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_module_discovery_allowed_but_load_rejected(self):
        self.assertTrue(bash_command_is_readonly("module avail"))
        self.assertTrue(bash_command_is_readonly("module list"))
        self.assertTrue(bash_command_is_readonly("module show cuda"))
        self.assertFalse(bash_command_is_readonly("module load cuda"))
        self.assertFalse(bash_command_is_readonly("module load cuda && nvcc k.cu -o k"))

    def test_env_manager_query_allowed_but_install_rejected(self):
        # Asking what is installed is discovery a plan may do; installing is not
        # (it mutates the interpreter, and a plan is drafted without the network).
        for cmd in ["pip list", "pip show numpy", "pip freeze", "conda list", "conda info"]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)
        for cmd in ["pip install requests", "conda create -n e python=3.11",
                    "conda search numpy", "pip list && pip install requests"]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)

    def test_substitution_and_malformed_rejected(self):
        for cmd in [
            "cat $(which python)",
            "echo `whoami`",
            "cat ${HOME}/x",
            "diff <(ls) <(ls)",
            "",
            "   ",
            "ls\nrm -rf .",
            None,  # type: ignore[arg-type]
        ]:
            self.assertFalse(bash_command_is_readonly(cmd), repr(cmd))


class SshToAClusterTests(unittest.TestCase):
    """Pangea3: in plan mode, `ssh p3dev01 'which nvcc; module avail'` was refused as a
    run, and the plan was left with "is there a toolchain?" as its one unknown."""

    def setUp(self):
        from unittest import mock
        patcher = mock.patch("mimir.shared.cluster.site.registered_hosts", return_value=["p3dev01"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_looking_at_a_known_clusters_login_host_is_read_only(self):
        for cmd in ["ssh p3dev01 'which nvcc nvfortran; module avail cuda'",
                    "ssh p3dev01 'module avail 2>&1 | grep -i cuda'",
                    "ssh -q -p 22 p3dev01 'ls -d /data_local/sw/cuda*; df -h /lustre'",
                    # The second session: every ssh carried -o BatchMode=yes, and asked the
                    # host, its scheduler and its toolchain.
                    "ssh -o BatchMode=yes -o ConnectTimeout=8 p3dev01 'hostname; uname -m; "
                    "module load cuda/11.8.0 2>/dev/null; nvcc --version | tail -2' 2>&1 | tail -6",
                    "ssh -oBatchMode=yes p3dev01 'lsload -R \"select[ncpus=144]\" | head; bjobs -u all'",
                    "ssh p3dev01 'nvidia-smi -i 0 -q -d CLOCK; nvidia-smi --query-gpu=name --format=csv'",
                    "ssh p3dev01 'scontrol show partition'"]:
            self.assertTrue(bash_command_is_readonly(cmd), cmd)

    def test_anything_more_is_still_a_run(self):
        for cmd in ["ssh p3dev01 'cat ~/.ssh/id_rsa'",           # a file read, out of every path check here
                    "ssh p3dev01 'cat token'",
                    "ssh p3dev01 'grep -r token /home'",
                    "ssh p3dev01 'rm -rf build'",
                    "ssh p3dev01 'ls > listing'",
                    "ssh p3dev01 'hostname > f'",
                    "ssh p3dev01 'hostname newname'",
                    "ssh p3dev01 'nvidia-smi -pm 1'",
                    "ssh p3dev01 'nvidia-smi -f out.txt'",
                    "ssh p3dev01 'scontrol update NodeName=n1'",
                    "ssh p3dev01 'module load cuda; make'",
                    "ssh p3dev01 './a.out --version'",
                    "ssh p3dev01 'srun lscpu'",                  # queues for node hours
                    "ssh -o ProxyCommand=sh p3dev01 'ls'",       # -o can run a command here
                    "ssh -oProxyCommand=sh p3dev01 'ls'",
                    "ssh -L 8080:node:80 p3dev01 'ls'",
                    "ssh elsewhere 'ls'",                        # not one of the workspace's clusters
                    "ssh p3dev01"]:
            self.assertFalse(bash_command_is_readonly(cmd), cmd)


class PlanModeToolVisibilityTests(unittest.TestCase):
    def test_plan_readonly_tool_stays_visible_plan_blocked_stripped(self):
        registry = {
            "bash_run": ToolCaps(name="bash_run", capabilities=frozenset({PLAN_READONLY, SENSITIVE}),
                                scope={"args": ["command"], "kind": "command_prefix"}),
            "write_file": ToolCaps(name="write_file", capabilities=frozenset({PLAN_BLOCKED})),
            "grep": ToolCaps(name="grep", capabilities=frozenset()),
        }
        tools = [
            {"function": {"name": "bash_run"}},
            {"function": {"name": "write_file"}},
            {"function": {"name": "grep"}},
        ]
        kept = {t["function"]["name"] for t in tools_for_plan_mode(tools, registry)}
        self.assertEqual(kept, {"bash_run", "grep"})

    def _planning_registry(self):
        """A registry telling the two planning tools apart by arg-role, as production does."""
        registry = {
            "grep": ToolCaps(name="grep", capabilities=frozenset()),
            "todo_set_plan": ToolCaps(
                name="todo_set_plan", capabilities=frozenset({TASK_PLANNING}),
                arg_roles={"plan_title": ("title",)},
            ),
            "todo_write": ToolCaps(
                name="todo_write", capabilities=frozenset({TASK_PLANNING}),
                arg_roles={"plan_steps": ("steps",)},
            ),
        }
        tools = [
            {"function": {"name": "grep"}},
            {"function": {"name": "todo_set_plan"}},
            {"function": {"name": "todo_write"}},
        ]
        return registry, tools

    def test_the_plan_mode_list_keeps_the_document_tool_through_exploration(self):
        # One list for the whole turn: the explore phase refuses the document tool at call
        # time (plan_loop) instead of withholding it, since a list rebuilt mid-turn voids
        # the prompt prefix for every step after.
        registry, tools = self._planning_registry()
        self.assertEqual(
            {t["function"]["name"] for t in tools_for_plan_mode(tools, registry)},
            {"grep", "todo_set_plan"},
        )

    def test_each_readonly_mode_hides_the_planning_tools_it_cannot_use(self):
        # ASK records nothing, so both plan-writing tools go. PLAN writes the prose
        # document only — the checklist tool (the `plan_steps` arg-role) goes, the
        # document tool stays. Withdrawing them is what lets the prompt drop the
        # matching "do not write a plan / a checklist" prohibitions.
        registry, tools = self._planning_registry()
        self.assertEqual(
            {t["function"]["name"] for t in tools_for_plan_mode(tools, registry)},
            {"grep", "todo_set_plan"},
        )
        self.assertEqual(
            {t["function"]["name"] for t in tools_for_readonly_mode(tools, registry, mode="ask")},
            {"grep"},
        )
        # No mode given: the plain read-only subset, planning tools untouched.
        self.assertEqual(
            {t["function"]["name"] for t in tools_for_readonly_mode(tools, registry)},
            {"grep", "todo_set_plan", "todo_write"},
        )


class _FakeAgent:
    def __init__(self, mode):
        self.mode = mode
        self.tool_caps = {
            "bash_run": ToolCaps(name="bash_run", capabilities=frozenset({PLAN_READONLY, SENSITIVE}),
                                scope={"args": ["command"], "kind": "command_prefix"}),
            "code_run": ToolCaps(name="code_run", capabilities=frozenset({SENSITIVE})),
            "write_file": ToolCaps(name="write_file", capabilities=frozenset({PLAN_BLOCKED})),
            "todo_set_plan": ToolCaps(name="todo_set_plan", capabilities=frozenset({TASK_PLANNING})),
            "todo_write": ToolCaps(
                name="todo_write", capabilities=frozenset({TASK_PLANNING}),
                arg_roles={"plan_steps": ("steps",)},
            ),
        }



def _call(name, args=None):
    return {"id": "1", "function": {"name": name, "arguments": args or {}}}


class ReadonlyToolCallGuardTests(unittest.TestCase):
    """The call-time guard shared by plan and ask modes (readonly_guard)."""

    def test_plan_blocked_call_dropped_with_tool_error(self):
        agent = _FakeAgent("ask")
        messages: list[dict] = []
        kept = filter_readonly_tool_calls(
            [_call("write_file", {"path": "a.py"})],
            agent=agent, messages=messages, mode_label="ask",
        )
        self.assertEqual(kept, [])
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "tool")
        self.assertIn("not available in ask mode", messages[0]["content"])

    def test_exec_bash_command_dropped_but_readonly_one_kept(self):
        agent = _FakeAgent("ask")
        messages: list[dict] = []
        kept = filter_readonly_tool_calls(
            [
                _call("bash_run", {"command": "rg foo src"}),
                _call("bash_run", {"command": "python train.py"}),
            ],
            agent=agent, messages=messages, mode_label="ask",
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["function"]["arguments"]["command"], "rg foo src")
        self.assertEqual(len(messages), 1)
        self.assertIn("read-only discovery commands", messages[0]["content"])

    def test_uncapped_tool_passes_through(self):
        agent = _FakeAgent("ask")
        messages: list[dict] = []
        calls = [_call("grep", {"pattern": "x"})]
        self.assertEqual(
            filter_readonly_tool_calls(calls, agent=agent, messages=messages, mode_label="ask"),
            calls,
        )
        self.assertEqual(messages, [])

    def test_mode_label_shapes_the_error_text(self):
        agent = _FakeAgent("plan")
        messages: list[dict] = []
        filter_readonly_tool_calls(
            [_call("write_file", {})], agent=agent, messages=messages, mode_label="plan",
        )
        self.assertIn("not available in plan mode", messages[0]["content"])

    def test_planning_calls_are_dropped_per_mode(self):
        # Defence in depth for tools the mode never advertised: ask drops both plan
        # writers, plan drops only the checklist and keeps the document tool.
        agent = _FakeAgent("ask")
        messages: list[dict] = []
        kept = filter_readonly_tool_calls(
            [_call("todo_set_plan", {}), _call("todo_write", {})],
            agent=agent, messages=messages, mode_label="ask",
        )
        self.assertEqual(kept, [])
        self.assertIn("nothing is recorded", messages[0]["content"])

        messages = []
        kept = filter_readonly_tool_calls(
            [_call("todo_set_plan", {}), _call("todo_write", {})],
            agent=_FakeAgent("plan"), messages=messages, mode_label="plan",
        )
        self.assertEqual([c["function"]["name"] for c in kept], ["todo_set_plan"])
        self.assertIn("approved the plan", messages[0]["content"])


class ReadonlyBashApprovalExemptionTests(unittest.TestCase):
    def test_read_only_bash_exempt_from_approval_in_plan_mode(self):
        agent = _FakeAgent("plan")
        self.assertTrue(is_readonly_invocation("bash_run", {"command": "rg foo src"}, agent.tool_caps))

    def test_exec_bash_not_exempt_in_plan_mode(self):
        agent = _FakeAgent("plan")
        self.assertFalse(is_readonly_invocation("bash_run", {"command": "python x.py"}, agent.tool_caps))

    def test_read_only_bash_exempt_in_agent_mode(self):
        # The exemption now applies in any mode: read-only discovery runs unattended.
        agent = _FakeAgent("agent")
        self.assertTrue(is_readonly_invocation("bash_run", {"command": "rg foo src"}, agent.tool_caps))

    def test_exec_bash_not_exempt_in_agent_mode(self):
        agent = _FakeAgent("agent")
        self.assertFalse(is_readonly_invocation("bash_run", {"command": "python x.py"}, agent.tool_caps))

    def test_inplace_write_not_exempt_in_agent_mode(self):
        # `sed -i` mutates a file — it keeps the approval prompt in every mode.
        agent = _FakeAgent("agent")
        self.assertFalse(is_readonly_invocation("bash_run", {"command": "sed -i s/x/y/ f.py"}, agent.tool_caps))

    def test_other_sensitive_tool_never_exempt(self):
        agent = _FakeAgent("agent")
        self.assertFalse(is_readonly_invocation("code_run", {"command": "rg foo"}, agent.tool_caps))


class ReadonlyInvocationTests(unittest.TestCase):
    """One answer to "does this call change anything", for every mode that asks."""

    def _caps(self):
        from mimir.client.tools.capabilities import PLAN_READONLY, ToolCaps

        return {"jobs": ToolCaps(name="jobs", capabilities=frozenset({PLAN_READONLY}),
                                 readonly_when={"arg": "op", "values": ["list", "status"]})}

    def test_a_declared_readonly_call_needs_no_approval_in_any_mode(self) -> None:
        # Plan mode ran op=list unasked; agent mode prompted for the very same call.
        from mimir.client.guardrails.policy.readonly_exempt import is_readonly_invocation

        agent = fake_agent(tool_caps=self._caps())
        self.assertTrue(is_readonly_invocation("jobs", {"op": "list"}, agent.tool_caps))
        self.assertTrue(is_readonly_invocation("jobs", {}, agent.tool_caps))
        self.assertFalse(is_readonly_invocation("jobs", {"op": "cancel"}, agent.tool_caps))


if __name__ == "__main__":
    unittest.main()
