"""An image a tool returns: a note in the result, the image shown to a model that sees."""
import base64
import os
import types
import unittest
from unittest import mock

import mcp.types as t

from mimir.client.protocol.tool_result import normalize_tool_content

_PNG = base64.b64encode(b"\x89PNG" + b"\0" * 3000).decode()


def _result(*blocks):
    return types.SimpleNamespace(content=list(blocks))


class NormalizeTests(unittest.TestCase):
    def test_an_image_leaves_a_note_never_its_base64(self) -> None:
        images: list[dict] = []
        text = normalize_tool_content(_result(
            t.TextContent(type="text", text="plotted"),
            t.ImageContent(type="image", data=_PNG, mimeType="image/png")), images)
        self.assertNotIn(_PNG[:40], text)
        self.assertIn("an image the tool returned (image/png", text)
        self.assertEqual(images, [{"media_type": "image/png", "data": _PNG}])

    def test_an_image_too_large_is_left_out(self) -> None:
        from mimir.client.protocol import tool_result
        images: list[dict] = []
        with mock.patch.object(tool_result, "IMAGE_MAX_BYTES", 100):
            text = normalize_tool_content(_result(t.ImageContent(type="image", data=_PNG,
                                                                 mimeType="image/png")), images)
        self.assertEqual(images, [])
        self.assertIn("not shown", text)


class AttachTests(unittest.TestCase):
    def _attach(self, backend: str, sees: str = "") -> dict:
        from mimir.client.query_engine.dispatch import _with_images
        msg = {"role": "tool", "tool_call_id": "c1",
               "content": "[an image the tool returned (image/png, 2 kB)]"}
        with mock.patch.dict(os.environ, {"MIMIR_SEES_IMAGES": sees}):
            return _with_images(msg, [{"media_type": "image/png", "data": _PNG}],
                                types.SimpleNamespace(backend=backend))

    def test_claude_is_shown_the_image_and_another_model_told_it_was_not(self) -> None:
        self.assertEqual(self._attach("anthropic")["images"][0]["data"], _PNG)
        hidden = self._attach("vllm")
        self.assertNotIn("images", hidden)
        self.assertIn("not shown: this model is not given images", hidden["content"])
        self.assertIn("images", self._attach("vllm", sees="1"))


class BackendShapeTests(unittest.TestCase):
    _HISTORY = [
        {"role": "user", "content": "plot it"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "plot", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "[an image]",
         "images": [{"media_type": "image/png", "data": _PNG}]},
        {"role": "user", "content": "and now?"},
    ]

    def test_claude_reads_it_inside_the_tool_result(self) -> None:
        from mimir.client.llm.anthropic_backend import AnthropicBackend
        _system, conv = AnthropicBackend()._prepare([dict(m) for m in self._HISTORY])
        result = conv[2]["content"][0]
        self.assertEqual(result["type"], "tool_result")
        self.assertEqual(result["content"][1]["source"]["data"], _PNG)

    def test_an_openai_server_reads_it_in_the_user_turn_after(self) -> None:
        from mimir.client.llm.openai_compat import _prepare_messages_for_openai
        out = _prepare_messages_for_openai([dict(m) for m in self._HISTORY])
        self.assertNotIn("images", out[2])
        parts = out[3]["content"]
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(parts[-1], {"type": "text", "text": "and now?"})

    def test_an_image_is_counted_as_a_picture_not_as_its_base64(self) -> None:
        from mimir.client.protocol.messages import IMAGE_TOKEN_ESTIMATE, message_wire_form
        wire = message_wire_form(self._HISTORY[2])
        self.assertNotIn(_PNG[:40], wire)
        self.assertGreater(len(wire), IMAGE_TOKEN_ESTIMATE * 4)
