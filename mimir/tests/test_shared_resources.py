"""Shared resources under concurrent sessions: no single-slot pointer, no
test-then-create, no unlocked read-modify-write or truncating write.

Memory, environments, the module catalogue and the proxy store stay per workspace.
"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from mimir.client.config import paths
from mimir.tests.support.agents import fake_agent

SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"


class EnvCreateRaceTests(unittest.TestCase):
    """The name is claimed with the one operation the filesystem makes atomic."""

    def setUp(self) -> None:
        from mimir.servers.hpc import server_env
        self.server_env = server_env
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig = self.server_env._ENV_HOME
        self.server_env._ENV_HOME = os.path.join(self._tmp.name, "envs")
        self.addCleanup(setattr, self.server_env, "_ENV_HOME", self._orig)

    def test_the_second_request_for_a_name_is_refused_not_merged(self) -> None:
        # Stand in for the venv build: the claim is what this is about, not the build.
        self.addCleanup(setattr, self.server_env, "_run", self.server_env._run)
        self.server_env._run = lambda argv: {"ok": True, "stderr": "", "returncode": 0}
        first = self.server_env.env_create("shared-name")
        second = self.server_env.env_create("shared-name")
        self.assertEqual(first.get("status"), "ok")
        self.assertEqual(second.get("status"), "error")
        self.assertIn("already exists", second.get("error", ""))

    def test_a_failed_build_does_not_leave_the_name_claimed(self) -> None:
        self.addCleanup(setattr, self.server_env, "_run", self.server_env._run)
        self.server_env._run = lambda argv: {
            "ok": False, "stderr": "boom", "returncode": 1}
        self.assertEqual(self.server_env.env_create("doomed").get("status"), "error")
        self.assertFalse(os.path.exists(os.path.join(self.server_env._ENV_HOME, "doomed")))


class PreferencesConcurrencyTests(unittest.TestCase):
    """Two sessions toggling at once must not drop one of the two changes."""

    def setUp(self) -> None:
        from mimir.client.config import preferences
        self.preferences = preferences
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = patch.object(paths, "STATE_DIR", self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_concurrent_writers_keep_both_keys(self) -> None:
        barrier = threading.Barrier(2)

        def toggle_servers() -> None:
            barrier.wait()
            for _ in range(40):
                self.preferences.save_disabled({"web"}, set(), set())

        def set_temperature() -> None:
            barrier.wait()
            for _ in range(40):
                self.preferences.save_temperature("some-model", 0.5)

        threads = [threading.Thread(target=toggle_servers),
                   threading.Thread(target=set_temperature)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        payload = self.preferences.load_preferences()
        self.assertEqual(payload.get("disabled_servers"), ["web"])
        self.assertEqual(payload.get("temperatures"), {"some-model": 0.5})


class AtomicWriteTests(unittest.TestCase):
    """A reader must see the old file or the new one, never half of either."""

    def test_the_vector_cache_writes_through_a_rename(self) -> None:
        import json as _json
        from mimir.servers.hpc import vector_cache
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "vectors.json")
            vector_cache.save_vectors(path, {"a": [1.0, 2.0]})
            with open(path) as fh:
                self.assertEqual(_json.load(fh), {"a": [1.0, 2.0]})
            # Nothing half-written left behind for a reader to trip over.
            self.assertEqual(os.listdir(d), ["vectors.json"])


class WhatStaysSharedTests(unittest.TestCase):
    """The deliberate half of the decision, stated so a later change has to argue.

    These belong to the workspace, not to a conversation. Per session they would be
    rebuilt for every new chat — minutes for a venv or a module catalogue, gigabytes for
    sealed reference fields — and the memory store exists precisely to outlive one.
    """

    def test_workspace_goods_resolve_off_the_state_dir_root(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with patch.dict(os.environ, {"MIMIR_STATE_DIR": d, "MIMIR_SESSION_ID": "s1"}):
                from mimir.shared.paths.state import session_state_dir, state_dir
                self.assertEqual(state_dir(), d)
                # The conversation's own corner is a subdirectory of it, not a
                # replacement for it.
                self.assertTrue(session_state_dir().startswith(d))
                self.assertNotEqual(session_state_dir(), state_dir())

    def test_the_memory_dir_is_not_per_session(self) -> None:
        import importlib.util
        from mimir.servers.agent_state import server_memory
        from mimir.tests.support.modules import spec_for
        with tempfile.TemporaryDirectory() as d, \
                patch.dict(os.environ, {"MIMIR_STATE_DIR": d, "MIMIR_SESSION_ID": "s1"}):
            spec = spec_for(server_memory.__file__)
            fresh = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fresh)
            self.assertEqual(fresh.MEMORY_DIR, os.path.join(d, "memory"))


if __name__ == "__main__":
    unittest.main()


class RevertProtectsConcurrentWorkTests(unittest.TestCase):
    """A revert undoes the diff the user looked at, and only that: the digest recorded with
    the diff is checked before writing.
    """

    def _manager(self):
        from mimir.client.guardrails.policy.approval import ApprovalManager
        return ApprovalManager()

    def test_a_file_untouched_since_the_review_may_be_reverted(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            approvals = self._manager()
            approvals.batch.note_reviewed(path, "edited\n")
            self.assertIs(approvals.batch.reviewed_matches(path), True)

    def test_a_file_changed_since_the_review_may_not(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            approvals = self._manager()
            approvals.batch.note_reviewed(path, "edited\n")
            with open(path, "w") as fh:          # another session, or the user's editor
                fh.write("edited, then edited again by someone else\n")
            self.assertIs(approvals.batch.reviewed_matches(path), False)

    def test_a_file_deleted_since_the_review_counts_as_moved(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            approvals = self._manager()
            approvals.batch.note_reviewed(path, "edited\n")
            os.remove(path)
            self.assertIs(approvals.batch.reviewed_matches(path), False)

    def test_an_unrecorded_file_abstains_rather_than_blocking(self) -> None:
        """A guard that cannot tell must not stand in the way of the user's own undo."""
        approvals = self._manager()
        self.assertIsNone(approvals.batch.reviewed_matches("/nowhere/at/all.py"))

    def _reviewed(self, path: str, original: str):
        """A worker whose agent snapshotted *path* at *original*, after it built the diff."""
        import types
        from mimir.tests.support.workers import bare_worker
        approvals = self._manager()
        approvals.batch.snapshots[path] = original
        worker = bare_worker(agent=fake_agent(approvals=approvals))
        worker.review.batch_status()
        return types.SimpleNamespace(screen=types.SimpleNamespace(worker=worker))

    def test_a_revert_restores_the_file_the_user_reviewed(self) -> None:
        from mimir.client.ui.ws.connection.handlers.cards import CardHandlers
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            view = self._reviewed(path, "original\n")
            self.assertTrue(CardHandlers._revert_one(view, path, "original\n"))
            with open(path) as fh:
                self.assertEqual(fh.read(), "original\n")

    def test_a_revert_leaves_a_file_changed_since_the_review(self) -> None:
        from mimir.client.ui.ws.connection.handlers.cards import CardHandlers
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            view = self._reviewed(path, "original\n")
            with open(path, "w") as fh:
                fh.write("edited again elsewhere\n")
            self.assertFalse(CardHandlers._revert_one(view, path, "original\n"))
            with open(path) as fh:
                self.assertEqual(fh.read(), "edited again elsewhere\n")


class ReviewBarNamesTests(unittest.TestCase):
    """The review bar names a file relative to the agent's work root, whatever the process
    cwd and however the path was written, and takes that name back to keep or revert it."""

    def _view(self, root: str, path: str, original: str):
        import types
        from mimir.client.guardrails.policy.approval import ApprovalManager
        from mimir.tests.support.workers import bare_worker
        approvals = ApprovalManager()
        approvals.batch.snapshots[path] = original
        worker = bare_worker(agent=fake_agent(approvals=approvals, workspace_root=root))
        worker.review._out_q = types.SimpleNamespace(put=lambda _msg: None)
        return worker, types.SimpleNamespace(worker=worker)

    def test_a_path_through_a_link_to_the_root_is_named_from_the_root(self) -> None:
        from mimir.client.context.paths import normalize_workspace_path
        with tempfile.TemporaryDirectory() as d:
            real = os.path.join(d, "real")
            os.makedirs(os.path.join(real, "pkg"))
            os.symlink(real, os.path.join(d, "link"))
            linked = os.path.join(d, "link", "pkg", "new.py")    # need not exist
            self.assertEqual(normalize_workspace_path(linked, cwd=real), "pkg/new.py")
            self.assertEqual(normalize_workspace_path(linked, cwd=os.path.join(d, "link")),
                             "pkg/new.py")
            outside = os.path.join(d, "elsewhere.py")
            self.assertEqual(normalize_workspace_path(outside, cwd=real), outside)

    def test_the_bar_names_files_from_the_work_root_not_the_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            path = os.path.join(root, "pkg", "f.py")
            os.makedirs(os.path.dirname(path))
            with open(path, "w") as fh:
                fh.write("edited\n")
            worker, _screen = self._view(root, path, "original\n")
            with patch("os.getcwd", return_value=other):
                files = worker.review.batch_status()
            self.assertEqual([f["file"] for f in files], ["pkg/f.py"])
            self.assertIn("+++ b/pkg/f.py", files[0]["patch"])

    def test_a_file_is_reverted_by_the_name_the_bar_gave_it(self) -> None:
        import asyncio
        from mimir.client.ui.ws.connection.handlers.cards import CardHandlers
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "f.py")
            with open(path, "w") as fh:
                fh.write("edited\n")
            worker, screen = self._view(root, path, "original\n")
            name = worker.review.batch_status()[0]["file"]
            self.assertEqual(name, "f.py")
            handlers = CardHandlers(view=None, out=None, pool=None, screen=screen)
            asyncio.run(handlers.on_batch_review_revert_file({"file": name}))
            with open(path) as fh:
                self.assertEqual(fh.read(), "original\n")
            self.assertEqual(worker.agent.approvals.batch.snapshots, {})
