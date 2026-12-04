"""The Anthropic (Claude API) backend, selected by ``LLM_BACKEND=anthropic`` (or ``claude``).

Translates the internal history: system messages to ``system``, tool calls to
``tool_use``, tool messages to ``tool_result`` blocks in a user turn. Signed thinking
blocks are cached by tool-call id and spliced back into the turns that carried them.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from .base import ChatTurn, LLMBackend, client_timeout, env_positive_int, tools_fingerprint
from ...shared.tls import ca_bundle, ssl_context
from .claude_models import thinking_off

logger = logging.getLogger(__name__)

# Cap on the raw-block replay cache. A session won't produce this many assistant
# turns; evicting the oldest entries can only affect very old tool-use turns whose
# thinking blocks the API no longer strictly requires.
_RAW_BLOCK_CACHE_CAP = 4096

# Fallback context windows by model-name substring, used only when the Models API
# lookup fails (older SDK, network blip). Current Claude models are 1M except Haiku.
_FALLBACK_WINDOWS: tuple[tuple[str, int], ...] = (
    ("haiku", 200_000),
    ("opus", 1_000_000),
    ("sonnet", 1_000_000),
    ("fable", 1_000_000),
    ("mythos", 1_000_000),
)


def _get_config() -> dict:
    """Client kwargs from the environment (``ANTHROPIC_*``); the HTTP proxy is respected."""
    kwargs: dict = {}
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        kwargs["api_key"] = key
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
    if base_url:
        kwargs["base_url"] = base_url
    return kwargs


def _default_max_tokens() -> int:
    return env_positive_int("MIMIR_ANTHROPIC_MAX_TOKENS") or 16_000


def _effort() -> str | None:
    """Reasoning/output effort (low|medium|high|xhigh|max). Default high.

    ``MIMIR_ANTHROPIC_EFFORT=none`` omits ``output_config`` entirely — an escape
    hatch for older models that predate the effort parameter.
    """
    level = os.environ.get("MIMIR_ANTHROPIC_EFFORT", "high").strip().lower()
    if level == "none":
        return None
    return level if level in ("low", "medium", "high", "xhigh", "max") else "high"


def _thinking_enabled(flag: bool) -> bool:
    """Whether to send adaptive thinking. Env can force-disable it.

    ``MIMIR_ANTHROPIC_THINKING=off`` disables thinking regardless of the caller's
    request — an escape hatch for older models that reject ``{type: "adaptive"}``.
    """
    if os.environ.get("MIMIR_ANTHROPIC_THINKING", "").strip().lower() in ("off", "0", "false"):
        return False
    return bool(flag)


def _tools_to_anthropic(tools: list[dict]) -> list[dict]:
    """Convert Ollama function-calling tool defs to Claude tool defs.

    Ollama: ``{"type": "function", "function": {"name", "description", "parameters"}}``
    Claude: ``{"name", "description", "input_schema"}``
    """
    out: list[dict] = []
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) else None
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        if not name:
            continue
        out.append({
            "name": name,
            "description": fn.get("description") or "",
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def _replayed(raw: list, text: Any, tool_calls: list[dict]) -> list:
    """A response's raw blocks, holding the text and tool inputs the history holds now.

    The raw blocks carry the signed thinking a tool-use turn must replay unchanged; the
    text and the inputs beside it are what the budget may have cut since, and what it
    counted as cut. Blocks the history did not change go back as they came.
    """
    raw_text = "".join(getattr(b, "text", "") or "" for b in raw
                       if getattr(b, "type", None) == "text")
    text_changed = isinstance(text, str) and text != raw_text
    inputs = {}
    for tc in tool_calls:
        fn = tc.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("arguments"), dict):
            inputs[tc.get("id")] = fn["arguments"]
    out: list = []
    text_put = False
    for block in raw:
        kind = getattr(block, "type", None)
        if kind == "text" and text_changed:
            if not text_put and text.strip():
                out.append({"type": "text", "text": text})
            text_put = True
            continue
        if kind == "tool_use":
            args = inputs.get(getattr(block, "id", None))
            if args is not None and args != getattr(block, "input", None):
                out.append({"type": "tool_use", "id": block.id, "name": block.name,
                            "input": args})
                continue
        out.append(block)
    return out


def _mark_last_block_cacheable(conv: list[dict]) -> None:
    """Add a cache breakpoint to the last content block of the last turn.

    No-op unless the last block is a plain dict we constructed (text / tool_result);
    replayed assistant turns hold raw SDK block objects we must not mutate. Anthropic
    allows 4 breakpoints per request — this is the 2nd (system is the 1st).
    """
    if not conv:
        return
    content = conv[-1].get("content")
    if not isinstance(content, list) or not content:
        return
    last = content[-1]
    if isinstance(last, dict):
        last["cache_control"] = {"type": "ephemeral"}


def _log_cache_usage(final: Any, tools: list[dict] | None = None) -> None:
    """Log prompt-cache hits from a response's ``usage`` (best-effort).

    Zero reads across repeated steps means something invalidates the prefix.
    """
    if not logger.isEnabledFor(logging.INFO):
        return
    usage = getattr(final, "usage", None)
    if usage is None:
        return
    read = getattr(usage, "cache_read_input_tokens", 0) or 0
    created = getattr(usage, "cache_creation_input_tokens", 0) or 0
    fresh = getattr(usage, "input_tokens", 0) or 0
    prompt_total = read + created + fresh
    if prompt_total <= 0:
        return
    hit_rate = read / prompt_total
    logger.info(
        "anthropic cache: read=%d created=%d fresh=%d prompt_total=%d hit_rate=%.2f "
        "output=%d tools=%s",
        read, created, fresh, prompt_total, hit_rate,
        getattr(usage, "output_tokens", 0) or 0, tools_fingerprint(tools),
    )


class AnthropicBackend(LLMBackend):
    def __init__(self) -> None:
        super().__init__()
        self._client: Any = None
        # tool-call-id signature -> raw response content blocks (with signed
        # thinking), so assistant tool-use turns replay faithfully. See module docs.
        self._raw_assistant_blocks: dict[tuple, list] = {}

    # ── client ───────────────────────────────────────────────────────────────

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic
            extra: dict = {}
            if ca_bundle():
                # The SDK trusts SSL_CERT_FILE by itself, not the site's named bundle.
                extra["http_client"] = anthropic.DefaultHttpxClient(verify=ssl_context())
            self._client = anthropic.Anthropic(
                **_get_config(), **extra, max_retries=0, timeout=client_timeout(anthropic))
        return self._client

    # ── context window ─────────────────────────────────────────────────────────

    def _fetch_context_window(self, model: str) -> int | None:
        pinned = env_positive_int("MIMIR_ANTHROPIC_MAX_INPUT_TOKENS")
        if pinned:
            return pinned
        try:
            info = self._get_client().models.retrieve(model)
            win = getattr(info, "max_input_tokens", None)
            if isinstance(win, int) and win > 0:
                return win
        except Exception:
            logger.debug("_fetch_context_window: a best-effort step failed and was skipped", exc_info=True)
        low = model.lower()
        for needle, win in _FALLBACK_WINDOWS:
            if needle in low:
                return win
        return None

    # ── token counting ──────────────────────────────────────────────────────────

    def _tokenize_text(self, model: str, text: str) -> int:
        """Exact token count via the Claude count_tokens endpoint.

        Any failure propagates to LLMBackend.count_text_tokens, which falls back to
        the chars-per-token heuristic, so a network blip never breaks a budget check.
        """
        resp = self._get_client().messages.count_tokens(
            model=model,
            messages=[{"role": "user", "content": text}],
        )
        count = getattr(resp, "input_tokens", None)
        if isinstance(count, int):
            return count
        raise ValueError("unexpected count_tokens response shape")

    # ── message conversion ──────────────────────────────────────────────────────

    @staticmethod
    def _tc_key(tool_calls: list) -> tuple:
        ids = [tc.get("id") for tc in tool_calls if isinstance(tc, dict) and tc.get("id")]
        return tuple(ids)

    def _prepare(self, messages: list[dict]) -> tuple[str, list[dict]]:
        """Split internal history into ``(system_prompt, anthropic_messages)``.

        Consecutive tool messages merge into one user turn of results; tool-use turns are
        replayed from the raw-block cache when possible. ``LLMBackend.chat`` has already
        repaired the pairing and merged adjacent user turns.
        """

        system_parts: list[str] = []
        out: list[dict] = []

        def _flush_tool_run(run: list[dict]) -> None:
            if run:
                out.append({"role": "user", "content": run})

        pending_tool_results: list[dict] = []

        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")

            if role == "tool":
                content = msg.get("content")
                if not isinstance(content, str):
                    try:
                        content = json.dumps(content)
                    except (TypeError, ValueError):
                        content = str(content)
                images = msg.get("images") or []
                pending_tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id") or "",
                    # The images the result returned are shown with it.
                    "content": [{"type": "text", "text": content or ""},
                                *({"type": "image", "source": {"type": "base64",
                                                               "media_type": i["media_type"],
                                                               "data": i["data"]}}
                                  for i in images)] if images else (content or ""),
                })
                continue

            # Any non-tool message closes an open run of tool results.
            _flush_tool_run(pending_tool_results)
            pending_tool_results = []

            if role == "system":
                text = msg.get("content")
                if isinstance(text, str) and text.strip():
                    system_parts.append(text)
                continue

            if role == "assistant":
                tool_calls = [tc for tc in (msg.get("tool_calls") or []) if isinstance(tc, dict)]
                cached = self._raw_assistant_blocks.get(self._tc_key(tool_calls)) if tool_calls else None
                if cached is not None:
                    out.append({"role": "assistant",
                                "content": _replayed(cached, msg.get("content"), tool_calls)})
                    continue
                blocks: list[dict] = []
                text = msg.get("content")
                if isinstance(text, str) and text.strip():
                    blocks.append({"type": "text", "text": text})
                for tc in tool_calls:
                    fn = found if isinstance(found := tc.get("function"), dict) else {}
                    call_id = tc.get("id")
                    if not call_id:
                        continue
                    args = fn.get("arguments")
                    if not isinstance(args, dict):
                        args = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": call_id,
                        "name": fn.get("name", ""),
                        "input": args,
                    })
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
                continue

            # user (and any unknown role) -> plain user text
            text = msg.get("content")
            if isinstance(text, str) and text != "":
                out.append({"role": "user", "content": [{"type": "text", "text": text}]})

        _flush_tool_run(pending_tool_results)
        return "\n\n".join(system_parts), out

    def _cache_blocks(self, raw_content: list) -> None:
        """Cache a response's raw content blocks keyed by its tool-use ids."""
        ids = tuple(
            getattr(b, "id", None)
            for b in raw_content
            if getattr(b, "type", None) == "tool_use" and getattr(b, "id", None)
        )
        if not ids:
            return
        if len(self._raw_assistant_blocks) >= _RAW_BLOCK_CACHE_CAP:
            self._raw_assistant_blocks.clear()
        self._raw_assistant_blocks[ids] = raw_content

    # ── request shaping ─────────────────────────────────────────────────────────

    def _build_kwargs(
        self, model: str, messages: list[dict], tools: list[dict],
        thinking: bool, options: dict,
    ) -> dict:
        system, conv = self._prepare(messages)
        max_tokens = options.get("max_tokens") or options.get("num_predict") or _default_max_tokens()
        kwargs: dict = {
            "model": model,
            "max_tokens": max(1, int(max_tokens)),
            "messages": conv,
        }
        if system:
            # Cache the stable prefix (tools + system render before messages).
            kwargs["system"] = [{
                "type": "text",
                "text": system,
                "cache_control": {"type": "ephemeral"},
            }]
        # Incremental multi-turn caching: a second breakpoint on the last content
        # block lets each agent-loop step read the prior turn's conversation prefix
        # from cache instead of re-processing the whole growing history. Only applied
        # to a dict block we built here (replayed assistant turns are raw SDK objects,
        # and are never last anyway — a tool_result/user turn always follows them).
        _mark_last_block_cacheable(conv)
        anth_tools = _tools_to_anthropic(tools)
        if anth_tools:
            kwargs["tools"] = anth_tools
        effort = _effort()
        if _thinking_enabled(thinking):
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
        else:
            # Left out, the field leaves most current models thinking at every step.
            off, effort = thinking_off(model, effort)
            if off is not None:
                kwargs["thinking"] = off
        if effort is not None:
            kwargs["output_config"] = {"effort": effort}
        return kwargs

    # ── chat ────────────────────────────────────────────────────────────────────

    @staticmethod
    def _prompt_tokens(final: Any) -> int:
        """The server's reported prompt size, for the overhead calibration.

        The prompt total is split three ways here — a cached read, a cache write and
        the uncached remainder — and only their sum is comparable to what the bar
        counts, so it is summed before being handed over.
        """
        usage = getattr(final, "usage", None)
        if usage is None:
            return 0
        return ((getattr(usage, "cache_read_input_tokens", 0) or 0)
                + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
                + (getattr(usage, "input_tokens", 0) or 0))

    def _complete(self, model: str, messages: list[dict], tools: list[dict],
                  thinking: bool, streaming: bool, options: dict, turn: ChatTurn) -> None:
        client = self._get_client()
        create_kwargs = self._build_kwargs(model, messages, tools, thinking, options)

        if streaming:
            with client.messages.stream(**create_kwargs) as stream, turn.closed_on_stop(stream):
                for event in stream:
                    turn.check_cancelled()
                    if getattr(event, "type", None) != "content_block_delta":
                        continue
                    delta = getattr(event, "delta", None)
                    dtype = getattr(delta, "type", None)
                    if dtype == "text_delta":
                        turn.text(getattr(delta, "text", "") or "")
                    elif dtype == "thinking_delta":
                        turn.reasoning(getattr(delta, "thinking", "") or "")
                final = stream.get_final_message()
        else:
            final = client.messages.create(**create_kwargs)

        # Both paths converge on `final`. Streaming already routed text and thinking
        # through the deltas, so only the tool calls are read here; without streaming
        # there were no deltas, and everything is.
        for block in getattr(final, "content", []) or []:
            btype = getattr(block, "type", None)
            if btype == "tool_use":
                turn.tool_calls.append({
                    "id": getattr(block, "id", "") or "",
                    "function": {
                        "name": getattr(block, "name", "") or "",
                        "arguments": getattr(block, "input", {}) or {},
                    },
                })
            elif not streaming and btype == "text":
                turn.text(getattr(block, "text", "") or "")
            elif not streaming and btype == "thinking":
                turn.reasoning(getattr(block, "thinking", "") or "")

        self._cache_blocks(getattr(final, "content", []) or [])
        _log_cache_usage(final, tools)
        # "max_tokens" is the stop reason that matters: a turn cut off mid-sentence,
        # which without it looks exactly like a model that chose to stop.
        turn.stopped(getattr(final, "stop_reason", None))
        turn.prompt_tokens = self._prompt_tokens(final)
        usage = getattr(final, "usage", None)
        if usage is not None:
            turn.completion_tokens = getattr(usage, "output_tokens", 0) or 0
            turn.cached_tokens = getattr(usage, "cache_read_input_tokens", 0) or 0
