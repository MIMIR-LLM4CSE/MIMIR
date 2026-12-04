"""Abstract LLM backend interface."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
import threading
import contextlib
import contextvars
from collections import OrderedDict
import email.utils
import time
from abc import ABC
from typing import Any, Callable, Iterator

from ..config.limits import (
    CHARS_PER_TOKEN,
    LLM_CONNECT_TIMEOUT_SECS,
    LLM_READ_TIMEOUT_SECS,
    LLM_RETRY_AFTER_MAX_SECS,
)
from ..protocol.messages import (
    merge_consecutive_user_messages,
    message_wire_form,
    reconcile_tool_pairs,
    tools_wire_form,
)
from . import token_calibration
from .tag_parser import ThinkTagParser

logger = logging.getLogger(__name__)

class PromptTooLongError(ValueError):
    """The prompt does not fit the model's window, as the provider counted it.

    A ``ValueError``, and a type of its own so the retry loop can tell the one failure
    that re-sending cannot fix from a flaky connection: it is not retried.
    """


# Statuses worth sending the same request again for: a timeout, a conflict, a rate limit,
# and any server-side failure (Anthropic's 529 "overloaded" among them).
_RETRYABLE_STATUSES = frozenset({408, 409, 429})

# Words a provider uses when the prompt does not fit its window; matched on the error's
# text since no provider gives that refusal a type of its own.
_OVERFLOW_MARKERS = (
    "prompt is too long",
    "context window",
    "context length",
    "maximum context",
    "too many tokens",
    "reduce the length of the messages",
    "input is too long",
)


def error_status(exc: BaseException) -> int | None:
    """The HTTP status a provider's error carries, or None (a connection failure, a bug)."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable_status(status: int) -> bool:
    """Whether a provider answering *status* may answer differently to the same request."""
    return status in _RETRYABLE_STATUSES or status >= 500


def retry_after_secs(exc: BaseException) -> float | None:
    """How long the provider asked to be left alone (``retry-after-ms`` or ``retry-after``).

    Capped at ``LLM_RETRY_AFTER_MAX_SECS``; None when the error names no wait.
    """
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if not headers:
        return None
    wait: float | None = None
    try:
        raw_ms = headers.get("retry-after-ms")
        if raw_ms is not None:
            wait = float(raw_ms) / 1000.0
        else:
            raw = headers.get("retry-after")
            if raw is not None:
                try:
                    wait = float(raw)
                except ValueError:
                    when = email.utils.parsedate_to_datetime(raw)
                    wait = when.timestamp() - time.time()
    except (TypeError, ValueError, OverflowError):
        return None
    if wait is None:
        return None
    return min(max(wait, 0.0), LLM_RETRY_AFTER_MAX_SECS)


def is_context_overflow(exc: BaseException) -> bool:
    """Whether *exc* says the prompt is larger than the model's window."""
    if isinstance(exc, PromptTooLongError):
        return True
    status = error_status(exc)
    if status is not None and status not in (400, 413):
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _OVERFLOW_MARKERS)


def client_timeout(sdk: Any) -> Any:
    """The timeouts a provider's client is built with, in the SDK's own ``Timeout`` type.

    Each SDK re-exports the type of the HTTP library it is built on, so the value fits
    whichever library that is. A connection is given up quickly (the retry loop tries
    again); an answer, which streams for minutes, is not.
    """
    return sdk.Timeout(LLM_READ_TIMEOUT_SECS, connect=LLM_CONNECT_TIMEOUT_SECS)


# What a model call reports of itself, beside the message: taken off before the message
# enters history (``streaming.process_response``).
CALL_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "cached_tokens")

# Why the current model call is made: "loop" for the agent's own steps, else the name of
# a side call (``side_call``) such as a compaction, so a meter can tell them apart.
_call_purpose: contextvars.ContextVar[str] = contextvars.ContextVar("llm_call_purpose",
                                                                    default="loop")


@contextlib.contextmanager
def side_call(purpose: str) -> Iterator[None]:
    """Mark the model calls made inside the block as *purpose* (``"compaction"``)."""
    token = _call_purpose.set(purpose)
    try:
        yield
    finally:
        _call_purpose.reset(token)


def call_purpose() -> str:
    """Why the model call being made now is made (see :func:`side_call`)."""
    return _call_purpose.get()


# Cap on the per-text token-count cache, least recently used evicted first: the history
# being sent is the most recently counted, so a long session never loses it all at once
# (a count against a server tokenizer is a round trip).
_TOKEN_CACHE_CAP = 8192

# Chars-per-token calibration from the server's own prompt_tokens (see
# LLMBackend._calibrate_chars_per_token). Below this many history tokens the fixed
# part's estimation error outweighs the history itself; outside the bounds, the
# figure is a measurement accident, not a tokenizer.
_CPT_MIN_HISTORY_TOKENS = 2000
_CPT_BOUNDS = (2.0, 8.0)


_FINISH_REASONS = {
    # OpenAI / vLLM / Ray
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
    # Ollama (done_reason)
    "load": "stop",
    "unload": "stop",
    # Anthropic (stop_reason)
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "pause_turn": "stop",
    "refusal": "content_filter",
    "model_context_window_exceeded": "length",
}


def tools_fingerprint(tools: list[dict] | None) -> str:
    """A short digest of the tool list as sent, for the cache logs.

    The list renders before everything else in the prompt, so a changed digest beside a
    hit rate that fell to zero names the cause.
    """
    rendered = json.dumps(tools or [], ensure_ascii=False)
    return hashlib.sha1(rendered.encode("utf-8", "replace")).hexdigest()[:8]


def log_cache_hits(
    log: logging.Logger, label: str, usage: Any,
    counts: Callable[[Any], tuple[int, int, int]], tools: list[dict] | None = None,
) -> None:
    """Log the prompt-cache hit rate of one response (best-effort, never raises).

    *counts* reads the backend's *usage* block as ``(cached, prompt_total, output)``. A rate
    near zero across steps means something varies the prefix, or the server caches none.
    """
    if usage is None or not log.isEnabledFor(logging.INFO):
        return
    try:
        cached, prompt_total, output = counts(usage)
    except Exception:
        log.debug("log_cache_hits: an unreadable usage block was skipped", exc_info=True)
        return
    if prompt_total <= 0:
        return
    log.info("%s: cached=%d prompt_total=%d hit_rate=%.2f output=%d tools=%s",
             label, cached, prompt_total, cached / prompt_total, output,
             tools_fingerprint(tools))


def normalize_finish_reason(raw: Any) -> str | None:
    """Map a provider's stop signal onto one vocabulary, or None when absent.

    Returns one of ``stop``, ``length``, ``tool_calls``, ``content_filter`` or
    ``unknown``. ``None`` means the provider said nothing — distinct from
    ``unknown``, which means it said something this table does not recognize.
    """
    if raw is None:
        return None
    key = str(raw).strip().lower()
    if not key:
        return None
    return _FINISH_REASONS.get(key, "unknown")


def env_positive_int(name: str) -> int | None:
    """The positive integer environment variable *name* holds, or None."""
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


class ChatTurn:
    """What one model call has produced so far, whichever backend makes it.

    Prose and reasoning go through the ``<think>`` parser to the callbacks; the rest into
    :meth:`result`. Without streaming, reasoning skips the callbacks
    (``streaming.process_response`` emits it once).
    """

    def __init__(
        self, *, streaming: bool, cancel_flag: Any = None,
        token_callback: Callable[[str], None] | None = None,
        think_token_callback: Callable[[str], None] | None = None,
        think_start_callback: Callable[[], None] | None = None,
        think_end_callback: Callable[[], None] | None = None,
    ) -> None:
        self.parser = ThinkTagParser(
            token_callback=token_callback,
            think_token_callback=think_token_callback if streaming else None,
            think_start_callback=think_start_callback if streaming else None,
            think_end_callback=think_end_callback if streaming else None,
        )
        self._echo = token_callback is None
        self._cancel_flag = cancel_flag
        self.tool_calls: list[dict] = []
        self.finish_reason: str | None = None
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cached_tokens = 0     # of prompt_tokens, those the server's prefix cache served
        # Message fields a provider reports beyond the text (``role``, ``name``).
        self.fields: dict[str, Any] = {}

    @contextlib.contextmanager
    def closed_on_stop(self, stream: Any) -> Iterator[None]:
        """Close *stream* as soon as the user presses Stop, while it is being read.

        A stream checks the flag per chunk; one that stalls sends no chunk, so without
        this the call held the turn until the client's read timeout.
        """
        flag = self._cancel_flag
        close = getattr(stream, "close", None)
        if flag is None or not hasattr(flag, "wait") or not callable(close):
            yield
            return
        done = threading.Event()

        def watch() -> None:
            while not done.is_set():
                if flag.wait(0.25):
                    if not done.is_set():
                        with contextlib.suppress(Exception):
                            close()
                    return

        watcher = threading.Thread(target=watch, name="mimir-stream-stop", daemon=True)
        watcher.start()
        try:
            yield
        except Exception:
            # The read a closed stream breaks off with is the Stop, not a failure.
            self.check_cancelled()
            raise
        finally:
            done.set()

    def check_cancelled(self) -> None:
        """Raise when the user pressed Stop. Called per chunk by a streaming read."""
        if self._cancel_flag is not None and self._cancel_flag.is_set():
            raise asyncio.CancelledError("Cancelled by user")

    def content(self, text: str) -> None:
        """Prose that may carry inline ``<think>`` tags."""
        if text:
            self.parser.feed_content(text)

    def text(self, text: str) -> None:
        """Prose a provider already separated from its reasoning."""
        if text:
            self.parser.feed_text(text)

    def thinking(self, text: str) -> None:
        """A provider's reasoning field that may still carry the answer's head
        (Ollama's ``thinking``)."""
        if text:
            self.parser.feed_thinking(text)

    def reasoning(self, text: str) -> None:
        """A provider's reasoning field, holding nothing but the reasoning."""
        if text:
            self.parser.feed_reasoning(text)

    def stopped(self, raw: Any) -> None:
        """Record why the provider stopped, when it says."""
        normalized = normalize_finish_reason(raw)
        if normalized:
            self.finish_reason = normalized

    def result(self) -> dict:
        """The assistant message this call produced.

        Keys: ``role``, ``content``, and optionally ``thinking``, ``tool_calls``,
        ``finish_reason`` and the usage the provider reported (``CALL_USAGE_KEYS``), which
        describe the call and are taken off before the message enters history.
        """
        self.parser.finish()
        if self.parser.content_parts and self._echo:
            sys.stdout.write("\n")
            sys.stdout.flush()
        msg: dict = {"role": "assistant", **self.fields,
                     "content": "".join(self.parser.content_parts)}
        if self.parser.thinking_parts:
            msg["thinking"] = "".join(self.parser.thinking_parts)
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        if self.finish_reason:
            msg["finish_reason"] = self.finish_reason
        for key in CALL_USAGE_KEYS:
            if getattr(self, key) > 0:
                msg[key] = getattr(self, key)
        return msg


class LLMBackend(ABC):
    def __init__(self) -> None:
        # Maps (model, len, hash(text)) -> token count. Shared across the process
        # via the cached backend singleton, so a count made in the agent worker
        # thread is reused by the front-end's (non-blocking) budget checks.
        self._token_cache: OrderedDict[tuple, int] = OrderedDict()
        # Counts run on the loop's worker threads: the LRU order is kept under a lock.
        self._token_lock = threading.Lock()
        # Maps (endpoint, model) -> context window (tokens), populated lazily by subclasses.
        self._ctx_window_cache: dict[tuple[str, str], int | None] = {}
        # Maps model -> the per-call prompt overhead the server actually charged,
        # derived from a reported prompt_tokens (see :meth:`note_prompt_usage`).
        self._prompt_overhead: dict[str, int] = {}
        # Maps model -> the history's chars-per-token, measured against the server's
        # prompt_tokens (see :meth:`_calibrate_chars_per_token`).
        self._calibrated_cpt: dict[str, float] = {}

    # ── Prompt overhead calibration ─────────────────────────────────────────────

    def _calibrate_chars_per_token(
        self, model: str, system: dict | None, history: list[dict],
        tools: list[dict] | None, prompt_tokens: int,
    ) -> None:
        """Measure the history's chars-per-token against what the server charged.

        System prompt and tools are estimated at the default ratio (JSON holds it well); the
        rest of the reported size is the history, whose average ratio this records.
        """
        default = float(CHARS_PER_TOKEN)
        fixed_chars = len(message_wire_form(system)) if system else 0
        fixed_chars += len(tools_wire_form(tools))
        history_tokens = prompt_tokens - int(fixed_chars / default)
        if history_tokens < _CPT_MIN_HISTORY_TOKENS:
            return
        ratio = sum(len(message_wire_form(m)) for m in history) / history_tokens
        low, high = _CPT_BOUNDS
        if low <= ratio <= high:
            self._calibrated_cpt[model] = ratio
            token_calibration.remember_chars_per_token(model, ratio)

    def calibrated_chars_per_token(self, model: str) -> float | None:
        """This process's measured chars-per-token for *model*, or None before any measurement."""
        return self._calibrated_cpt.get(model)

    def note_prompt_usage(
        self, model: str, messages: list[dict], prompt_tokens: int,
        tools: list[dict] | None = None,
    ) -> None:
        """Record the server's prompt size as an overhead per model (total minus our history count).

        The overhead is what stays true on the next call; counting the history the bar's way
        makes bar and server agree at the call. Called only by the loop
        (``streaming._calibrate_overhead``), never by side calls. Never raises.
        """
        try:
            if prompt_tokens <= 0:
                return
            has_system = bool(messages) and messages[0].get("role") == "system"
            history = messages[1:] if has_system else messages
            self._calibrate_chars_per_token(
                model, messages[0] if has_system else None, history, tools, prompt_tokens
            )
            counted = self.count_messages_tokens(model, history, allow_network=False)
            overhead = prompt_tokens - counted
            if overhead > 0:
                self._prompt_overhead[model] = overhead
        except Exception:
            logger.debug("note_prompt_usage: a best-effort step failed and was skipped", exc_info=True)

    def measured_prompt_overhead(self, model: str) -> int | None:
        """The calibrated overhead for *model*, or None before any call reported one."""
        return self._prompt_overhead.get(model)

    # ── Context window ──────────────────────────────────────────────────────────

    def context_window(self, model: str) -> int | None:
        """The model's context window in tokens, cached, or None (see :meth:`_fetch_context_window`)."""
        key = (self._window_endpoint(), model)
        if key in self._ctx_window_cache:
            return self._ctx_window_cache[key]
        try:
            win = self._fetch_context_window(model)
        except Exception:
            win = None
        self._ctx_window_cache[key] = win
        return win

    def _window_endpoint(self) -> str:
        """The endpoint a window is cached for: two servers may give one model two windows."""
        return ""

    def _fetch_context_window(self, model: str) -> int | None:
        """Backend-specific context-window lookup. Default: unknown."""
        return None

    def readiness_urls(self) -> list[str]:
        """URLs whose answer says the endpoint is up, best first; [] for none to wait on.

        A hosted API is up as far as anyone here can tell, so the default waits on
        nothing; a self-hosted server that may still be loading names what to poll.
        """
        return []

    def prewarm(self, model: str) -> None:
        """Load *model* ahead of the first query, where the backend can. Default: none."""

    def served_models(self) -> list[str]:
        """Model ids the endpoint reports it is serving, weakest-guarantee first.

        Only endpoints that can enumerate themselves return anything; the default
        empty list is what lets a caller resolve a model without first asking which
        backend is active. Never raises — a failure reads as "nothing to offer".
        """
        return []

    def served_model_info(self) -> list[dict[str, Any]]:
        """The endpoint's own record of each served model, ``id`` first. Default: none."""
        return []

    def chat(
        self,
        model: str,
        messages: list[dict],
        tools: list[dict],
        thinking: bool,
        streaming: bool,
        options: dict,
        cancel_flag: Any = None,
        token_callback: Callable[[str], None] | None = None,
        think_token_callback: Callable[[str], None] | None = None,
        think_start_callback: Callable[[], None] | None = None,
        think_end_callback: Callable[[], None] | None = None,
    ) -> dict:
        """Run a chat completion and return the assistant message (see :class:`ChatTurn`).

        ``finish_reason`` is normalized (:func:`normalize_finish_reason`) and must be stripped
        before the message enters history. The pairing and adjacent user turns are repaired
        here for every provider.
        """
        turn = ChatTurn(
            streaming=streaming, cancel_flag=cancel_flag,
            token_callback=token_callback, think_token_callback=think_token_callback,
            think_start_callback=think_start_callback, think_end_callback=think_end_callback,
        )
        messages = merge_consecutive_user_messages(reconcile_tool_pairs(list(messages)))
        self._complete(model, messages, tools, thinking, streaming, options, turn)
        return turn.result()

    def _complete(self, model: str, messages: list[dict], tools: list[dict],
                  thinking: bool, streaming: bool, options: dict, turn: ChatTurn) -> None:
        """Send the request, and hand everything the provider answers to *turn*.

        What every real backend implements. Not abstract only so a test double can
        stand in for the whole call by overriding :meth:`chat` instead.
        """
        raise NotImplementedError

    # ── Token counting ──────────────────────────────────────────────────────────

    def count_text_tokens(self, model: str, text: str, allow_network: bool = True) -> int:
        """Token count for *text*, cached: exact with a tokenizer, else the heuristic.

        ``allow_network=False`` never blocks: cached value or heuristic (the latter not cached).
        """
        if not text:
            return 0
        key = (model, len(text), hash(text))
        with self._token_lock:
            cached = self._token_cache.get(key)
            if cached is not None:
                self._token_cache.move_to_end(key)
                return cached
        if not allow_network:
            return self._heuristic_tokens(model, text)
        try:
            count = self._tokenize_text(model, text)
        except Exception:
            logger.debug("count_text_tokens: a best-effort step failed and was skipped", exc_info=True)
            return self._heuristic_tokens(model, text)  # transient failure: don't cache
        with self._token_lock:
            self._token_cache[key] = count
            if len(self._token_cache) > _TOKEN_CACHE_CAP:
                self._token_cache.popitem(last=False)
        return count

    def message_token_counts(
        self, model: str, messages: list[dict], allow_network: bool = True
    ) -> list[int]:
        """Per-message token counts, aligned with *messages*."""
        return [
            self.count_text_tokens(model, message_wire_form(m), allow_network=allow_network)
            for m in messages
        ]

    def count_messages_tokens(
        self, model: str, messages: list[dict], allow_network: bool = True
    ) -> int:
        """Total token count across the content of *messages*."""
        return sum(self.message_token_counts(model, messages, allow_network=allow_network))

    def _tokenize_text(self, model: str, text: str) -> int:
        """Exact token count for *text*. Default: none, so the heuristic answers.

        Raises rather than returning the heuristic: a returned count is cached, and a
        cached heuristic would outlive the chars-per-token calibration that later
        corrects it.
        """
        raise NotImplementedError("no tokenizer")

    def _heuristic_tokens(self, model: str, text: str) -> int:
        """Chars-per-token estimate, measured against the server once it can be.

        Falls back through the ratio measured in an earlier run before the static
        default: a session reopened against a fresh server counts its history the way
        the server charged it.
        """
        ratio = (self._calibrated_cpt.get(model)
                 or token_calibration.recall_chars_per_token(model)
                 or CHARS_PER_TOKEN)
        return max(1, int(len(text) / ratio))
