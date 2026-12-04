"""A session working in another tree than the workspace it was opened in: the switch a
tool's reply asks for, recorded with that session only, and what the prompt says of it."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from mimir.client.prompt import system_prompt
from mimir.client.query_engine.dispatch import execution
from mimir.client.query_engine.dispatch.admission import Call
from mimir.client.tools.capabilities import ToolCaps, WORK_ROOT_MOVES
from mimir.shared.paths import work_root


class SavedRootTests(unittest.TestCase):
    def setUp(self) -> None:
        self.copy = tempfile.mkdtemp()

    def test_a_session_finds_its_own_choice_and_no_other_does(self) -> None:
        work_root.save_work_root("s-one", self.copy, "/origin")
        self.assertEqual(work_root.saved_work_root("s-one"),
                         {"path": self.copy, "origin": "/origin"})
        self.assertIsNone(work_root.saved_work_root("s-two"))
        self.assertIsNone(work_root.saved_work_root(None))

    def test_coming_back_to_the_origin_drops_the_record(self) -> None:
        work_root.save_work_root("s-back", self.copy, "/origin")
        work_root.save_work_root("s-back", "/origin", "/origin")
        self.assertIsNone(work_root.saved_work_root("s-back"))

    def test_the_environment_names_the_tree_and_its_store(self) -> None:
        self.assertEqual(work_root.work_root_env("/c"), {
            "MCP_FILES_ROOT": "/c", "SEARCH_ROOT": "/c",
            "MIMIR_PROXY_BENCH_DIR": "/c/proxy_bench"})
        self.assertEqual(work_root.work_root_env("/c", "/p/proxy_bench")["MIMIR_PROXY_BENCH_DIR"],
                         "/p/proxy_bench")


class _Agent(SimpleNamespace):
    async def adopt_work_root(self, path: str) -> list[str]:
        self.adopted = path
        self.workspace_root = path
        return []


class SwitchTests(unittest.TestCase):
    def _run(self, caps: set[str], reply: dict) -> tuple[_Agent, str, SimpleNamespace]:
        agent = _Agent(workspace_root="/origin", adopted=None,
                       tool_caps={"cluster_workspace": ToolCaps("cluster_workspace", capabilities=frozenset(caps))})
        ctx = SimpleNamespace(bookkeeping=SimpleNamespace(workspace_root="/origin"))
        out = asyncio.run(execution._switch_work_root(
            agent, Call("cluster_workspace", {}, "c1"), json.dumps(reply), ctx))
        return agent, out, ctx

    def test_a_declared_reply_moves_the_session_and_says_where_it_works(self) -> None:
        copy = tempfile.mkdtemp()
        agent, out, ctx = self._run({WORK_ROOT_MOVES},
                                    {"status": "ok", work_root.WORK_ROOT_SWITCH: {"path": copy}})
        self.assertEqual(agent.adopted, copy)
        self.assertEqual(ctx.bookkeeping.workspace_root, copy)
        said = json.loads(out)
        self.assertEqual(said["work_root"], copy)
        self.assertNotIn(work_root.WORK_ROOT_SWITCH, said)

    def test_a_tool_that_does_not_declare_it_moves_nothing(self) -> None:
        agent, _, _ = self._run(set(), {work_root.WORK_ROOT_SWITCH: {"path": tempfile.mkdtemp()}})
        self.assertIsNone(agent.adopted)


class PromptTests(unittest.TestCase):
    def test_project_notes_are_read_when_there_and_cut_past_the_cap(self) -> None:
        root = tempfile.mkdtemp()
        self.assertEqual(system_prompt._project_notes_section(root), "")
        with open(os.path.join(root, "MIMIR.md"), "w") as fh:
            fh.write("Continue the tiling axis.\n" + "x" * 5000)
        notes = system_prompt._project_notes_section(root)
        self.assertIn("Continue the tiling axis.", notes)
        self.assertIn("read the rest in", notes)

    def test_a_session_in_a_copy_is_told_where_it_came_from(self) -> None:
        copy = tempfile.mkdtemp()
        work_root.save_work_root("s-prompt", copy, "/appli/orig")
        self.assertIn("copy of /appli/orig", system_prompt._work_copy_line("s-prompt"))
        self.assertEqual(system_prompt._work_copy_line("s-other"), "")


if __name__ == "__main__":
    unittest.main()
