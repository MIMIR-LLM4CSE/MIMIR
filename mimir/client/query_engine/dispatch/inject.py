"""The mid-loop correctives: reminders that reach the model between two tool steps."""
from __future__ import annotations

from ...guardrails.nudges import inject_reminder, maybe_inject_env_resolution
from ...guardrails.workflow import handback_required, handback_scopes
from ...guardrails.nudges.messages import (
    handback_corrective_message,
    repeat_corrective_message,
)
from ...context.execution_context import ExecutionContext
from ...core.ports import DispatchAgent


async def post_dispatch_inject(
    agent: DispatchAgent,
    messages: list[dict],
    execution_context: ExecutionContext,
    *,
    active_mode: str = "agent",
) -> None:
    """After a dispatch step, inject the mid-loop reminders the nudge table cannot reach.

    A repeated identical failure, the end of the denial ladder, a missing module: the
    model is still calling tools when they apply.
    """
    # one-time corrective for a repeated identical failing call
    alert = execution_context.take("repeat_alert")
    if alert:
        name, fails = alert
        inject_reminder(
            messages, repeat_corrective_message(name, fails), category="repeat_call",
            execution_context=execution_context,
        )

    # one-time stop once refusals reached the end of the denial ladder
    if handback_required(execution_context) and not execution_context.denials.handback_told:
        execution_context.denials.handback_told = True
        inject_reminder(
            messages,
            handback_corrective_message(handback_scopes(execution_context)),
            category="handback",
            execution_context=execution_context,
        )

    # the env cascade, at the failure rather than a step ceiling later
    maybe_inject_env_resolution(
        agent=agent,
        active_mode=active_mode,
        execution_context=execution_context,
        messages=messages,
    )
