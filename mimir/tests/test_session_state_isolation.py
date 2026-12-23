"""Every path that belongs to a conversation names that conversation.

Servers get ``MIMIR_SESSION_ID`` at spawn; the client passes the session explicitly.
``session_id=None`` (CLI, runner, tests) resolves through the pointer, then the root.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from mimir.shared.paths.state import (
    active_session_id,
    global_state_dir,
    scratch_dir,
    session_dir,
    session_file,
    session_state_dir,
    sessions_root,
    subagents_dir,
)
from mimir.tests.support.agents import fake_agent


class _StateDirCase(unittest.TestCase):
    """A throwaway state dir, with no session named anywhere."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = os.path.join(self._tmp.name, "state")
        os.makedirs(self.state)
        # MIMIR_SESSION_ID must be *absent*, not empty: the suite may inherit one.
        env = patch.dict(os.environ, {"MIMIR_STATE_DIR": self.state}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MIMIR_SESSION_ID", None)

    def write_pointer(self, session_id: str) -> None:
        with open(os.path.join(self.state, "active_session"), "w", encoding="utf-8") as fh:
            fh.write(session_id)


class ActiveSessionResolutionTests(_StateDirCase):
    """Which answer wins, and why that order and not the other one."""

    def test_environment_beats_the_pointer(self):
        """The whole point: a server answers for ITS session, not the visible one."""
        self.write_pointer("the-one-on-screen")
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "mine"}):
            self.assertEqual(active_session_id(), "mine")

    def test_the_pointer_answers_for_the_single_session_ends(self):
        self.write_pointer("only-session")
        self.assertEqual(active_session_id(), "only-session")

    def test_an_empty_environment_variable_is_not_an_answer(self):
        """Servers of a session-less agent get "" — that must not shadow the pointer."""
        self.write_pointer("only-session")
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "   "}):
            self.assertEqual(active_session_id(), "only-session")

    def test_no_session_anywhere_is_the_empty_string(self):
        self.assertEqual(active_session_id(), "")


class SessionStateDirTests(_StateDirCase):
    """The per-conversation directory, and the fallback that preserved behaviour."""

    def test_two_sessions_get_two_directories(self):
        a = session_state_dir(self.state, "aaa")
        b = session_state_dir(self.state, "bbb")
        self.assertNotEqual(a, b)
        self.assertEqual(a, os.path.join(self.state, "sessions", "aaa"))

    def test_no_session_falls_back_to_the_state_dir_itself(self):
        """What keeps the CLI's paths where the CLI expects them."""
        self.assertEqual(session_state_dir(self.state, ""), self.state)
        self.assertEqual(session_state_dir(self.state), self.state)

    def test_none_resolves_through_the_pointer_but_an_explicit_id_does_not(self):
        """``None`` means "I have no session"; "" means "no session, full stop"."""
        self.write_pointer("pointed-at")
        self.assertEqual(
            session_state_dir(self.state), os.path.join(self.state, "sessions", "pointed-at")
        )
        self.assertEqual(session_state_dir(self.state, ""), self.state)

    def test_resolving_a_path_creates_nothing(self):
        """A read-only path check must not materialise directories."""
        session_state_dir(self.state, "ghost")
        self.assertFalse(os.path.exists(os.path.join(self.state, "sessions")))


class LayoutTests(_StateDirCase):
    """Where each piece of a conversation lives, named in one place."""

    def test_a_conversation_and_its_sub_agents(self):
        self.assertEqual(sessions_root(self.state), os.path.join(self.state, "sessions"))
        self.assertEqual(session_dir("s1", self.state),
                         os.path.join(self.state, "sessions", "s1"))
        self.assertEqual(subagents_dir("s1", self.state),
                         os.path.join(self.state, "sessions", "s1", "subagents"))

    def test_a_file_of_no_session_is_in_the_root_whatever_the_pointer_says(self):
        self.write_pointer("pointed-at")
        self.assertEqual(session_file("todo_list.md", None, self.state),
                         os.path.join(self.state, "todo_list.md"))
        self.assertEqual(session_file("todo_list.md", "s1", self.state),
                         os.path.join(self.state, "sessions", "s1", "todo_list.md"))


class ScratchIsolationTests(_StateDirCase):
    def test_two_sessions_get_two_scratchpads(self):
        with patch.dict(os.environ, {"MIMIR_SCRATCH_DIR": "/tmp/scratch-home"}):
            self.assertEqual(scratch_dir(self.state, "aaa"), "/tmp/scratch-home/aaa")
            self.assertEqual(scratch_dir(self.state, "bbb"), "/tmp/scratch-home/bbb")

    def test_an_explicit_id_beats_the_environment(self):
        """The client half: one process, N sessions, one os.environ."""
        with patch.dict(os.environ, {"MIMIR_SCRATCH_DIR": "/tmp/scratch-home",
                                     "MIMIR_SESSION_ID": "someone-else"}):
            self.assertEqual(scratch_dir(self.state, "mine"), "/tmp/scratch-home/mine")


class ApprovedPathsAreNotSharedTests(_StateDirCase):
    """The security half: a grant widens the sandbox of the session that was asked.

    One file per workspace would have a second session *truncate* the first one's
    allowlist mid-run — revoking paths it is actively writing under — and then inherit
    whatever the first was granted.
    """

    def _manager(self, session_id):
        from mimir.client.guardrails.policy.approval import ApprovalManager
        return ApprovalManager(session_id=session_id)

    def _patched_state_dir(self):
        # The client reads STATE_DIR frozen at import, so point it at the temp dir.
        return patch("mimir.client.config.paths.STATE_DIR", self.state)

    def test_each_session_writes_its_own_file(self):
        with self._patched_state_dir():
            a, b = self._manager("aaa"), self._manager("bbb")
            self.assertNotEqual(a.paths.sidecar_file(), b.paths.sidecar_file())
            self.assertIn(os.path.join("sessions", "aaa"), a.paths.sidecar_file())

    def test_a_grant_in_one_session_is_invisible_to_the_other(self):
        with self._patched_state_dir():
            a, b = self._manager("aaa"), self._manager("bbb")
            a.paths.grant("/data/elsewhere", always=False)
            self.assertEqual(self._read(a), [os.path.realpath("/data/elsewhere")])
            self.assertEqual(self._read(b), [])

    def test_resetting_one_session_leaves_the_others_grants_standing(self):
        with self._patched_state_dir():
            a, b = self._manager("aaa"), self._manager("bbb")
            a.paths.grant("/data/a-needs-this", always=True)
            b.paths.reset()
            self.assertEqual(self._read(a), [os.path.realpath("/data/a-needs-this")])

    def test_a_session_less_agent_keeps_the_root_file(self):
        with self._patched_state_dir():
            cli = self._manager(None)
            self.assertEqual(
                cli.paths.sidecar_file(), os.path.join(self.state, "approved_paths.json")
            )

    def _read(self, manager):
        try:
            with open(manager.paths.sidecar_file()) as fh:
                return json.load(fh)
        except OSError:
            return []


class RunChannelIsolationTests(_StateDirCase):
    """Two conversations can each have a blocking run; a divert must reach its own."""

    def test_the_two_ends_agree_on_one_directory_per_session(self):
        from mimir.shared import run_channel
        mine = run_channel._dir("bash_run", self.state, "aaa")
        theirs = run_channel._dir("bash_run", self.state, "bbb")
        self.assertNotEqual(mine, theirs)
        self.assertEqual(
            mine, os.path.join(self.state, "sessions", "aaa", "runs", "bash_run")
        )

    def test_the_server_half_resolves_the_same_path_from_its_environment(self):
        """Server and client must name the same file, or a divert reaches nothing."""
        from mimir.shared import run_channel as server_side
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "aaa"}):
            self.assertEqual(
                server_side._dir("bash_run"),
                os.path.join(self.state, "sessions", "aaa", "runs", "bash_run"),
            )


class AgentCarriesItsSessionTests(_StateDirCase):
    """The id reaches every place that names a session file, not the pointer."""

    def test_the_todo_file_named_in_the_system_prompt_is_the_agents_own(self):
        """It goes into the prompt, so the pointer would aim every agent at one list."""
        from mimir.client.agent_core import MimirAgent
        with patch("mimir.client.config.paths.STATE_DIR", self.state), \
             patch("mimir.client.agent_core.STATE_DIR", self.state):
            self.write_pointer("the-one-on-screen")
            agent = MimirAgent(session_id="mine")
            # todo_file is gated on a planning tool being connected.
            with patch("mimir.client.agent_core.names_with_cap", return_value=["todo_write"]):
                self.assertEqual(
                    agent.todo_file(),
                    os.path.join(self.state, "sessions", "mine", "todo_list.md"),
                )

    def test_the_approval_manager_inherits_the_agents_session(self):
        from mimir.client.agent_core import MimirAgent
        agent = MimirAgent(session_id="mine")
        self.assertEqual(agent.approvals.session_id, "mine")

    def test_servers_are_told_which_session_they_serve(self):
        """What makes every server-side state path per-conversation."""
        from mimir.client.integration import server_manager
        agent = fake_agent(session_id="mine", model="m", backend="vllm",
                                      workspace_root="/w", server_env={})
        self.assertEqual(server_manager.server_environment(agent)["MIMIR_SESSION_ID"], "mine")
        agent.session_id = None
        self.assertEqual(server_manager.server_environment(agent)["MIMIR_SESSION_ID"], "")

    def test_a_server_gets_the_secrets_it_needs_and_no_other(self):
        """A key in the bash server's environment is readable by every command it runs
        (``cat /proc/$PPID/environ``): each server gets only its own."""
        from mimir.client.integration import server_manager
        agent = fake_agent(session_id="s", model="m", backend="vllm",
                           workspace_root="/w", server_env={})
        secrets = {"ANTHROPIC_API_KEY": "a", "GITHUB_TOKEN": "g", "VLLM_API_KEY": "v",
                   "AWS_SECRET_ACCESS_KEY": "s", "MIMIR_VLLM_TOKENIZE": "1"}
        with patch.dict(os.environ, secrets):
            bash = server_manager.server_environment(agent, "bash")
            github = server_manager.server_environment(agent, "github")
            child = server_manager.server_environment(agent, "agent")
        for name in ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "VLLM_API_KEY", "AWS_SECRET_ACCESS_KEY"):
            self.assertNotIn(name, bash, name)
        self.assertEqual(bash["MIMIR_VLLM_TOKENIZE"], "1")   # a setting, not a token
        self.assertEqual(github["GITHUB_TOKEN"], "g")
        self.assertNotIn("ANTHROPIC_API_KEY", github)
        self.assertEqual(child["ANTHROPIC_API_KEY"], "a")


class GlobalStateDirTests(unittest.TestCase):
    """The machine-wide state tier, and where it must not land: the user's real home, or
    ``/tmp`` directly.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # All three must be absent rather than empty: the suite may inherit any of them.
        for var in ("MIMIR_GLOBAL_STATE_DIR", "MIMIR_STATE_HOME", "MIMIR_STATE_DIR"):
            env = patch.dict(os.environ, {}, clear=False)
            env.start()
            self.addCleanup(env.stop)
            os.environ.pop(var, None)

    def test_the_explicit_variable_wins(self) -> None:
        pinned = os.path.join(self._tmp.name, "pinned")
        os.environ["MIMIR_GLOBAL_STATE_DIR"] = pinned
        os.environ["MIMIR_STATE_HOME"] = os.path.join(self._tmp.name, "home")
        self.assertEqual(global_state_dir(), pinned)
        # A passed home does not override what the environment pins.
        self.assertEqual(global_state_dir(os.path.join(self._tmp.name, "other")), pinned)

    def test_a_passed_home_is_used_before_the_environment(self) -> None:
        os.environ["MIMIR_STATE_HOME"] = os.path.join(self._tmp.name, "env-home")
        home = os.path.join(self._tmp.name, "client-home")
        self.assertEqual(global_state_dir(home), os.path.join(home, "global"))

    def test_the_state_home_is_the_next_fallback(self) -> None:
        home = os.path.join(self._tmp.name, "home")
        os.environ["MIMIR_STATE_HOME"] = home
        self.assertEqual(global_state_dir(), os.path.join(home, "global"))

    def test_with_only_a_state_dir_it_stays_inside_it(self) -> None:
        # Not dirname(state_dir): the suite points MIMIR_STATE_DIR at a mkdtemp(), whose
        # parent is /tmp. Collapsing the tier inside the state dir is hermetic instead.
        state = os.path.join(self._tmp.name, "state")
        os.environ["MIMIR_STATE_DIR"] = state
        resolved = global_state_dir()
        self.assertEqual(resolved, os.path.join(state, "global"))
        self.assertNotEqual(resolved, os.path.join(os.path.dirname(state), "global"))

    def test_it_never_reaches_the_users_home_when_a_state_dir_is_set(self) -> None:
        # The regression that would quietly write the developer's own global memory.
        os.environ["MIMIR_STATE_DIR"] = os.path.join(self._tmp.name, "state")
        self.assertFalse(
            global_state_dir().startswith(os.path.realpath(os.path.expanduser("~")) + os.sep)
        )

    def test_with_only_a_files_root_it_stays_inside_the_workspace(self) -> None:
        root = os.path.join(self._tmp.name, "workspace")
        with patch.dict(os.environ, {"MCP_FILES_ROOT": root}, clear=False):
            self.assertEqual(global_state_dir(),
                             os.path.join(root, ".mimir", "global"))

    def test_it_creates_nothing(self) -> None:
        home = os.path.join(self._tmp.name, "home")
        self.assertFalse(os.path.exists(global_state_dir(home)))


if __name__ == "__main__":
    unittest.main()
