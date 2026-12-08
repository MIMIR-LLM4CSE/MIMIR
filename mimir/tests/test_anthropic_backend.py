"""Tests for the Anthropic backend's request-shaping helpers (no network)."""

import os
import unittest

import logging
import types
from unittest.mock import patch

import mimir.client.llm.anthropic_backend as anthropic_backend
from mimir.client.llm.base import log_cache_hits

from mimir.client.llm.anthropic_backend import (
    AnthropicBackend,
    _cache_counts,
    _mark_last_block_cacheable,
    _tools_to_anthropic,
)


class ToolConversionTests(unittest.TestCase):
    def test_ollama_function_to_claude_input_schema(self) -> None:
        tools = [{
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }]
        out = _tools_to_anthropic(tools)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "read_file")
        self.assertEqual(out[0]["description"], "Read a file")
        self.assertIn("input_schema", out[0])
        self.assertEqual(out[0]["input_schema"]["properties"]["path"]["type"], "string")

    def test_malformed_tools_are_skipped(self) -> None:
        self.assertEqual(_tools_to_anthropic([{"type": "function"}, {}, {"function": {}}]), [])


class MessagePrepareTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = AnthropicBackend()

    def test_system_is_extracted_and_concatenated(self) -> None:
        system, conv = self.backend._prepare([
            {"role": "system", "content": "You are MIMIR."},
            {"role": "system", "content": "Be terse."},
            {"role": "user", "content": "hi"},
        ])
        self.assertEqual(system, "You are MIMIR.\n\nBe terse.")
        self.assertEqual(conv, [{"role": "user", "content": [{"type": "text", "text": "hi"}]}])

    def test_assistant_tool_calls_become_tool_use_blocks(self) -> None:
        _, conv = self.backend._prepare([
            {"role": "user", "content": "read x"},
            {
                "role": "assistant",
                "content": "sure",
                "tool_calls": [
                    {"id": "toolu_1", "function": {"name": "read_file", "arguments": {"path": "x"}}}
                ],
            },
        ])
        assistant = conv[1]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["content"][0], {"type": "text", "text": "sure"})
        tu = assistant["content"][1]
        self.assertEqual(tu["type"], "tool_use")
        self.assertEqual(tu["id"], "toolu_1")
        self.assertEqual(tu["name"], "read_file")
        self.assertEqual(tu["input"], {"path": "x"})

    def test_consecutive_tool_results_merge_into_one_user_turn(self) -> None:
        _, conv = self.backend._prepare([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "toolu_1", "function": {"name": "a", "arguments": {}}},
                {"id": "toolu_2", "function": {"name": "b", "arguments": {}}},
            ]},
            {"role": "tool", "tool_call_id": "toolu_1", "content": "res1"},
            {"role": "tool", "tool_call_id": "toolu_2", "content": "res2"},
        ])
        # assistant turn, then a single user turn with two tool_result blocks
        self.assertEqual(conv[0]["role"], "assistant")
        self.assertEqual(conv[1]["role"], "user")
        blocks = conv[1]["content"]
        self.assertEqual([b["type"] for b in blocks], ["tool_result", "tool_result"])
        self.assertEqual(blocks[0]["tool_use_id"], "toolu_1")
        self.assertEqual(blocks[1]["content"], "res2")

    def test_non_string_tool_result_is_json_encoded(self) -> None:
        _, conv = self.backend._prepare([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "toolu_1", "function": {"name": "a", "arguments": {}}}]},
            {"role": "tool", "tool_call_id": "toolu_1", "content": {"status": "ok"}},
        ])
        self.assertEqual(conv[1]["content"][0]["content"], '{"status": "ok"}')

    def test_cached_raw_blocks_replace_reconstructed_assistant_turn(self) -> None:
        # Simulate a prior response cached by tool-call id: its raw blocks (with a
        # signed thinking block) must be spliced back verbatim on replay.
        raw = ["<thinking-block>", "<tool_use-block>"]
        self.backend._raw_assistant_blocks[("toolu_9",)] = raw
        _, conv = self.backend._prepare([
            {"role": "assistant", "content": "flattened text", "tool_calls": [
                {"id": "toolu_9", "function": {"name": "a", "arguments": {}}}]},
        ])
        self.assertEqual(conv[0], {"role": "assistant", "content": raw})

    def test_replay_carries_what_the_budget_cut(self) -> None:
        # The signed thinking goes back untouched; the text and the input the history
        # has since elided go back elided, as the budget counted them.
        from types import SimpleNamespace as NS
        thinking = NS(type="thinking", thinking="t", signature="sig")
        raw = [thinking, NS(type="text", text="long prose"),
               NS(type="tool_use", id="toolu_7", name="w", input={"content": "x" * 50})]
        self.backend._raw_assistant_blocks[("toolu_7",)] = raw
        msg = {"role": "assistant", "content": "cut", "tool_calls": [
            {"id": "toolu_7", "function": {"name": "w", "arguments": {"content": "[elided]"}}}]}
        _, conv = self.backend._prepare([msg])
        blocks = conv[0]["content"]
        self.assertIs(blocks[0], thinking)
        self.assertEqual(blocks[1], {"type": "text", "text": "cut"})
        self.assertEqual(blocks[2]["input"], {"content": "[elided]"})
        # Untouched, every block is the one the API returned.
        msg = {"role": "assistant", "content": "long prose", "tool_calls": [
            {"id": "toolu_7", "function": {"name": "w", "arguments": {"content": "x" * 50}}}]}
        _, conv = self.backend._prepare([msg])
        self.assertEqual(conv[0]["content"], raw)


class CacheBreakpointTests(unittest.TestCase):
    def test_last_dict_block_gets_cache_control(self) -> None:
        conv = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
        _mark_last_block_cacheable(conv)
        self.assertEqual(
            conv[-1]["content"][-1]["cache_control"], {"type": "ephemeral"})

    def test_only_last_block_is_marked(self) -> None:
        conv = [{"role": "user", "content": [
            {"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}]
        _mark_last_block_cacheable(conv)
        self.assertNotIn("cache_control", conv[-1]["content"][0])
        self.assertIn("cache_control", conv[-1]["content"][1])

    def test_raw_sdk_block_is_not_mutated(self) -> None:
        # Replayed assistant turns hold non-dict SDK objects — must be left alone.
        conv = [{"role": "assistant", "content": ["<raw-sdk-block>"]}]
        _mark_last_block_cacheable(conv)  # no exception, no mutation
        self.assertEqual(conv[-1]["content"], ["<raw-sdk-block>"])

    def test_empty_conversation_is_safe(self) -> None:
        _mark_last_block_cacheable([])  # must not raise


def _report(final):
    log_cache_hits(anthropic_backend.logger, "anthropic cache", getattr(final, "usage", None),
                   _cache_counts)


class CacheUsageLogTests(unittest.TestCase):
    @staticmethod
    def _msg(**usage):
        return types.SimpleNamespace(usage=types.SimpleNamespace(**usage))

    def test_logs_hit_rate_from_usage(self) -> None:
        msg = self._msg(cache_read_input_tokens=90, cache_creation_input_tokens=0,
                        input_tokens=10, output_tokens=5)
        with self.assertLogs(
            "mimir.client.llm.anthropic_backend", level="INFO"
        ) as cm:
            _report(msg)
        line = "\n".join(cm.output)
        self.assertIn("hit_rate=0.90", line)
        self.assertIn("cached=90", line)

    def test_no_log_when_prompt_total_zero(self) -> None:
        # An empty usage block must not emit a divide-by-zero or a bogus line.
        logger = logging.getLogger(
            "mimir.client.llm.anthropic_backend")
        with self.assertRaises(AssertionError):
            with self.assertLogs(logger, level="INFO"):
                _report(self._msg(
                    cache_read_input_tokens=0, cache_creation_input_tokens=0,
                    input_tokens=0, output_tokens=0))

    def test_missing_usage_is_safe(self) -> None:
        _report(types.SimpleNamespace())  # must not raise


class StopReasonTests(unittest.TestCase):
    """Both paths converge on the same ``final`` message, so one read covers both."""

    @staticmethod
    def _final(stop_reason, text="hi"):
        return types.SimpleNamespace(
            stop_reason=stop_reason,
            content=[types.SimpleNamespace(type="text", text=text)],
            usage=None,
        )

    def _run(self, final, streaming=False):
        backend = anthropic_backend.AnthropicBackend()
        created = types.SimpleNamespace(
            messages=types.SimpleNamespace(create=lambda **kw: final))
        backend._get_client = lambda: created
        backend._build_kwargs = lambda *a, **k: {}
        backend._cache_blocks = lambda raw: None
        with patch.object(anthropic_backend, "log_cache_hits", lambda *a: None):
            return backend.chat("m", [{"role": "user", "content": "q"}], [], False,
                                streaming, {}, token_callback=lambda t: None)

    def test_max_tokens_becomes_length(self) -> None:
        out = self._run(self._final("max_tokens", "cut off"))
        self.assertEqual(out["finish_reason"], "length")
        self.assertEqual(out["content"], "cut off")

    def test_end_turn_becomes_stop(self) -> None:
        self.assertEqual(self._run(self._final("end_turn"))["finish_reason"], "stop")

    def test_tool_use_becomes_tool_calls(self) -> None:
        self.assertEqual(self._run(self._final("tool_use"))["finish_reason"], "tool_calls")

    def test_no_stop_reason_adds_no_key(self) -> None:
        self.assertNotIn("finish_reason", self._run(self._final(None)))


if __name__ == "__main__":
    unittest.main()


class ThinkingOffTests(unittest.TestCase):
    """A call asked without thinking runs without it, the way each model takes it."""

    def _kwargs(self, model: str, effort: str = "max") -> dict:
        from unittest import mock
        from mimir.client.llm.anthropic_backend import AnthropicBackend
        with mock.patch.dict(os.environ, {"MIMIR_ANTHROPIC_EFFORT": effort}):
            return AnthropicBackend()._build_kwargs(
                model, [{"role": "user", "content": "hi"}], [], False, {})

    def test_each_model_is_asked_its_own_way(self) -> None:
        opus55 = self._kwargs("claude-opus-5-5")
        self.assertNotIn("thinking", opus55)            # disabled is refused there
        self.assertEqual(opus55["output_config"], {"effort": "low"})
        sonnet55 = self._kwargs("claude-sonnet-5-5")
        self.assertEqual(sonnet55["thinking"], {"type": "between_tools"})
        self.assertEqual(sonnet55["output_config"], {"effort": "high"})
        haiku55 = self._kwargs("claude-haiku-5-5")
        self.assertEqual(haiku55["thinking"], {"type": "disabled"})
        self.assertEqual(haiku55["output_config"], {"effort": "high"})
        self.assertEqual(self._kwargs("claude-fable-5-2")["output_config"], {"effort": "low"})
        # A model that does not think unless asked is sent nothing, as before.
        older = self._kwargs("claude-opus-4-8", effort="medium")
        self.assertNotIn("thinking", older)
        self.assertEqual(older["output_config"], {"effort": "medium"})

    def test_a_call_with_thinking_keeps_the_effort_set(self) -> None:
        from unittest import mock
        from mimir.client.llm.anthropic_backend import AnthropicBackend
        with mock.patch.dict(os.environ, {"MIMIR_ANTHROPIC_EFFORT": "xhigh"}):
            kw = AnthropicBackend()._build_kwargs(
                "claude-sonnet-5-5", [{"role": "user", "content": "hi"}], [], True, {})
        self.assertEqual(kw["thinking"]["type"], "adaptive")
        self.assertEqual(kw["output_config"], {"effort": "xhigh"})


class MissingSdkTests(unittest.TestCase):
    def test_a_missing_sdk_names_its_extra_and_is_not_retried(self) -> None:
        import sys
        from mimir.client.query_engine.streaming import _is_retryable
        with patch.dict(sys.modules, {"anthropic": None}), self.assertRaises(ImportError) as caught:
            AnthropicBackend()._get_client()
        self.assertIn("mimir-agent[anthropic]", str(caught.exception))
        self.assertFalse(_is_retryable(caught.exception))
