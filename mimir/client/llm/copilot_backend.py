"""The GitHub Copilot backend, selected by ``LLM_BACKEND=copilot``: Copilot's models, through the Copilot SDK.

The SDK's runtime runs a loop of its own; here it is given MIMIR's system prompt, MIMIR's tools as
declarations without a handler, and none of its own. A tool call pauses the runtime and comes back as the
step's calls; the next step's results answer them. A conversation keeps its session while each call extends
the history the session holds, its shape at least; otherwise a fresh one imports the history. See CLIENT_DETAILED.md.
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

from ..config.limits import CTX_TOTAL_FULL, LLM_READ_TIMEOUT_SECS
from .base import ChatTurn, LLMBackend, call_purpose, env_positive_int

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

# The share of the window a session may fill while it holds text MIMIR has since cut (an evicted
# result, a failed call's arguments, a withdrawn reminder); past it, a fresh one takes MIMIR's history.
DRIFT_PRESSURE = 0.7

# The side calls that run on an included model unless MIMIR_COPILOT_SIDE_MODEL says otherwise.
_CHEAP_BY_DEFAULT = frozenset({"summary"})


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


def shape(message: dict) -> tuple:
    """What of *message* a session cannot do without: its role, its calls' ids, a user turn's text."""
    role = message.get("role")
    if role == "assistant":
        return ("assistant", tuple(tc["id"] for tc in _calls(message)))
    if role == "tool":
        return ("tool", message.get("tool_call_id") or "")
    return (role, fingerprint(message))


def _joined(messages: list[dict]) -> str:
    return "\n\n".join(_text(m.get("content")) for m in messages)


def billing_multiplier(info: Any) -> float | None:
    value = getattr(getattr(info, "billing", None), "multiplier", None)
    return float(value) if isinstance(value, (int, float)) else None


def usable_model(info: Any) -> bool:
    """Whether the account may run *info* as an agent: not disabled by policy, and taking tools."""
    state = getattr(getattr(info, "policy", None), "state", None)
    supports = getattr(getattr(info, "capabilities", None), "supports", None)
    return (str(getattr(state, "value", state) or "").lower() != "disabled"
            and getattr(supports, "tool_calls", None) is not False)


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

    def send(self, prompt: str, *, as_application: bool = False, mid_turn: bool = False) -> None:
        """Send *prompt*; *mid_turn* puts it after the results of the pending calls, before the next step."""
        source = "system" if as_application else None
        mode = "immediate" if mid_turn else None
        self.runtime.run(self.session.send(prompt, source=source, mode=mode), _SETUP_TIMEOUT_SECS)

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
    """A live session and what it holds: the shapes of the history it was given, its reply last."""

    session: Any
    key: tuple
    held: list[tuple] = field(default_factory=list)
    held_fp: list[str | None] = field(default_factory=list)
    pending: dict[str, str] = field(default_factory=dict)
    busy: bool = False
    # The session holds text MIMIR has since cut, and how large its last prompt was.
    drifted: bool = False
    prompt_tokens: int = 0

    def extension(self, history: list[dict], drift_limit: int) -> tuple[list[dict], bool] | None:
        """``(what history adds, drifted)``, or None when the session cannot take it.

        The history must keep the shape the session holds: a message whose text MIMIR cut is
        drift, as is a user turn it took back; drift is borne until the prompt passes *drift_limit*.
        """
        i, drifted = 0, self.drifted
        for held, held_fp in zip(self.held, self.held_fp):
            if i < len(history) and shape(history[i]) == held:
                drifted = drifted or (held_fp is not None and fingerprint(history[i]) != held_fp)
                i += 1
            elif held[0] == "user":
                drifted = True
            else:
                return None
        if drifted and self.prompt_tokens > drift_limit:
            return None
        delta = history[i:]
        results, said = delta[:len(self.pending)], delta[len(self.pending):]
        if self.pending:
            ok = ({m.get("tool_call_id") for m in results if m.get("role") == "tool"} == set(self.pending)
                  and len(results) == len(self.pending))
        else:
            ok = bool(said)
        ok = ok and all(m.get("role") == "user" for m in said)
        return (delta, drifted) if ok else None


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
        self.reopened = 0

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
            return [mid for mid, m in self._model_info().items() if usable_model(m)]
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

    def _side_model(self, model: str) -> str:
        """The model a side call runs on: ``MIMIR_COPILOT_SIDE_MODEL`` (``auto``: an included one), else the loop's.

        A title (``summary``) defaults to ``auto``: each side call is a request of its own, billed
        at its model's multiplier.
        """
        purpose = call_purpose()
        wanted = os.environ.get("MIMIR_COPILOT_SIDE_MODEL", "").strip()
        if purpose == "loop" or (not wanted and purpose not in _CHEAP_BY_DEFAULT):
            return model
        if wanted and wanted != "auto":
            return wanted
        try:
            models = self._model_info()
        except Exception:
            return model
        if (billing_multiplier(models.get(model)) or 0.0) <= 0.0:
            return model
        return next((mid for mid, m in models.items()
                     if usable_model(m) and billing_multiplier(m) == 0.0), model)

    # ── sessions ────────────────────────────────────────────────────────────────

    def _claim(self, key: tuple, history: list[dict], drift_limit: int
               ) -> tuple[Conversation | None, list[dict], bool]:
        """The live conversation *history* extends, marked busy, what it adds and whether it drifted."""
        with self._pool_lock:
            for conv in self._conversations:
                if conv.busy or conv.key != key:
                    continue
                found = conv.extension(history, drift_limit)
                if found is not None:
                    conv.busy = True
                    self._conversations.remove(conv)
                    self._conversations.append(conv)
                    return conv, found[0], found[1]
            # The same conversation, gone another way (compacted, retried, past its drift): its session is spent.
            head = fingerprint(history[0]) if history else None
            for conv in [c for c in self._conversations
                         if not c.busy and c.key == key and c.held_fp[:1] == [head]]:
                logger.info("copilot: the history no longer extends its session (prompt %d tokens, "
                            "drifted %s); a fresh session imports it", conv.prompt_tokens, conv.drifted)
                self.reopened += 1
                self._drop(conv)
        return None, [], False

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
        """Hand the live session what *delta* adds; False when it would not take it.

        A user turn after the results (a steer, a reminder) is sent first, mid-turn: the runtime
        puts it after them, before the next step.
        """
        results, said = delta[:len(conv.pending)], delta[len(conv.pending):]
        if not conv.pending:
            conv.session.send(_joined(said))
            return True
        if said:
            conv.session.send(_joined(said), mid_turn=True)
        for msg in results:
            images = [i for i in (msg.get("images") or [])
                      if isinstance(i, dict) and i.get("data") and i.get("media_type")]
            if not conv.session.answer(conv.pending[msg["tool_call_id"]],
                                       _text(msg.get("content")), images):
                return False
        return True

    # ── chat ────────────────────────────────────────────────────────────────────

    def _complete(self, model: str, messages: list[dict], tools: list[dict],
                  thinking: bool, streaming: bool, options: dict, turn: ChatTurn) -> None:
        system, history = split_system(messages)
        model = self._side_model(model)
        effort = self._effort(model, thinking)
        declared = tool_declarations(tools)
        key = (model, effort, hashlib.sha1(system.encode("utf-8", "replace")).hexdigest(),
               json.dumps(declared, sort_keys=True))
        drift_limit = int(DRIFT_PRESSURE * (self.context_window(model) or CTX_TOTAL_FULL))
        conv, delta, drifted = self._claim(key, history, drift_limit)
        try:
            if conv is not None and not self._resume(conv, delta):
                logger.info("copilot: the session no longer waits for these results; reopening it")
                self.reopened += 1
                with self._pool_lock:
                    self._drop(conv)
                conv, drifted = None, False
            if conv is None:
                conv = self._open(key, model, system, tools, effort, history)
            pending = read_step(conv.session.events, turn, {t["name"] for t in declared}, streaming)
        except BaseException:
            if conv is not None:
                with self._pool_lock:
                    self._drop(conv)
            raise
        conv.held = [shape(m) for m in history] + [("assistant", tuple(tc["id"] for tc in turn.tool_calls))]
        conv.held_fp = [fingerprint(m) for m in history] + [None]
        conv.pending = pending
        conv.drifted = drifted
        conv.prompt_tokens = turn.prompt_tokens or conv.prompt_tokens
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
