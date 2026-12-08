"""The GitHub Copilot backend, selected by ``LLM_BACKEND=copilot``: Copilot's models, through the Copilot SDK.

The SDK's runtime runs a loop of its own; here it is given MIMIR's system prompt, MIMIR's tools as
declarations without a handler, and none of its own. A tool call pauses the runtime and comes back as the
step's calls; the next step's results answer them. A conversation keeps its session while each call extends
the history the session holds; otherwise a fresh one imports the history. See CLIENT_DETAILED.md.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any, Callable

from ..config.limits import LLM_READ_TIMEOUT_SECS
from .base import ChatTurn, LLMBackend, env_positive_int

logger = logging.getLogger(__name__)

# Live sessions kept at once, least recently used dropped first: the agent's conversation and
# the side calls (summaries, compaction), each holding a session of its own.
SESSION_CAP = 8

EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Sent as the application, not the user, to a fresh session whose history ends with tool results:
# a session runs the model only on a message.
CONTINUE_PROMPT = "Continue from the tool results above."

# A tool name the runtime accepts; another is left out of the session.
_TOOL_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

# How long a session takes to open, or the model list to come, before the call is given up.
_SETUP_TIMEOUT_SECS = 120.0

# How long a model list that could not be read stays unread before it is asked for again.
_MODELS_RETRY_SECS = 60.0

# How long a step whose calls all wait still waits for its usage, which may follow the requests.
_USAGE_GRACE_SECS = 1.0


class CopilotError(RuntimeError):
    """A failure the Copilot runtime reported, with the HTTP status it carried (401: not signed in)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _home() -> str:
    """The runtime's directory: ``MIMIR_COPILOT_HOME``, else ``COPILOT_HOME``, else ``~/.copilot``."""
    for name in ("MIMIR_COPILOT_HOME", "COPILOT_HOME"):
        value = os.environ.get(name, "").strip()
        if value:
            return os.path.expanduser(value)
    return os.path.expanduser("~/.copilot")


def _wrapped(exc: BaseException) -> Exception:
    """*exc* as the agent's retry loop reads it: not being signed in is a 401, never retried."""
    if isinstance(exc, CopilotError):
        return exc
    text = str(exc) or type(exc).__name__
    if "authenticat" in text.lower():
        return CopilotError(
            f"Copilot: {text} Sign in with `copilot login`, or export COPILOT_GITHUB_TOKEN "
            f"(a token of a GitHub account with Copilot).", status_code=401)
    return CopilotError(f"Copilot: {text}")


def effort_for(thinking: bool) -> str | None:
    """The reasoning effort a session is opened with: ``MIMIR_COPILOT_EFFORT``, ``low`` when not thinking."""
    level = os.environ.get("MIMIR_COPILOT_EFFORT", "").strip().lower()
    if not thinking:
        return "low"
    return level if level in EFFORTS else None


# ── history ─────────────────────────────────────────────────────────────────────


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    try:
        return json.dumps(content, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(content)


def _arguments(tool_call: dict) -> Any:
    """A tool call's arguments as an object, or the text it came as when that is no JSON."""
    fn = tool_call.get("function")
    args = fn.get("arguments") if isinstance(fn, dict) else None
    if isinstance(args, str):
        try:
            return json.loads(args) if args.strip() else {}
        except ValueError:
            return args
    return args if args is not None else {}


def _calls(message: dict) -> list[dict]:
    return [tc for tc in (message.get("tool_calls") or []) if isinstance(tc, dict) and tc.get("id")]


def fingerprint(message: dict) -> str:
    """What of *message* the model reads, digested: two that differ here are two histories."""
    calls = [[tc.get("id"), (tc.get("function") or {}).get("name"), _arguments(tc)]
             for tc in _calls(message)]
    key = json.dumps([message.get("role"), _text(message.get("content")),
                      message.get("tool_call_id"), calls, len(message.get("images") or [])],
                     sort_keys=True, default=str)
    return hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()


def import_events(history: list[dict]) -> list[dict]:
    """*history* as the records ``session.history.importConversation`` takes, in its wire form."""
    events: list[dict] = []
    for msg in history:
        role = msg.get("role")
        if role == "user":
            events.append({"type": "user.message", "data": {"content": _text(msg.get("content"))}})
        elif role == "assistant":
            calls = _calls(msg)
            data: dict[str, Any] = {"messageId": str(uuid.uuid4()),
                                    "content": _text(msg.get("content"))}
            if calls:
                data["toolRequests"] = [{"name": (tc.get("function") or {}).get("name", ""),
                                         "toolCallId": tc["id"], "arguments": _arguments(tc)}
                                        for tc in calls]
            events.append({"type": "assistant.message", "data": data})
            events.extend({"type": "tool.execution_start",
                           "data": {"toolCallId": tc["id"],
                                    "toolName": (tc.get("function") or {}).get("name", ""),
                                    "arguments": _arguments(tc)}} for tc in calls)
        elif role == "tool":
            events.append({"type": "tool.execution_complete",
                           "data": {"toolCallId": msg.get("tool_call_id") or "", "success": True,
                                    "result": {"content": _text(msg.get("content"))}}})
    return events


def split_system(messages: list[dict]) -> tuple[str, list[dict]]:
    """``(system prompt, the rest)``: every system message joins the one prompt the session is given."""
    system = [m["content"] for m in messages
              if m.get("role") == "system" and isinstance(m.get("content"), str) and m["content"].strip()]
    return "\n\n".join(system), [m for m in messages if m.get("role") != "system"]


def tool_declarations(tools: list[dict]) -> list[dict]:
    """MIMIR's function tools as ``{name, description, parameters}``; a name the runtime refuses is left out."""
    out: list[dict] = []
    for tool in tools or []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        if not isinstance(name, str) or not name or not set(name) <= _TOOL_NAME_CHARS:
            if name:
                logger.warning("copilot: tool %r left out, its name is not one the runtime takes", name)
            continue
        out.append({"name": name, "description": fn.get("description") or "",
                    "parameters": fn.get("parameters") or {"type": "object", "properties": {}}})
    return out


# ── the runtime ──────────────────────────────────────────────────────────────────


class LiveSession:
    """One runtime session: its events, as ``(type, data)``, on a queue the calling thread reads."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.session: Any = None

    def on_event(self, event: Any) -> None:
        if getattr(event, "agent_id", None):
            return
        kind = getattr(event.type, "value", event.type)
        self.events.put((str(kind), event.data))

    def open(self, options: dict) -> None:
        client = self.runtime.client()
        self.session = self.runtime.run(client.create_session(**options), _SETUP_TIMEOUT_SECS)

    def import_history(self, events: list[dict]) -> None:
        from copilot.rpc import SessionHistoryImportConversationRequest
        request = SessionHistoryImportConversationRequest.from_dict({"events": events})
        self.runtime.run(self.session.rpc.history.import_conversation(request), _SETUP_TIMEOUT_SECS)

    def send(self, prompt: str, *, as_application: bool = False) -> None:
        source = "system" if as_application else None
        self.runtime.run(self.session.send(prompt, source=source), _SETUP_TIMEOUT_SECS)

    def answer(self, request_id: str, text: str, images: list[dict]) -> bool:
        """Hand the runtime a pending call's result; False when it no longer waits for one."""
        from copilot.rpc import HandlePendingToolCallRequest
        result: dict[str, Any] = {"textResultForLlm": text, "resultType": "success",
                                  "skipLargeOutputProcessing": True}
        if images:
            result["binaryResultsForLlm"] = [{"type": "image", "data": i["data"],
                                              "mimeType": i["media_type"]} for i in images]
        request = HandlePendingToolCallRequest.from_dict({"requestId": request_id, "result": result})
        reply = self.runtime.run(self.session.rpc.tools.handle_pending_tool_call(request),
                                 _SETUP_TIMEOUT_SECS)
        return bool(getattr(reply, "success", False))

    def close(self) -> None:
        """Abort, disconnect and delete the session, in the background: nobody waits on it."""
        if self.session is not None:
            self.runtime.submit(self.runtime.discard(self.session))
            self.session = None


class Runtime:
    """The SDK's client, on an event loop of its own thread: the agent calls the model from worker threads."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="mimir-copilot", daemon=True).start()
        self._client: Any = None
        self._lock = threading.Lock()

    def run(self, coro: Coroutine[Any, Any, Any], timeout: float) -> Any:
        try:
            return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)
        except Exception as exc:
            raise _wrapped(exc) from exc

    def submit(self, coro: Coroutine[Any, Any, Any]) -> None:
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    def client(self) -> Any:
        with self._lock:
            if self._client is None:
                from copilot import CopilotClient, RuntimeConnection
                client = CopilotClient(mode="empty",
                                       runtime=RuntimeConnection.for_default(base_directory=_home()))
                self.run(client.start(), _SETUP_TIMEOUT_SECS)
                self._client = client
            return self._client

    async def discard(self, session: Any) -> None:
        for step in (session.abort, session.disconnect,
                     lambda: self._client.delete_session(session.session_id)):
            try:
                await step()
            except Exception:
                logger.debug("copilot: a session's clean-up step failed and was skipped",
                             exc_info=True)

    def models(self) -> list[Any]:
        client = self.client()
        return list(self.run(client.list_models(), _SETUP_TIMEOUT_SECS) or [])


_runtime: Runtime | None = None
_runtime_lock = threading.Lock()


def shared_runtime() -> Runtime:
    """The one runtime of the process, started on first use."""
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = Runtime()
        return _runtime


def session_options(model: str, system: str, tools: list[dict], effort: str | None,
                    on_event: Callable[[Any], None]) -> dict:
    """The ``create_session`` keywords of a session serving MIMIR's loop one step at a time."""
    from copilot.session import PermissionHandler
    from copilot.tools import Tool
    declared = tool_declarations(tools)
    options: dict[str, Any] = {
        "model": model,
        "name": "MIMIR",
        "system_message": {"mode": "replace", "content": system},
        "permissions": {"on_request": PermissionHandler.approve_all},
        "tools": {
            "definitions": [Tool(name=t["name"], description=t["description"],
                                 parameters=t["parameters"], handler=None, skip_permission=True)
                            for t in declared],
            "available_tools": [f"custom:{t['name']}" for t in declared],
            "search": {"enabled": False},
            "large_output": {"enabled": False},
        },
        "state": {"infinite_sessions": {"enabled": False}},
        "events": {"streaming": True, "on_event": on_event},
        "enable_config_discovery": False,
        "skills": {"enabled": False},
    }
    if effort:
        options["inference"] = {"reasoning_effort": effort}
    return options


def require_sdk() -> None:
    """Raise a plain, unretried error when the Copilot SDK is not installed."""
    try:
        import copilot  # noqa: F401
    except ImportError:
        raise CopilotError("LLM_BACKEND=copilot needs the Copilot SDK (Python 3.11+): "
                           "pip install 'mimir-agent[copilot]'", status_code=400) from None


def open_live_session(model: str, system: str, tools: list[dict], effort: str | None) -> LiveSession:
    """A session of the process's runtime, opened for MIMIR's loop."""
    require_sdk()
    session = LiveSession(shared_runtime())
    session.open(session_options(model, system, tools, effort, session.on_event))
    return session


def list_live_models() -> list[Any]:
    require_sdk()
    return shared_runtime().models()


# ── the backend ──────────────────────────────────────────────────────────────────


@dataclass
class Conversation:
    """A live session and what it holds: the history it has seen and the reply it gave last."""

    session: Any
    key: tuple
    seen: list[str] = field(default_factory=list)
    reply_ids: tuple[str, ...] = ()
    pending: dict[str, str] = field(default_factory=dict)
    busy: bool = False

    def extension(self, history: list[dict]) -> list[dict] | None:
        """What *history* adds after this session's last reply, or None when it is not an extension."""
        n = len(self.seen)
        if len(history) <= n or [fingerprint(m) for m in history[:n]] != self.seen:
            return None
        reply = history[n]
        if reply.get("role") != "assistant" or tuple(tc["id"] for tc in _calls(reply)) != self.reply_ids:
            return None
        delta = history[n + 1:]
        if self.pending:
            ok = (all(m.get("role") == "tool" for m in delta)
                  and {m.get("tool_call_id") for m in delta} == set(self.pending)
                  and len(delta) == len(self.pending))
        else:
            ok = len(delta) == 1 and delta[0].get("role") == "user"
        return delta if ok else None


class CopilotBackend(LLMBackend):
    def __init__(self, open_session: Callable[..., Any] = open_live_session,
                 list_models: Callable[[], list[Any]] = list_live_models) -> None:
        super().__init__()
        self._open_session = open_session
        self._list_models = list_models
        self._conversations: list[Conversation] = []
        self._pool_lock = threading.Lock()
        self._models: dict[str, Any] | None = None
        self._models_failed_at = 0.0

    # ── models ──────────────────────────────────────────────────────────────────

    def _model_info(self) -> dict[str, Any]:
        """The models the account may use, by id; a failed listing is not asked again for a minute."""
        if self._models is None:
            if time.monotonic() - self._models_failed_at < _MODELS_RETRY_SECS:
                raise CopilotError("Copilot: the model list could not be read")
            try:
                self._models = {m.id: m for m in self._list_models()}
            except Exception:
                self._models_failed_at = time.monotonic()
                raise
        return self._models

    def served_models(self) -> list[str]:
        try:
            return [mid for mid, m in self._model_info().items()
                    if getattr(getattr(m, "policy", None), "state", None) != "disabled"]
        except Exception:
            logger.debug("served_models: the Copilot model list could not be read", exc_info=True)
            return []

    def _fetch_context_window(self, model: str) -> int | None:
        pinned = env_positive_int("MIMIR_COPILOT_MAX_INPUT_TOKENS")
        if pinned:
            return pinned
        try:
            info = self._model_info().get(model)
        except Exception:
            return None
        limits = getattr(getattr(info, "capabilities", None), "limits", None)
        for name in ("max_prompt_tokens", "max_context_window_tokens"):
            value = getattr(limits, name, None)
            if isinstance(value, int) and value > 0:
                return value
        return None

    def _effort(self, model: str, thinking: bool) -> str | None:
        """The effort to open a session with, left out for a model listed as taking none."""
        effort = effort_for(thinking)
        try:
            info = self._model_info().get(model)
        except Exception:
            return effort
        supports = getattr(getattr(info, "capabilities", None), "supports", None)
        if info is not None and getattr(supports, "reasoning_effort", None) is False:
            return None
        return effort

    # ── sessions ────────────────────────────────────────────────────────────────

    def _claim(self, key: tuple, history: list[dict]) -> tuple[Conversation | None, list[dict]]:
        """The live conversation *history* extends, marked busy, and what it adds; else ``(None, [])``."""
        with self._pool_lock:
            for conv in self._conversations:
                if conv.busy or conv.key != key:
                    continue
                delta = conv.extension(history)
                if delta is not None:
                    conv.busy = True
                    self._conversations.remove(conv)
                    self._conversations.append(conv)
                    return conv, delta
            # The same conversation, gone another way (compacted, trimmed, retried): its session is spent.
            head = fingerprint(history[0]) if history else None
            for conv in [c for c in self._conversations
                         if not c.busy and c.key == key and c.seen[:1] == [head]]:
                self._drop(conv)
        return None, []

    def _drop(self, conv: Conversation) -> None:
        if conv in self._conversations:
            self._conversations.remove(conv)
        conv.session.close()

    def _open(self, key: tuple, model: str, system: str, tools: list[dict],
              effort: str | None, history: list[dict]) -> Conversation:
        """A fresh session holding *history*, asked for its next step."""
        session = self._open_session(model, system, tools, effort)
        conv = Conversation(session=session, key=key, busy=True)
        with self._pool_lock:
            self._conversations.append(conv)
            while len(self._conversations) > SESSION_CAP:
                idle = next((c for c in self._conversations if not c.busy), None)
                if idle is None:
                    break
                self._drop(idle)
        last = history[-1] if history else None
        try:
            if last is not None and last.get("role") == "user":
                session.import_history(import_events(history[:-1]))
                session.send(_text(last.get("content")))
            else:
                session.import_history(import_events(history))
                session.send(CONTINUE_PROMPT, as_application=True)
        except BaseException:
            with self._pool_lock:
                self._drop(conv)
            raise
        return conv

    def _resume(self, conv: Conversation, delta: list[dict]) -> bool:
        """Hand the live session what *delta* adds; False when it would not take it."""
        if conv.pending:
            for msg in delta:
                images = [i for i in (msg.get("images") or [])
                          if isinstance(i, dict) and i.get("data") and i.get("media_type")]
                if not conv.session.answer(conv.pending[msg["tool_call_id"]],
                                           _text(msg.get("content")), images):
                    return False
            return True
        conv.session.send(_text(delta[0].get("content")))
        return True

    # ── chat ────────────────────────────────────────────────────────────────────

    def _complete(self, model: str, messages: list[dict], tools: list[dict],
                  thinking: bool, streaming: bool, options: dict, turn: ChatTurn) -> None:
        system, history = split_system(messages)
        effort = self._effort(model, thinking)
        declared = tool_declarations(tools)
        key = (model, effort, hashlib.sha1(system.encode("utf-8", "replace")).hexdigest(),
               json.dumps(declared, sort_keys=True))
        conv, delta = self._claim(key, history)
        try:
            if conv is not None and not self._resume(conv, delta):
                logger.info("copilot: the session no longer waits for these results; reopening it")
                with self._pool_lock:
                    self._drop(conv)
                conv = None
            if conv is None:
                conv = self._open(key, model, system, tools, effort, history)
            pending = read_step(conv.session.events, turn, {t["name"] for t in declared}, streaming)
        except BaseException:
            if conv is not None:
                with self._pool_lock:
                    self._drop(conv)
            raise
        conv.seen = [fingerprint(m) for m in history]
        conv.reply_ids = tuple(tc["id"] for tc in turn.tool_calls)
        conv.pending = pending
        conv.busy = False


def read_step(events: queue.Queue, turn: ChatTurn, tool_names: set[str], streaming: bool) -> dict[str, str]:
    """Read one model step into *turn*; return its pending calls, ``{tool_call_id: request_id}``.

    The step starts at the runtime's next turn (what an import replays comes before it) and ends at
    the external requests of every call the model made to MIMIR's tools, once its usage is read
    (or ``_USAGE_GRACE_SECS`` later, whichever order the runtime sends them in), or at idle.
    """
    started = streamed_text = streamed_reasoning = saw_usage = False
    requested: dict[str, str] = {}
    calls_waiting_since: float | None = None
    last_event = time.monotonic()
    while True:
        turn.check_cancelled()
        if calls_waiting_since is not None and (
                saw_usage or time.monotonic() - calls_waiting_since > _USAGE_GRACE_SECS):
            turn.stopped("tool_calls")
            return {tc["id"]: requested[tc["id"]] for tc in turn.tool_calls}
        try:
            kind, data = events.get(timeout=0.25)
        except queue.Empty:
            if time.monotonic() - last_event > LLM_READ_TIMEOUT_SECS:
                raise CopilotError(f"Copilot: no answer in {LLM_READ_TIMEOUT_SECS:.0f} s") from None
            continue
        last_event = time.monotonic()
        if kind == "session.error":
            raise CopilotError(f"Copilot: {getattr(data, 'message', '') or 'the model call failed'}",
                               status_code=getattr(data, "status_code", None))
        if not started:
            started = kind in ("assistant.turn_start", "model.call_start")
            continue
        if kind == "assistant.message_delta" and streaming:
            streamed_text = True
            turn.text(getattr(data, "delta_content", "") or "")
        elif kind == "assistant.reasoning_delta" and streaming:
            streamed_reasoning = True
            turn.reasoning(getattr(data, "delta_content", "") or "")
        elif kind == "assistant.reasoning" and not streamed_reasoning:
            turn.reasoning(getattr(data, "content", "") or "")
        elif kind == "assistant.message":
            if not streamed_reasoning:
                turn.reasoning(getattr(data, "reasoning_text", "") or "")
            if not streamed_text:
                turn.text(getattr(data, "content", "") or "")
            for request in getattr(data, "tool_requests", None) or []:
                if request.name in tool_names:
                    turn.tool_calls.append({"id": request.tool_call_id, "function": {
                        "name": request.name, "arguments": _arguments(
                            {"function": {"arguments": request.arguments}})}})
        elif kind == "assistant.usage":
            saw_usage = True
            turn.prompt_tokens = getattr(data, "input_tokens", 0) or turn.prompt_tokens
            turn.completion_tokens += getattr(data, "output_tokens", 0) or 0
            turn.cached_tokens = getattr(data, "cache_read_tokens", 0) or 0
            turn.stopped(getattr(data, "finish_reason", None))
        elif kind == "external_tool.requested":
            requested[data.tool_call_id] = data.request_id
        elif kind == "session.idle":
            if getattr(data, "aborted", False):
                raise CopilotError("Copilot: the turn was aborted")
            return {}
        ids = [tc["id"] for tc in turn.tool_calls]
        if calls_waiting_since is None and ids and all(i in requested for i in ids):
            calls_waiting_since = time.monotonic()
