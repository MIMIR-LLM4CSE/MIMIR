"""A chat message as a provider receives it, and the invariants a history must keep
for every provider to accept it: each tool call answered under its id, user turns
alternating with the assistant's."""
from __future__ import annotations

import json

from .tool_result import json_error_payload


# The keys a message actually travels with. Serialising the dict wholesale would
# also count local bookkeeping a backend never sees, so the wire form is spelled
# out rather than inferred — an extra key added here later must be one the
# provider receives.
# What one image costs a request, roughly, in tokens: what a provider charges a picture
# of a screen's size, whatever its base64 weighs.
IMAGE_TOKEN_ESTIMATE = 1600

# What one message costs beyond its own wire form, once it sits in the list that is
# serialised and sent: the ", " that separates it from the next, its share of the
# enclosing brackets, and the sub-token remainder every per-message count floors.
# Measured at ~3 on a 241-message tool-heavy history; kept whole and slightly
# generous, because under-counting here is the failure this whole measure exists
# to prevent.
WIRE_LIST_TOKENS_PER_MESSAGE = 4

# The last tool list serialised, and its text: a turn sends the same list object at
# every step, so the schema is serialised once per turn rather than once per reader.
_last_tools: tuple[list[dict] | None, str] = (None, "")


def tools_wire_form(tools: list[dict] | None) -> str:
    """*tools* as the provider receives them: their JSON, ``""`` for none."""
    global _last_tools
    if not tools:
        return ""
    cached, text = _last_tools
    if cached is tools:
        return text
    text = json.dumps(tools)
    _last_tools = (tools, text)
    return text


_WIRE_KEYS = ("role", "content", "name", "tool_call_id", "tool_calls", "thinking",
              "reasoning")


def message_wire_form(message: dict) -> str:
    """*message* as the provider receives it: its JSON, envelope included.

    A window is measured against ``json.dumps(messages)``; counting content alone misses
    the tool calls and the escaping, up to a third of a tool-heavy history.
    """
    # Keyed on presence, not on truth: a message that carries ``content: None``
    # is serialised with ``"content": null`` and paid for, so dropping the falsy
    # ones would reintroduce the same under-count one level down — ~16 characters
    # per assistant turn, and an assistant turn is every other message.
    payload = {k: message[k] for k in _WIRE_KEYS if k in message}
    if message.get("images"):
        # Measured as a provider charges an image, not as its base64.
        payload["images"] = "x" * (IMAGE_TOKEN_ESTIMATE * 4 * len(message["images"]))
    if not payload:
        return ""
    try:
        return json.dumps(payload, default=str)
    except Exception:
        parts = [str(message.get("content") or "")]
        tool_calls = message.get("tool_calls")
        if tool_calls:
            parts.append(str(tool_calls))
        thinking = message.get("thinking")
        if thinking:
            parts.append(str(thinking))
        return "\n".join(p for p in parts if p)


# Placeholder result emitted for an assistant tool call whose real result is absent —
# keeps the assistant↔tool pairing valid and tells the model the output is gone.
EVICTED_TOOL_RESULT = json_error_payload(
    "tool result not in history (evicted to stay within the context budget)",
)


def pair_safe_tail_start(messages: list[dict], keep: int) -> int:
    """Where the last *keep* messages begin, moved back so the tail opens on no tool result.

    A tail cut between an assistant's tool calls and their results strands the results,
    and the pairing repair then drops them: the newest evidence of the run.
    """
    start = max(0, len(messages) - keep)
    while start > 0 and messages[start].get("role") == "tool":
        start -= 1
    return start


def _declared_call_ids(assistant: dict) -> list[str | None]:
    """Ids of an assistant turn's tool calls; ``None`` where the model emitted none.

    Ollama-style calls carry no id at all, so the caller must fall back to positional
    matching rather than assume a key that isn't there.
    """
    out: list[str | None] = []
    for tc in assistant.get("tool_calls") or []:
        cid = tc.get("id") if isinstance(tc, dict) else None
        out.append(cid if isinstance(cid, str) and cid else None)
    return out


def reconcile_tool_pairs(messages: list[dict]) -> list[dict]:
    """Repair the pairing of assistant ``tool_calls`` and tool messages.

    Trimming and compaction can break it, and strict backends reject a dangling call.
    Results match by id, then by position; a call with none gets a stub; orphans are dropped.
    """
    out: list[dict] = []
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            declared = _declared_call_ids(m)

            # Contiguous run of tool messages answering this assistant turn.
            j = i + 1
            run: list[dict] = []
            while j < n and messages[j].get("role") == "tool":
                run.append(messages[j])
                j += 1

            responses: list[dict | None] = [None] * len(declared)
            leftovers: list[dict] = []
            for tmsg in run:
                tcid = tmsg.get("tool_call_id")
                slot = (
                    declared.index(tcid)
                    if isinstance(tcid, str) and tcid in declared
                    else -1
                )
                if slot >= 0 and responses[slot] is None:
                    responses[slot] = tmsg
                else:
                    leftovers.append(tmsg)
            for tmsg in leftovers:
                free = next((k for k, r in enumerate(responses) if r is None), None)
                if free is None:
                    break  # all calls answered — remaining tool messages are orphans
                fixed = dict(tmsg)
                if declared[free] is not None:
                    fixed["tool_call_id"] = declared[free]
                responses[free] = fixed

            out.append(m)
            for cid, resp in zip(declared, responses):
                if resp is not None:
                    out.append(resp)
                    continue
                stub: dict = {"role": "tool", "content": EVICTED_TOOL_RESULT}
                if cid is not None:
                    stub["tool_call_id"] = cid
                out.append(stub)
            i = j
        elif m.get("role") == "tool":
            # Orphan tool message (no preceding assistant tool_calls run) — drop it.
            i += 1
        else:
            out.append(m)
            i += 1
    return out


def merge_consecutive_user_messages(prepared: list[dict]) -> list[dict]:
    """Join adjacent plain ``user`` messages with a blank line.

    Strict tokenizers and the Anthropic API require alternating roles; tool messages are
    left alone.
    """
    out: list[dict] = []
    for m in prepared:
        if (
            out
            and m.get("role") == "user"
            and out[-1].get("role") == "user"
            and isinstance(m.get("content"), (str, list))
            and isinstance(out[-1].get("content"), (str, list))
            and not m.get("tool_calls")
            and not out[-1].get("tool_calls")
        ):
            before, after = out[-1]["content"], m["content"]
            if isinstance(before, str) and isinstance(after, str):
                if after != before:
                    out[-1] = {**out[-1], "content": before + "\n\n" + after}
            elif after != before:
                # Content in parts (text and images) joins part by part.
                out[-1] = {**out[-1], "content": _parts(before) + _parts(after)}
            # identical duplicate → drop entirely
            continue
        out.append(m)
    return out


def _parts(content: str | list) -> list:
    """*content* as a list of parts: a string is one text part."""
    return list(content) if isinstance(content, list) else [{"type": "text", "text": content}]
