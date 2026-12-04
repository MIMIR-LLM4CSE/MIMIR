"""What the task checklist tells the guardrails: whether a plan was recorded."""
from __future__ import annotations

from ...tools.capabilities import TASK_PLANNING, arg_role, names_with_cap
from .call import Call


def todo_flags(call: Call) -> None:
    """Flag that a task plan was recorded. The checklist (ordered steps) and the prose
    rationale are the same TASK_PLANNING capability, told apart by the `plan_steps`
    arg-role — the checklist carries the steps, the rationale does not."""
    execution_context = call.execution_context
    planning = names_with_cap(TASK_PLANNING, call.agent.tool_caps)
    if call.status != "ok" or call.tool_name not in planning:
        return
    if arg_role(call.tool_name, "plan_steps", call.agent.tool_caps):
        execution_context.plan.todo_written = True
    else:
        execution_context.plan.plan_written = True

