"""``replace_in_file`` reports a clear no-op when the edit is already in the file; a wrong
anchor still errors. Paths are absolute.
"""

import unittest

from mimir.servers.workspace import server_files as sf
from mimir.tests.support.edits import EditCase


class AlreadyAppliedTests(EditCase):
    def test_reapplied_replacement_is_noop_not_error(self) -> None:
        fp = self._write("beta = 2\nkeep = 0\n")   # already holds the intended result
        res = sf.replace_in_file(path=fp, old_text="alpha = 1", new_text="beta = 2")
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res.get("operation"), "noop")
        self.assertIn("already applied", res.get("reason", ""))

    def test_reapplied_deletion_is_noop(self) -> None:
        fp = self._write("keep = 0\n")             # the line to delete is already gone
        res = sf.replace_in_file(path=fp, old_text="gamma = 3\n", new_text="")
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res.get("operation"), "noop")

    def test_genuine_wrong_anchor_still_errors(self) -> None:
        # new_text is NOT present → this is a real miss, not an already-applied edit.
        fp = self._write("beta = 2\n")
        res = sf.replace_in_file(path=fp, old_text="alpha = 1", new_text="zeta = 9")
        self.assertEqual(res.get("status"), "error")
        self.assertIn("not found", res.get("error", "").lower())

    def test_normal_edit_unaffected(self) -> None:
        fp = self._write("N = 10\n")
        res = sf.replace_in_file(path=fp, old_text="N = 10", new_text="N = 20")
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res.get("operation"), "replaced")

    def test_replace_all_already_applied_is_noop(self) -> None:
        fp = self._write("beta = 2\nbeta = 2\n")
        res = sf.replace_all_in_file(path=fp, old_text="alpha = 1",
                                     new_text="beta = 2", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res.get("operation"), "noop")

    def test_replace_all_genuine_miss_still_errors(self) -> None:
        fp = self._write("beta = 2\n")
        res = sf.replace_all_in_file(path=fp, old_text="alpha = 1",
                                     new_text="zeta9 = 9", confirm=True)
        self.assertEqual(res.get("status"), "error")


if __name__ == "__main__":
    unittest.main()
