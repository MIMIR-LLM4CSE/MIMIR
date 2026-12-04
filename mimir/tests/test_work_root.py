"""The tree a sub-agent's servers work in, and the project notes a session reads at start."""
from __future__ import annotations

import os
import tempfile
import unittest

from mimir.client.prompt import system_prompt
from mimir.shared.paths import work_root


class WorkRootEnvTests(unittest.TestCase):
    def test_the_environment_names_the_tree_and_its_store(self) -> None:
        self.assertEqual(work_root.work_root_env("/c"), {
            "MCP_FILES_ROOT": "/c", "SEARCH_ROOT": "/c",
            "MIMIR_PROXY_BENCH_DIR": "/c/proxy_bench"})
        self.assertEqual(work_root.work_root_env("/c", "/p/proxy_bench")["MIMIR_PROXY_BENCH_DIR"],
                         "/p/proxy_bench")


class PromptTests(unittest.TestCase):
    def test_project_notes_are_read_when_there_and_cut_past_the_cap(self) -> None:
        root = tempfile.mkdtemp()
        self.assertEqual(system_prompt._project_notes_section(root), "")
        with open(os.path.join(root, "MIMIR.md"), "w") as fh:
            fh.write("Continue the tiling axis.\n" + "x" * 5000)
        notes = system_prompt._project_notes_section(root)
        self.assertIn("Continue the tiling axis.", notes)
        self.assertIn("read the rest in", notes)


if __name__ == "__main__":
    unittest.main()
