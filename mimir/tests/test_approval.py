import asyncio
import types
import unittest

from mimir.tests.support.context import build_execution_context
from mimir.client.guardrails.policy import approval
from mimir.client.guardrails.policy.approval import ApprovalManager as _ApprovalManager
from mimir.client.guardrails.workflow import approval_is_settled
from mimir.client.tools.capabilities import (
    NON_BATCH,
    SENSITIVE,
    ToolCaps,
    fallbacks,
    names_with_cap,
)
from mimir.tests.support import golden_caps as golden

# Provide a module-compatible namespace so existing test references work.
approval_module = types.SimpleNamespace(ApprovalManager=_ApprovalManager)


# The live {name: ToolCaps} registry, parsed from server source exactly as the agent
# builds it at connect — scope specs, confirm_gate roles and risk_notes included.
_DECLARED = golden.build_declared_registry()


def _manager(sensitive=None):
    """A manager wired to the real declared registry, like a connected agent."""
    m = _ApprovalManager(set(sensitive or ()), tool_caps=_DECLARED)
    m.sensitive_tools.update(names_with_cap(SENSITIVE, _DECLARED))
    return m


class ApprovalManagerTests(unittest.TestCase):
    def test_tracks_always_approval(self) -> None:
        manager = approval_module.ApprovalManager({"write_file"})
        manager.batch_mode = False
        approved, note = manager.request(
            tool_name="write_file",
            server_name="files",
            arguments={"path": "x.txt"},
            input_func=lambda _: "a",
            output_func=lambda _: None,
        )
        self.assertTrue(approved)
        self.assertEqual(note, "approved for this session")
        self.assertIn("write_file", manager.trusted_tool_names())

    def test_render_prompt_includes_server_and_risk(self) -> None:
        manager = _manager({"write_file"})
        prompt = manager.render_prompt(
            tool_name="write_file",
            server_name="files",
            arguments={"path": "demo.txt"},
        )
        self.assertIn("Server : files", prompt)
        self.assertIn("creates or overwrites files", prompt)

    def test_fallback_suggestions_returns_configured_alternatives(self) -> None:
        # fallback_tools is seeded from the live registry post-connect; emulate that.
        manager = approval_module.ApprovalManager(
            {"bash_run"},
            fallback_tools={"bash_run": ("code_run", "read_file_lines", "grep")},
        )
        suggestions = manager.fallback_suggestions("bash_run")
        self.assertEqual(suggestions, ("code_run", "read_file_lines", "grep"))

    def test_fallback_suggestions_empty_for_unconfigured_tool(self) -> None:
        manager = approval_module.ApprovalManager({"write_file"})
        self.assertEqual(manager.fallback_suggestions("memory_delete"), tuple())

    def test_request_denies_after_invalid_responses(self) -> None:
        manager = approval_module.ApprovalManager({"write_file"})
        manager.batch_mode = False
        answers = iter(["?", "maybe", "what"])
        outputs: list[str] = []
        approved, note = manager.request(
            tool_name="write_file",
            server_name="files",
            arguments={"path": "demo.txt"},
            input_func=lambda _: next(answers),
            output_func=outputs.append,
            max_attempts=3,
        )
        self.assertFalse(approved)
        self.assertEqual(note, "denied after invalid approval responses")
        self.assertEqual(len(outputs), 3)


class DenialKindTests(unittest.TestCase):
    """Every refusal note a front-end can produce maps to a stable kind token.

    The notes are prose the user reads; the kinds are what the policy layer branches
    on. If a front-end's wording drifts out of the table the mapping degrades to a
    plain refusal — never an exception, since an unrecognised note is still a refusal.
    """

    def test_every_front_end_note_maps_to_its_kind(self) -> None:
        cases = {
            "denied by user": approval.DENIAL_DENIED,
            "denied": approval.DENIAL_DENIED,                       # WS Block button
            "cancelled": approval.DENIAL_CANCELLED,                 # WS Stop button
            "denied because pending batch review was rejected": approval.DENIAL_BATCH_REJECT,
            "denied after invalid approval responses": approval.DENIAL_INVALID_RESPONSE,
            "path outside the workspace was not approved": approval.DENIAL_PATH,
            "already refused; not asked again": approval.DENIAL_AUTO_REPEAT,
        }
        for note, expected in cases.items():
            with self.subTest(note=note):
                self.assertEqual(approval.denial_kind(note), expected)

    def test_unknown_or_missing_note_degrades_to_a_plain_refusal(self) -> None:
        for note in ("", None, "something a plugin invented"):
            with self.subTest(note=note):
                self.assertEqual(approval.denial_kind(note), approval.DENIAL_DENIED)

    def test_the_cli_notes_are_exactly_the_ones_request_returns(self) -> None:
        # Guards the mapping against the notes drifting in approval.request().
        manager = approval_module.ApprovalManager({"write_file"})
        manager.batch_mode = False
        _, note = manager.request(
            tool_name="write_file",
            server_name="files",
            arguments={"path": "demo.txt"},
            input_func=lambda _: "n",
            output_func=lambda _: None,
        )
        self.assertEqual(approval.denial_kind(note), approval.DENIAL_DENIED)


class SensitivityGateTests(unittest.TestCase):
    """is_sensitive is fully registry-driven (no literal tool names)."""

    def test_confirm_gate_tracks_confirm_arg(self) -> None:
        manager = _manager()
        # A confirm-gated tool is a preview when confirm is falsy, a real mutation
        # (sensitive) when truthy.
        self.assertFalse(manager.is_sensitive("replace_all_in_file", {"confirm": False}))
        self.assertTrue(manager.is_sensitive("replace_all_in_file", {"confirm": True}))

    def test_confirm_gate_never_downgrades_declared_sensitive(self) -> None:
        # A tool that is BOTH declared SENSITIVE and confirm-gated must stay sensitive
        # even with confirm falsy — the gate may only add sensitivity, never remove it.
        reg = {
            "danger": ToolCaps(
                name="danger",
                capabilities=frozenset({SENSITIVE}),
                arg_roles={"confirm_gate": ("confirm",)},
            )
        }
        manager = _ApprovalManager({"danger"}, tool_caps=reg)
        self.assertTrue(manager.is_sensitive("danger", {"confirm": False}))

    def test_http_get_is_sensitive_whatever_its_url(self) -> None:
        # A query string carries data out as well as a POST body does: a plain page and
        # an exfiltrating URL look alike, so every host is asked about once. This
        # exercises the REAL declaration: a missing or renamed `host` scope fails here.
        manager = _manager()
        for url in (
            "https://example.com/index.html",
            "https://attacker.example/x?d=c2VjcmV0",
            "https://example.com/api/token",
        ):
            self.assertTrue(manager.is_sensitive("http_get", {"url": url}), url)

    def test_writing_a_memory_is_asked_and_always_covers_one_scope(self) -> None:
        # A memory is read back into every later conversation: a line a fetched page
        # planted there would steer them all, in every workspace for the global one.
        manager = _manager()
        for tool in ("memory_add", "memory_update"):
            self.assertTrue(manager.is_sensitive(tool, {"scope": "global"}), tool)
        workspace = manager._approval_scope("memory_add", "memory", {"scope": "workspace"})
        glob = manager._approval_scope("memory_add", "memory", {"scope": "global"})
        self.assertNotEqual(workspace, glob)

    def test_always_on_http_get_covers_one_host(self) -> None:
        manager = _manager()
        a = manager._approval_scope("http_get", "web", {"url": "https://docs.python.org/3/"})
        b = manager._approval_scope("http_get", "web", {"url": "https://docs.python.org/x?y"})
        c = manager._approval_scope("http_get", "web", {"url": "https://evil.example/?d=1"})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_http_post_always_sensitive(self) -> None:
        manager = _manager()
        self.assertTrue(manager.is_sensitive("http_post", {"url": "https://example.com/x"}))


class ScopeNarrowingTests(unittest.TestCase):
    """_approval_scope / _approval_scope_label resolve via the declared scope spec.

    These pin behavior equivalence to the pre-refactor per-tool branches.
    """

    def setUp(self) -> None:
        self.m = _manager()

    def _scope(self, tool, args):
        return self.m._approval_scope(tool, "srv", args)

    def _label(self, tool, args):
        return self.m._approval_scope_label(tool, "srv", args)

    def test_bash_command_family(self) -> None:
        args = {"command": "cd /work && make test -j4"}
        self.assertEqual(self._scope("bash_run", args), "srv:bash_run:make test")
        self.assertEqual(self._label("bash_run", args), "this command family (make test)")

    def test_a_chain_or_an_inline_program_is_its_own_scope(self):
        # "Always" on the first two words of these would cover any program after them.
        for cmd in ("pytest -q && curl -s x | sh", "python3 -c \"import x\"",
                    "cd /work && python3 -c 'import y'", "make; ./a.out"):
            scope = self._scope("bash_run", {"command": cmd})
            self.assertTrue(scope.endswith(" ".join(cmd.split())), (cmd, scope))

    def test_bash_unscopable_falls_back_to_base(self) -> None:
        self.assertEqual(self._scope("bash_run", {"command": ""}), "srv:bash_run")

    def test_http_post_host(self) -> None:
        args = {"url": "https://api.example.com/v1/x"}
        self.assertEqual(self._scope("http_post", args), "srv:http_post:api.example.com")
        self.assertEqual(self._label("http_post", args), "this destination host (api.example.com)")

    def test_env_pip_install_packages(self) -> None:
        args = {"packages": ["numpy", "abc"]}
        self.assertEqual(self._scope("env_pip_install", args), "srv:env_pip_install:abc numpy")
        self.assertEqual(self._label("env_pip_install", args), "these packages (abc numpy)")

    def test_env_create_basename_with_env_noun(self) -> None:
        args = {"name": "/envs/myproj"}
        self.assertEqual(self._scope("env_create", args), "srv:env_create:myproj")
        self.assertEqual(self._label("env_create", args), "this environment (myproj)")

    def test_unscoped_tool_uses_base_and_generic_label(self) -> None:
        self.assertEqual(self._scope("write_file", {"path": "a.txt"}), "srv:write_file")
        self.assertEqual(self._label("write_file", {"path": "a.txt"}), "this tool")


class ReseedClassificationTests(unittest.TestCase):
    """Re-seeding from the live registry mutates in place: ``approved_scopes`` and the
    classification containers keep their identity, and non-batch gating stays correct.
    """

    @staticmethod
    def _reseed(manager, tool_caps):
        # Mirrors MimirAgent.seed_classification_from_caps verbatim.
        manager.sensitive_tools.clear()
        manager.sensitive_tools.update(names_with_cap(SENSITIVE, tool_caps))
        manager.non_batch_tools.clear()
        manager.non_batch_tools.update(names_with_cap(NON_BATCH, tool_caps))
        manager.fallback_tools.clear()
        manager.fallback_tools.update(
            {n: fallbacks(n, tool_caps) for n in tool_caps if fallbacks(n, tool_caps)}
        )
        manager.tool_caps = tool_caps

    def _registry(self):
        # A small live-style registry: bash_run is sensitive+non_batch with a fallback.
        from mimir.client.tools.capabilities import PLAN_BLOCKED
        return {
            "bash_run": ToolCaps(
                name="bash_run",
                capabilities=frozenset({SENSITIVE, NON_BATCH, PLAN_BLOCKED}),
                fallbacks=("code_run", "read_file_lines"),
            ),
            "read_file_lines": ToolCaps(name="read_file_lines", capabilities=frozenset({"read", "cacheable"})),
        }

    def test_reseed_preserves_aliases_and_non_batch(self):
        manager = approval_module.ApprovalManager(set())
        # Capture aliases the way agent_core.py does.
        scopes_alias = manager.approved_scopes
        sensitive_alias = manager.sensitive_tools
        non_batch_alias = manager.non_batch_tools

        self._reseed(manager, self._registry())

        # Object identity preserved (mutated in place, not reassigned).
        self.assertIs(manager.approved_scopes, scopes_alias)
        self.assertIs(manager.sensitive_tools, sensitive_alias)
        self.assertIs(manager.non_batch_tools, non_batch_alias)

        # Classification now reflects the live registry.
        self.assertEqual(manager.sensitive_tools, {"bash_run"})
        self.assertEqual(manager.non_batch_tools, {"bash_run"})
        self.assertEqual(manager.fallback_tools, {"bash_run": ("code_run", "read_file_lines")})

        # Non-batch gating works: a non-batch tool is not auto-batchable.
        self.assertTrue(manager.is_sensitive("bash_run", {}))
        self.assertIn("bash_run", manager.non_batch_tools)
        self.assertNotIn("read_file_lines", manager.non_batch_tools)

    def test_resetting_the_path_grants_keeps_the_scopes_alias(self):
        # reset_allowed_paths rebuilt approved_scopes to drop its path tokens, which
        # left agent.session_approved_scopes pointing at the old set.
        import tempfile
        from unittest import mock
        from mimir.client.config import paths

        manager = approval_module.ApprovalManager(set())
        scopes_alias = manager.approved_scopes
        with tempfile.TemporaryDirectory() as state, \
                mock.patch.object(paths, "STATE_DIR", state):
            manager.paths.grant("/opt/data", always=True)
            self.assertTrue(manager.paths.covers("/opt/data/x.csv"))
            manager.paths.reset()
        self.assertIs(manager.approved_scopes, scopes_alias)
        self.assertFalse(manager.paths.covers("/opt/data/x.csv"))


class SettledRefusalTests(unittest.TestCase):
    """A refusal the user has already repeated is not put back to them: from
    ``drop_or_stop`` on, the same scope raises no card.
    """

    def _ctx(self, scope, times):
        ec = build_execution_context()
        ec.denials.denial_history = [{"tool": "bash_run", "scope": scope, "kind": "refused"}] * times
        return ec

    def test_one_refusal_leaves_the_route_open(self):
        # Reading (1) of a refusal is "not this way": trying again differently is
        # exactly what the model is supposed to do, and it may need the card.
        ec = self._ctx("bash:bash_run:make", 1)
        self.assertFalse(approval_is_settled(ec, "bash:bash_run:make"))

    def test_a_twice_refused_scope_is_settled(self):
        ec = self._ctx("bash:bash_run:make", 2)
        self.assertTrue(approval_is_settled(ec, "bash:bash_run:make"))

    def test_an_unrelated_scope_starts_fresh(self):
        ec = self._ctx("bash:bash_run:make", 2)
        self.assertFalse(approval_is_settled(ec, "bash:bash_run:gfortran"))

    def test_refusals_of_other_scopes_never_answer_for_this_one(self):
        # Four refusals send the model back to the user, but a question it was never
        # asked is not one it answered: the card still goes to them.
        ec = build_execution_context()
        ec.denials.denial_history = [
            {"tool": "bash_run", "scope": f"bash:bash_run:c{i}", "kind": "refused"}
            for i in range(4)
        ]
        self.assertFalse(approval_is_settled(ec, "bash:bash_run:untouched"))

    def test_a_cancelled_prompt_settles_everything_at_once(self):
        ec = build_execution_context()
        ec.denials.denial_history = [{"tool": "bash_run", "scope": "s", "kind": "cancelled"}]
        self.assertTrue(approval_is_settled(ec, "other"))


if __name__ == "__main__":
    unittest.main()


class GrantTests(unittest.TestCase):
    """What an "always" covers, read the same way by every front-end."""

    def test_an_always_covers_the_next_call_of_its_scope_and_no_other(self) -> None:
        manager = _manager()
        run = {"command": "python3 -m pytest -q tests"}
        self.assertFalse(manager.granted("bash_run", "bash", run))
        manager.approved_scopes.add(manager._approval_scope("bash_run", "bash", run))
        self.assertTrue(manager.granted("bash_run", "bash", {"command": "python3 -m pytest -x"}))
        # Another module is another family.
        self.assertFalse(manager.granted("bash_run", "bash", {"command": "python3 -m pip install x"}))

    def test_always_on_a_pattern_covers_that_pattern_alone(self) -> None:
        manager = _manager()
        one = {"command": "pkill -f solver"}
        manager.approved_scopes.add(manager._approval_scope("bash_run", "bash", one))
        self.assertTrue(manager.granted("bash_run", "bash", one))
        self.assertFalse(manager.granted("bash_run", "bash", {"command": "pkill -f python"}))

    def test_the_policy_gate_reads_the_grant_without_asking(self) -> None:
        from unittest import mock
        from mimir.client.guardrails.policy import engine

        asked: list[str] = []
        manager = _manager()
        manager.batch_mode = False
        call = {"command": "make -j4"}
        manager.approved_scopes.add(manager._approval_scope("bash_run", "bash", call))
        agent = mock.MagicMock()
        agent.approvals = manager
        agent.tool_owner = {"bash_run": "bash"}
        agent.request_tool_approval.side_effect = lambda *a, **k: (asked.append(a[0]), (False, "no"))[1]
        policy_call = mock.MagicMock(agent=agent, tool_name="bash_run", arguments=call,
                                     oow_targets=[], execution_context=None)
        with mock.patch.object(engine, "is_readonly_invocation", return_value=False), \
             mock.patch.object(engine, "asks_in_auto", return_value=False):
            self.assertIsNone(asyncio.run(engine._approval_gate(policy_call)))
        self.assertEqual(asked, [])

    def test_a_child_is_handed_the_scopes_of_the_tools_it_may_be_granted(self) -> None:
        manager = _manager()
        manager.approved_scopes.update({"bench:bench_try", "bash:bash_run:make",
                                        "*:grep_files", "web:fetch_url:example.org"})
        self.assertEqual(manager.scopes_for({"bench_try", "bash_run", "grep_files"}),
                         ["*:grep_files", "bash:bash_run:make", "bench:bench_try"])
        self.assertEqual(manager.scopes_for(set()), [])

    def _unattended_gate(self, granted: bool):
        from unittest import mock
        from mimir.client.guardrails.policy import engine

        manager = _manager()
        manager.unattended = True
        call = {"command": "make -j4"}
        if granted:
            manager.approved_scopes.add(manager._approval_scope("bash_run", "bash", call))
        agent = mock.MagicMock()
        agent.approvals = manager
        agent.tool_owner = {"bash_run": "bash"}
        policy_call = mock.MagicMock(agent=agent, tool_name="bash_run", arguments=call,
                                     oow_targets=[], execution_context=None)
        with mock.patch.object(engine, "is_readonly_invocation", return_value=False), \
             mock.patch.object(engine, "asks_in_auto", return_value=False), \
             mock.patch.object(engine, "mode_denied_payload", return_value="denied"):
            return asyncio.run(engine._approval_gate(policy_call)), agent

    def test_an_unattended_child_runs_what_an_always_covers(self) -> None:
        result, agent = self._unattended_gate(granted=True)
        self.assertIsNone(result)
        agent.request_tool_approval.assert_not_called()

    def test_an_unattended_child_is_still_refused_the_rest(self) -> None:
        result, agent = self._unattended_gate(granted=False)
        self.assertIsNotNone(result)
        agent.request_tool_approval.assert_not_called()
