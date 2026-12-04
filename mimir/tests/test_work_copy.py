"""A copy of the project where the compute nodes see it: made, worked in, its branch pushed
back; and the cluster-workspace operations over it."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from mimir.servers.hpc import work_copy_ops
from mimir.shared.cluster import work_copy
from mimir.shared.paths.work_root import WORK_ROOT_SWITCH


def _git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


class _Project(unittest.TestCase):
    """An original repository with a commit, uncommitted and untracked work, a proxy store."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.origin = os.path.realpath(os.path.join(self.tmp, "orig"))
        self.root = os.path.join(self.tmp, "scratch")
        os.makedirs(os.path.join(self.origin, "src"))
        os.makedirs(self.root)
        _git(self.origin, "init", "-q")
        _git(self.origin, "config", "user.email", "t@t")
        _git(self.origin, "config", "user.name", "t")
        self.write("src/a.py", "a\n")
        self.write(".gitignore", "proxy_bench/\n")
        _git(self.origin, "add", "-A")
        _git(self.origin, "commit", "-qm", "init")
        self.write("src/a.py", "a\nuncommitted\n")
        self.write("src/new.py", "untracked\n")
        store = os.path.join(self.origin, "proxy_bench")
        os.makedirs(os.path.join(store, "runs", "p"))
        with open(os.path.join(store, "registry.json"), "w") as fh:
            json.dump({"p": {"executable_path": f"{self.origin}/src/a.py"}}, fh)

    def write(self, rel: str, text: str, base: str = "") -> None:
        with open(os.path.join(base or self.origin, rel), "w") as fh:
            fh.write(text)

    def read(self, path: str) -> str:
        with open(path) as fh:
            return fh.read()


class GitCopyTests(_Project):
    def test_the_clone_carries_the_work_and_moves_the_store(self) -> None:
        rec, why = work_copy.copy_project(self.origin, self.root, purged=True)
        self.assertEqual(why, "")
        work = rec["copy"]
        self.assertTrue(rec["branch"].startswith("mimir/copy-"))
        self.assertEqual(self.read(f"{work}/src/a.py"), "a\nuncommitted\n")
        self.assertEqual(self.read(f"{work}/src/new.py"), "untracked\n")
        registry = json.loads(self.read(f"{work}/proxy_bench/registry.json"))
        self.assertEqual(registry["p"]["executable_path"], f"{work}/src/a.py")
        self.assertFalse(os.path.exists(f"{work}/proxy_bench/runs"))
        self.assertEqual(work_copy.marker(work)["origin"], self.origin)

    def _push_back(self, rec: dict) -> None:
        """What the agent does to bring the work back: commit everything, push the branch."""
        _git(rec["copy_top"], "add", "-A")
        _git(rec["copy_top"], "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-qm", "the axis")
        _git(rec["copy_top"], "push", "-q", "origin", rec["branch"])

    def test_the_pushed_branch_carries_the_work_and_not_the_copy_s_records(self) -> None:
        rec, _ = work_copy.copy_project(self.origin, self.root, purged=False)
        work = rec["copy"]
        self.write("src/a.py", "faster\n", base=work)
        self.write("MIMIR.md", "notes for the next session\n", base=work)
        self._push_back(rec)
        self.assertEqual(_git(self.origin, "show", f"{rec['branch']}:src/a.py"), "faster\n")
        # The copy's notes and records stay with the copy.
        listed = _git(self.origin, "ls-tree", "-r", "--name-only", rec["branch"])
        self.assertNotIn("MIMIR.md", listed)
        self.assertNotIn("work_copy.json", listed)
        self.assertEqual(self.read(f"{self.origin}/src/a.py"), "a\nuncommitted\n")

    def test_the_copy_says_what_it_is_in_its_notes_after_what_they_held(self) -> None:
        self.write("MIMIR.md", "Project notes.\n")
        _git(self.origin, "add", "MIMIR.md")
        _git(self.origin, "commit", "-qm", "notes")
        rec, _ = work_copy.copy_project(self.origin, self.root, purged=True)
        work = rec["copy"]
        notes = self.read(f"{work}/MIMIR.md")
        self.assertTrue(notes.startswith("Project notes.\n\n## This directory is a work copy"))
        for fact in (self.origin, rec["branch"], "purges", "git push origin", "p."):
            self.assertIn(fact, notes)
        self.write("MIMIR.md", notes + "Continue the tiling axis.\n", base=work)
        self._push_back(rec)
        self.assertEqual(_git(self.origin, "show", f"{rec['branch']}:MIMIR.md"),
                         "Project notes.\n")

    def test_a_checkpoint_pushes_only_from_a_purged_copy(self) -> None:
        kept, _ = work_copy.copy_project(self.origin, self.root, purged=False)
        self.assertEqual(work_copy.checkpoint(kept["copy"], "best"), "")
        self.assertNotIn(kept["branch"], _git(self.origin, "branch"))

    def test_a_second_copy_at_the_same_place_is_refused(self) -> None:
        work_copy.copy_project(self.origin, self.root, purged=False)
        rec, why = work_copy.copy_project(self.origin, self.root, purged=False)
        self.assertIsNone(rec)
        self.assertIn("already exists", why)

    def test_a_project_outside_git_is_asked_to_go_under_it(self) -> None:
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        rec, why = work_copy.copy_project(plain, self.root, purged=False)
        self.assertIsNone(rec)
        self.assertIn("git init", why)


class PlainCopyTests(_Project):
    """Without git installed: a copy of the files, that says so."""

    def test_the_files_are_copied_and_the_notes_say_how_they_go_back(self) -> None:
        with mock.patch.object(work_copy.shutil, "which", return_value=None):
            rec, why = work_copy.copy_project(self.origin, self.root, purged=False)
        self.assertEqual(why, "")
        self.assertFalse(rec["git"])
        work = rec["copy"]
        self.assertEqual(self.read(f"{work}/src/a.py"), "a\nuncommitted\n")
        self.assertIn("without git", self.read(f"{work}/MIMIR.md"))


class OperationTests(_Project):
    def _in(self, root: str):
        return mock.patch.dict(os.environ, {"MCP_FILES_ROOT": root})

    def test_copy_is_refused_only_where_it_cannot_be_made(self) -> None:
        with self._in(self.origin):
            said = work_copy_ops.copy(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(said["status"], "error")
        self.assertIn("does not exist", said["error"])

    def test_copy_says_what_to_ask_the_user(self) -> None:
        with self._in(self.origin), mock.patch.dict(os.environ, {"SCRATCH": self.root}):
            said = work_copy_ops.copy(self.root)
        self.assertEqual(said["status"], "ok")
        self.assertTrue(said["copy"]["purged"])
        self.assertIn("MIMIR.md", said["note"])
        self.assertIn("op='adopt'", said["note"])
        self.assertIn("pushed to the original", said["note"])

    def test_adopt_moves_to_a_copy_and_back_to_its_original_only(self) -> None:
        rec, _ = work_copy.copy_project(self.origin, self.root, purged=False)
        with self._in(self.origin):
            there = work_copy_ops.adopt(rec["copy"])
            elsewhere = work_copy_ops.adopt(self.tmp)
        self.assertEqual(there[WORK_ROOT_SWITCH], {"path": os.path.realpath(rec["copy"])})
        self.assertEqual(elsewhere["status"], "error")
        with self._in(rec["copy"]):
            back = work_copy_ops.adopt(self.origin)
        self.assertEqual(back[WORK_ROOT_SWITCH], {"path": self.origin})


if __name__ == "__main__":
    unittest.main()
