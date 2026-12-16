"""Call-time guard of the read-only modes (plan, ask): drop the calls they may not make.

Each rejection becomes a tool-role error the model can correct from.
"""
from __future__ import annotations

from typing import Any

from ..protocol.event_sink import emit
from ..protocol.notices import notice
from ..tools.capabilities import (
    PLAN_BLOCKED,
    PLAN_READONLY,
    has_cap,
    readonly_invocation_spec,
    shell_command_of,
)
from ..guardrails.policy.readonly_exempt import is_readonly_invocation
from ..protocol.tool_call import as_dict
from ..protocol.tool_result import json_error_payload
from ..guardrails.policy.toollist import hidden_planning_tools
from ..protocol.tool_call import normalize_arguments
from ..core.ports import ToolRegistry

# Why a mode has no plan-writing tool, told to a model that called one anyway.
_NO_PLANNING_REASON = {
    "plan": (
        "Record the written plan document only — the ordered checklist is written once "
        "the user has approved the plan, right before the work starts."
    ),
    "ask": (
        "This is a question-answering turn: nothing is planned and nothing is recorded. "
        "Answer in prose."
    ),
}


def refusal_reply(tool_call: Any, error: str) -> dict:
    """The ``role="tool"`` answer to a call that was refused rather than run.

    Carries the call's id: without it the history repair pairs the reply by position,
    and with several calls in a step one call's refusal was read as another's result.
    """
    reply: dict = {"role": "tool", "content": json_error_payload(error)}
    call_id = as_dict(tool_call).get("id")
    if isinstance(call_id, str) and call_id:
        reply["tool_call_id"] = call_id
    return reply


def filter_readonly_tool_calls(
    tool_calls: list[Any],
    *,
    agent: ToolRegistry,
    messages: list[dict],
    mode_label: str,
) -> list[Any]:
    """The calls of *tool_calls* that may run in a read-only mode.

    Drops ``PLAN_BLOCKED`` calls, hidden planning tools, and ``PLAN_READONLY`` calls that are
    not read-only; each refusal appends a tool error and a status line.
    """
    no_planning = hidden_planning_tools(mode_label, agent.tool_caps)
    safe: list[Any] = []
    for tc in tool_calls:
        fn = as_dict(as_dict(tc).get("function", {}))
        tc_name = fn.get("name", "")
        if has_cap(tc_name, PLAN_BLOCKED, agent.tool_caps):
            emit(notice("blocked", tool=tc_name, mode=mode_label, why="tool"))
            messages.append(refusal_reply(tc, f"Tool '{tc_name}' is not available in {mode_label} mode. Use exploration tools only."))
        elif tc_name in no_planning:
            emit(notice("blocked", tool=tc_name, mode=mode_label, why="tool"))
            messages.append(refusal_reply(tc, f"Tool '{tc_name}' is not available in {mode_label} mode. " + _NO_PLANNING_REASON.get(mode_label, "")))
        elif has_cap(tc_name, PLAN_READONLY, agent.tool_caps):
            args = normalize_arguments(fn.get("arguments") or {})
            if is_readonly_invocation(tc_name, args, agent.tool_caps):
                safe.append(tc)
                continue
            # Refused: said in the terms of the tool's own shape.
            spec = readonly_invocation_spec(tc_name, agent.tool_caps)
            if spec is not None:
                value = str(args.get(spec["arg"], "")).strip().lower()
                allowed = [v.lower() for v in spec["values"]]
                emit(notice("blocked", tool=tc_name, mode=mode_label, why="arg",
                            arg=spec["arg"], value=value or ""))
                messages.append(refusal_reply(tc, f"In {mode_label} mode '{tc_name}' is available only with {spec['arg']}={' or '.join(allowed)} — nothing may write, execute or mutate. Re-issue the call that way."))
            else:
                cmd = shell_command_of(tc_name, args, agent.tool_caps)
                emit(notice("blocked", tool=tc_name, mode=mode_label, why="exec",
                            detail=cmd or None))
                messages.append(refusal_reply(tc, f"Only read-only discovery commands are allowed in {mode_label} mode. '{cmd}' runs code or mutates state — use it for inspection only (e.g. search, list, read files)."))
        else:
            safe.append(tc)
    return safe
