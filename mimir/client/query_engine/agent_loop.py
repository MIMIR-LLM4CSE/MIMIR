"""The agent loop: agent mode, and the read-only ask mode.

Each step calls the model with the mode's tools and either dispatches the calls it
made or judges the answer it gave — a pending nudge, the evidence handback or an empty
turn send it back to work; otherwise the answer is finalised. Plan mode is a loop of
its own (``plan_loop``); switching to it mid-run hands the turn over.
"""
from __future__ import annotations

from typing import Any

from ..config.limits import NUDGE_MAX_CONSECUTIVE_NOOP
from ..guardrails.verification.builtin_check import sweep_builtin_checks
from ..guardrails.nudges import (
    inject_reminder,
    maybe_append_nudge,
    needs_incomplete_finalization,
    nudge_pending,
)
from ..guardrails.workflow import finalize_incomplete_answer, TERMINATION_STEP_LIMIT
from ..guardrails.nudges.messages import evidence_handback_message, message
from .loop_base import ModeSwitch, StepLoop, TurnContext, drain_steer
from ..context.execution_context import ExecutionContext, nudge_count
from ..core.ports import AgentPort


def _turn_may_be_rejected(
    agent: AgentPort, query: str, active_mode: str, execution_context: ExecutionContext,
) -> bool:
    """True if a bare final turn produced *now* would be sent back to the model.

    Mirrors, before the call, the two post-call branches below that refuse an
    answer: a pending nudge (subject to the same no-op streak cap) and the
    once-per-query evidence handback.
    """
    sweep_builtin_checks(execution_context)
    prospective_noop = execution_context.nudges.consecutive_noop_turns + 1
    if prospective_noop <= NUDGE_MAX_CONSECUTIVE_NOOP and nudge_pending(
        agent=agent,
        query=query,
        active_mode=active_mode,
        execution_context=execution_context,
    ):
        return True
    return bool(_owed_handback(agent, execution_context))


def _owed_handback(agent: AgentPort, execution_context: ExecutionContext) -> str:
    """The evidence handback an answer given now would be sent back with, or "".

    The checklist's open steps are left out when its own nudge said them this turn, or
    while a run that resumes the work is still going.
    """
    waiting = agent.host.awaits_run()
    if (execution_context.nudges.evidence_handback_used
            or not needs_incomplete_finalization(execution_context, waiting=waiting)):
        return ""
    told = nudge_count(execution_context, "unfinished_plan") > 0
    return evidence_handback_message(execution_context, checklist=not (waiting or told))


class AgentLoop(StepLoop):
    """Agent mode, and ask mode — the same loop with the write/exec tools stripped."""

    def __init__(self, turn: TurnContext, mode: str, system_content: str) -> None:
        super().__init__(turn, mode, system_content)
        # Computed once per mode: the list depends on the mode and on what the user
        # switched on, never on the step, so the prompt prefix holds across steps.
        self.tools = self.agent.advertised_tools_for_mode(mode)

    def serves(self, mode: str) -> bool:
        # Plan mode is a different loop shape (evidence → plan → approval).
        return mode != "plan"

    def on_mode_changed(self) -> None:
        self.tools = self.agent.advertised_tools_for_mode(self.mode)

    async def run(self) -> str | ModeSwitch:
        budget = self.turn.max_steps
        while self.steps_left():
            drain_steer(self.agent, self.messages)
            switch = await self.follow_mode()
            if switch is not None:
                return switch

            # Two steps before the budget boundary, ask for a summary of what is done
            # and what remains, so the handoff is meaningful rather than a bare "limit".
            if budget > 0 and budget - 3 <= self.step < budget - 1:
                inject_reminder(self.messages, message("step_limit_nudge"), category="step_limit",
                                tagged=False, execution_context=self.ec, step=self.step)

            await self.refresh_live_settings()
            msg, hold = await self.call_model(
                self.tools,
                may_refuse=_turn_may_be_rejected(
                    self.agent, self.turn.query, self.mode, self.ec),
            )
            refused = await self.on_refusal(msg, hold)
            if refused is not None:
                return refused
            if self.refuse_cut_calls(msg):
                self.step += 1
                continue
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                answer = await self.on_answer(msg, hold)
                if answer is not None:
                    return answer
                self.step += 1
                continue

            # The model acted — the no-op streak resets, so it keeps earning reminders
            # as long as it keeps making progress between them.
            self.ec.nudges.consecutive_noop_turns = 0
            ended = await self.dispatch(tool_calls)
            if ended is not None:
                return ended
            self.step += 1

        # Only a caller-supplied budget running out gets here; every other exit (a
        # final answer, a guard) returns from inside the loop. A run that ran out of
        # steps is unfinished whatever else the ledger says.
        answer = "Reached the maximum number of steps without a final answer."
        sweep_builtin_checks(self.ec)
        if needs_incomplete_finalization(self.ec):
            answer = finalize_incomplete_answer(answer, self.ec, TERMINATION_STEP_LIMIT)
        answer = await self.finalize(answer)
        return _review_batch(self.agent, answer, self.messages)

    async def on_answer(self, msg: dict, hold: Any) -> str | None:
        """A turn with no tool call: the final answer, or a reason to go on.

        Returns the finalised answer, or None when the model is sent back to work.
        """
        answer = msg.get("content", "")
        if not (answer or "").strip():
            return await self.on_empty_turn(msg, hold)
        # A nudge is only worth sending while the model still *acts* on reminders:
        # once it answers one with another bare turn, it is ignoring them.
        noop_turns = self.ec.nudges.consecutive_noop_turns + 1
        self.ec.nudges.consecutive_noop_turns = noop_turns
        # The mandatory check happens here rather than after each write: the model has
        # stopped editing, so every dirty file is at the revision it will ship at.
        sweep_builtin_checks(self.ec)
        if noop_turns <= NUDGE_MAX_CONSECUTIVE_NOOP and maybe_append_nudge(
            agent=self.agent, query=self.turn.query, active_mode=self.mode,
            execution_context=self.ec, messages=self.messages,
        ):
            if hold:
                hold.discard()
            return None
        # Once per query, before the report is assembled: the model has never seen the
        # ledger its summary is about to contradict.
        handback = _owed_handback(self.agent, self.ec)
        if handback:
            self.ec.nudges.evidence_handback_used = True
            inject_reminder(self.messages, handback,
                            category="evidence_handback", tagged=False,
                            execution_context=self.ec, step=self.step)
            if hold:
                hold.discard()
            return None
        if needs_incomplete_finalization(self.ec, waiting=self.agent.host.awaits_run()):
            answer = finalize_incomplete_answer(answer, self.ec)
        answer = await self.finalize(answer)
        return _review_batch(self.agent, answer, self.messages)


def _review_batch(agent: AgentPort, answer: str, messages: list[dict]) -> str:
    """Put the turn's batched edits to the user, and say on the answer what became of them.

    Both ways out of the loop end here — an answer, and running out of steps — so a
    batch is never left unreviewed, and never reviewed without the outcome being told.
    """
    batch = agent.approvals.batch
    if not batch or not batch.pending:
        return answer
    confirm_msg = "Changes applied." if batch.flush() else "Changes reverted."
    messages.append({"role": "assistant", "content": confirm_msg})
    return answer + "\n" + confirm_msg
