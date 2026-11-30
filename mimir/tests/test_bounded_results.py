"""What a tool result may put into the conversation, and how the backend sets guidance."""
import json
import unittest
from unittest import mock

from mimir.shared.diff_text import DIFF_LINE_MAX_CHARS, DIFF_MAX_CHARS, bound_diff


class BoundedDiffTests(unittest.TestCase):
    def test_a_data_file_on_one_line_makes_a_short_diff(self) -> None:
        from mimir.servers.workspace.text_edits import unified_diff
        blob = json.dumps({"values": list(range(60_000))})   # ~400 kB on one line
        diff = unified_diff(["{}\n"], [blob + "\n"], "data.json")
        self.assertLess(len(diff), 2 * DIFF_LINE_MAX_CHARS)
        self.assertIn("more characters on this line", diff)

    def test_a_long_diff_is_held_to_its_size(self) -> None:
        text = "".join(f"+line {i}\n" for i in range(20_000))
        bounded = bound_diff(text)
        self.assertLessEqual(len(bounded), DIFF_MAX_CHARS + 100)
        self.assertIn("more diff lines", bounded)
        self.assertEqual(bound_diff("+a\n-b\n"), "+a\n-b\n")

    def test_a_result_is_one_line_of_json(self) -> None:
        from mimir.client.protocol.tool_result import normalize_tool_content, parse_tool_payload
        import types
        block = types.SimpleNamespace(text=json.dumps({"status": "ok", "a": [1, 2]}, indent=2))
        out = normalize_tool_content(types.SimpleNamespace(content=[block]))
        self.assertNotIn("\n", out)
        self.assertEqual(parse_tool_payload(out)["a"], [1, 2])


class EnforcementTests(unittest.TestCase):
    def test_the_claude_api_gets_no_guidance_nudges_under_any_name(self) -> None:
        from mimir.client.config.models import enforcement_level
        self.assertEqual(enforcement_level("my-company-alias", "anthropic"), "off")
        with mock.patch("mimir.client.config.models.LLM_BACKEND", "vllm"):
            self.assertEqual(enforcement_level("my-company-alias"), "light")
