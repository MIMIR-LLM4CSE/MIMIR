"""The checklist section of the system prompt and the recency sets.

The section carries the checklist only, in ``messages[0]``, never in last position.
"""

import os
import tempfile
import unittest

from mimir.client.context.execution_context import (
    RecencySet,
    recent_first,
    validate_execution_context,
)
from mimir.tests.support.context import build_execution_context
from mimir.client.prompt.system_prompt import (
    CHECKLIST_NOTE_HEAD, build_system_content, checklist_note,
)


class RecencySetTests(unittest.TestCase):
    def test_it_is_a_set(self) -> None:
        s = RecencySet(["b", "a"])
        self.assertIsInstance(s, set)
        self.assertIn("a", s)
        self.assertEqual(len(s), 2)

    def test_insertion_order_is_kept(self) -> None:
        s = RecencySet()
        for x in ["z", "a", "m"]:
            s.add(x)
        self.assertEqual(s.insertion_order(), ["z", "a", "m"])

    def test_re_adding_does_not_move_an_entry(self) -> None:
        s = RecencySet(["a", "b"])
        s.add("a")
        self.assertEqual(s.insertion_order(), ["a", "b"])

    def test_discard_removes_from_the_order(self) -> None:
        s = RecencySet(["a", "b", "c"])
        s.discard("b")
        s.discard("absent")  # must not raise
        self.assertEqual(s.insertion_order(), ["a", "c"])

    def test_in_place_difference_keeps_the_order_coherent(self) -> None:
        # CarryContext.update does `carry_reads -= dirty`.
        s = RecencySet(["a", "b", "c"])
        s -= {"b"}
        self.assertIsInstance(s, RecencySet)
        self.assertEqual(s.insertion_order(), ["a", "c"])

    def test_set_operators_degrade_to_a_plain_set(self) -> None:
        # `prior | current` in CarryContext.update: order is lost, nothing breaks.
        merged = RecencySet(["a"]) | {"b"}
        self.assertIsInstance(merged, set)
        self.assertEqual(merged, {"a", "b"})

    def test_recent_first_falls_back_to_sorted_for_a_plain_set(self) -> None:
        self.assertEqual(recent_first({"c", "a", "b"}), ["a", "b", "c"])
        self.assertEqual(recent_first(None), [])

    def test_recent_first_reverses_insertion_order(self) -> None:
        self.assertEqual(recent_first(RecencySet(["a", "b", "c"])), ["c", "b", "a"])

    def test_template_still_validates(self) -> None:
        ctx = build_execution_context()
        ctx.discovery.read_files.add("a.py")
        validate_execution_context(ctx)  # must not raise


class SkillsIndexSectionTests(unittest.TestCase):
    """The index the model chooses from — and what is kept off it.

    Only names and one-line descriptions: the bodies are 22 KB together and the
    largest is 13 KB, so carrying them would spend thousands of tokens per query to
    apply, at most, one of them.
    """

    INDEX = [("fix-bug", "repair a defect"), ("write-tests", "write tests")]

    def _prompt(self, *, connected: bool = True, index=None) -> str:
        return build_system_content(
            active_mode="agent",
            tool_owner={"load_skill": "mimir_api"} if connected else {},
            sensitive_tools=set(),
            skills_index=self.INDEX if index is None else index,
        )

    def test_it_lists_each_skill_with_its_one_line(self) -> None:
        out = self._prompt()
        self.assertIn("## Skills", out)
        self.assertIn("- fix-bug: repair a defect", out)
        self.assertIn("load_skill(name)", out)
        # Subordinate, never refused on a reload, and not loaded for a shared word.
        self.assertIn("SUBORDINATE", out)
        self.assertIn("loaded again", out)
        self.assertIn("`/name`", out)
        self.assertIn("needs none of them", out)

    def test_no_index_is_printed_when_the_tool_is_not_connected(self) -> None:
        """An index naming a tool that is not there is a phantom instruction.

        The mimir_api server can be switched off in the toggle panel, and a trimmed
        install may not ship it at all.
        """
        self.assertNotIn("## Skills", self._prompt(connected=False))

    def test_an_empty_index_renders_no_heading(self) -> None:
        self.assertNotIn("## Skills", self._prompt(index=[]))

    def test_the_index_sits_ahead_of_every_dynamic_block(self) -> None:
        """So a changing checklist never pushes it out of the cached prefix."""
        out = self._prompt()
        self.assertLess(out.index("## Skills"), out.index("Workspace root"))

    def test_rendering_is_byte_stable_across_calls(self) -> None:
        self.assertEqual(self._prompt(), self._prompt())


class ChecklistNoteTests(unittest.TestCase):
    """The checklist as it is said in the conversation: its three forms."""

    def _todo(self, body: str) -> str:
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "todo_list.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        self.addCleanup(os.rmdir, tmp)
        self.addCleanup(os.remove, path)
        return path

    def test_a_checklist_under_way_is_the_plan_of_record(self) -> None:
        out = checklist_note(self._todo("- [x] read the solver\n- [ ] add the binding\n"))
        self.assertTrue(out.startswith(CHECKLIST_NOTE_HEAD))
        self.assertIn("1 of 2 steps pending", out)
        self.assertIn("plan of record", out)
        self.assertIn("[ ] add the binding", out)

    def test_a_finished_checklist_is_no_plan_for_what_follows(self) -> None:
        out = checklist_note(self._todo("- [x] a\n- [x] b\n"))
        self.assertIn("Finished", out)
        self.assertNotIn("plan of record", out)

    def test_no_checklist_is_no_note(self) -> None:
        self.assertEqual(checklist_note(self._todo("no items\n")), "")
        self.assertEqual(checklist_note(""), "")

    def test_the_system_message_holds_no_checklist_state(self) -> None:
        out = build_system_content(active_mode="agent", tool_owner={}, sensitive_tools=set())
        self.assertIn(CHECKLIST_NOTE_HEAD, out)
        self.assertNotIn("pending", out)


if __name__ == "__main__":
    unittest.main()
