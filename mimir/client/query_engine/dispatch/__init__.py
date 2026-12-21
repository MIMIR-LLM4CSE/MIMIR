"""Tool-call dispatch for one model step.

A step's calls go through the guards (:mod:`.admission`), are announced as rows, run
— reads in parallel, writes one at a time (:mod:`.execution`) — and come back as one
tool message per call, in the order the model made them. Between two steps, the
correctives (:mod:`.inject`) reach the model.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from typing import Any, Callable

from ...config.limits import IDENTICAL_REPEAT_THRESHOLD, SOFT_REPEAT_THRESHOLD
from ...config.servers import SKILL_LOAD_TOOL
from ...tools.capabilities import (
    CHECKLIST_STATE, CODE_EXEC, DIVERTIBLE, has_cap, is_write, kind_for, label_for, skill_for,
)
from ..skill_invocation import joined_skill_block
from ...context.execution_context import ExecutionContext
from ...core.ports import DispatchAgent
from ...llm.factory import get_backend
from ...protocol.event_sink import emit
from ...protocol.notices import notice
from ...tools.bash_classify import call_may_write
from ...tools.exec_preview import exec_input_preview
from ...tools.display import (
    dedup_row_detail,
    shorten_display_args,
    summarize_tool_result,
    tool_arg_preview,
    tool_status_message,
)
from .admission import Call, admit
from .execution import run_call
from .inject import post_dispatch_inject
from ...protocol.tool_result import PICTURE_NOTE


__all__ = ["ToolDispatcher", "dispatch_tool_calls", "post_dispatch_inject"]


class ToolDispatcher:
    """One step's calls, from what the model issued to the tool messages in history."""

    def __init__(self, agent: DispatchAgent, messages: list[dict], execution_context: ExecutionContext,
                 bound: Callable[[list[str]], list[str]]) -> None:
        self.agent = agent
        self.messages = messages
        self.ec = execution_context
        # What the history can hold of the step's results: the loop's, which owns the history.
        self.bound = bound

    async def run(self, tool_calls: list) -> None:
        admission = admit(tool_calls, self.agent, self.ec)
        # A refused call is said by its ``call_refused`` notice. A row is for a call that
        # runs: one opened here would never receive its result and stay "running".
        for call in admission.calls:
            if call.refused is None:
                self.announce(call)
        results = await self.execute(admission.calls)
        self.account_repeats(admission.calls, results)
        self.append_results(admission, results)

    def announce(self, call: Call) -> None:
        """Put the call's row on screen before it runs."""
        display_name, display_args = self.agent.rewrite_tool_for_context(call.name, call.args)
        # Label: the declared template first, the status map as fallback. Paths shortened to
        # their file name (approval prompts keep them whole).
        row_args = shorten_display_args(display_name, display_args, self.agent.tool_caps)
        row_label = (label_for(display_name, row_args, self.agent.tool_caps)
                     or tool_status_message(display_name, row_args))
        # The salient argument, deduplicated against the text the row will show beside it: the
        # model's description if it wrote one, else the label.
        row_detail = dedup_row_detail(
            call.doing or row_label,
            tool_arg_preview(display_name, row_args))
        call_event = {
            "type": "tool_call",
            "id": call.call_id,
            "name": display_name,
            "label": row_label,
            "detail": row_detail,
            # What the row shows: the tool's work family in place of the derived label,
            # and the model's sentence about this call beside it. The label stays on the
            # wire — approval cards, policy messages and the row's own tooltip read it —
            # but it is no longer what the row says.
            "kind": kind_for(display_name, self.agent.tool_caps),
            "doing": call.doing,
            # Whether the row may offer to detach the run: DIVERTIBLE (it publishes a channel while
            # it blocks), read off the registry.
            "divertible": has_cap(display_name, DIVERTIBLE, self.agent.tool_caps),
            # The call alone, for a row still running: ``tool_tokens`` counts it with its
            # result once that is in the history. No network: the call is about to start.
            "tokens": get_backend().count_text_tokens(
                self.agent.model, call.written, allow_network=False),
        }
        # The IN half of the terminal panel, sent now so the command shows while it runs. Gated
        # on CODE_EXEC: there is no payload yet to recognise an exec by.
        if has_cap(display_name, CODE_EXEC, self.agent.tool_caps):
            pending = exec_input_preview(call.args)
            if pending is not None:
                call_event["exec"] = pending
        emit(call_event)

    async def execute(self, calls: list[Call]) -> list[str]:
        """Every call's result, in call order: reads concurrently, then writes one at a time."""
        results = [call.refused or "" for call in calls]
        runnable = [i for i, call in enumerate(calls) if call.refused is None]
        reads = [i for i in runnable if not is_write(calls[i].name, self.agent.tool_caps)]
        if reads:
            done = await asyncio.gather(*(run_call(self.agent, calls[i], self.ec) for i in reads))
            for i, result in zip(reads, done):
                results[i] = result
        for i in runnable:
            if is_write(calls[i].name, self.agent.tool_caps):
                results[i] = await run_call(self.agent, calls[i], self.ec)
        return results

    def account_repeats(self, calls: list[Call], results: list[str]) -> None:
        """Count identical calls across steps: failures toward the guards, successes
        toward the IDENTICAL_REPEAT note; a successful write starts the counts again.
        Writes have their own dedup; refused calls never ran."""
        lc = self.ec.bookkeeping.loop_control
        for i, (call, result) in enumerate(zip(calls, results)):
            if call.refused is not None:
                continue
            key = call.key
            ok, _summary = summarize_tool_result(call.name, result, self.agent.tool_caps)
            if ok and call_may_write(call.name, call.args, self.agent.tool_caps):
                # The workspace changed: an identical call is a new attempt now, its
                # earlier answers no evidence of the next, and an identical write a new edit.
                lc.call_fails.clear()
                lc.repeat_warned.clear()
                lc.call_results.clear()
                lc.write_calls.intersection_update({key})
            if is_write(call.name, self.agent.tool_caps):
                if not ok:
                    lc.write_calls.discard(key)  # not applied: the write policy judges a retry
                continue
            if ok:
                # The same call returning the same answer for the third time is spin, and
                # nothing later in the turn will notice it: the failing-call guard counts
                # only failures, and a nudge fires only once the model stops calling
                # tools — which a spinning model never does. Said as an annotation, never
                # a block: guards that withheld a repeated success only sent the model to
                # read the same thing another way.
                digest = hashlib.sha1(str(result).encode("utf-8", "replace")).hexdigest()
                seen, count = lc.call_results.get(key, ("", 0))
                count = count + 1 if seen == digest else 1
                lc.call_results[key] = (digest, count)
                if count >= IDENTICAL_REPEAT_THRESHOLD and key not in lc.repeat_noted:
                    lc.repeat_noted.add(key)
                    results[i] = str(result) + (
                        f"\n\nIDENTICAL_REPEAT: this call has returned exactly this result "
                        f"{count} times in this task. It will not return anything else — "
                        f"decide with what you already have, or ask a different question."
                    )
                continue
            # The first time a failing call crosses the soft threshold, a one-time
            # corrective is staged (consumed by post_dispatch_inject).
            lc.call_fails[key] = lc.call_fails.get(key, 0) + 1
            if lc.call_fails[key] >= SOFT_REPEAT_THRESHOLD and key not in lc.repeat_warned:
                lc.repeat_warned.add(key)
                self.ec.nudges.repeat_alert = (call.name, lc.call_fails[key])

    def append_results(self, admission: Any, results: list[str]) -> None:
        """One tool message per call, in order, then the calls not run; records each message's files by id."""
        tool_msg_files: dict = self.ec.bookkeeping.tool_msg_files
        # Joined before the bound, so a joined skill is held to the same budget as one
        # the model loads itself.
        results = [_join_skill(self.agent, call.name, call.call_id, result, self.ec)
                   for call, result in zip(admission.calls, results)]
        # Bounded BEFORE it is appended: the trim pass exempts the current step, so
        # afterwards only the force-fit backstop could touch it, once already over.
        results = self.bound(results)
        for call, result in zip(admission.calls, results):
            try:
                tool_msg_files[call.call_id] = self.agent.get_tool_file_targets(call.name, call.args)
            except Exception:
                tool_msg_files[call.call_id] = []
            _pin_loaded_skill(self.agent, call.name, call.args, call.call_id, result, self.ec)
            _pin_checklist(self.agent, call.name, call.call_id, result, self.ec)
            self.messages.append(_with_images(
                {"role": "tool", "tool_call_id": call.call_id, "content": result},
                self.ec.bookkeeping.held_images.pop(call.call_id, None), self.agent))
        for call_id, why in admission.skipped:
            tool_msg_files[call_id] = []
            self.messages.append({"role": "tool", "tool_call_id": call_id,
                                  "content": json.dumps({"status": "skipped", "note": why})})


def _with_images(message: dict, images: list | None, agent: DispatchAgent) -> dict:
    """*message* with the images its result carried, when the model is shown images.

    Claude is; a model served elsewhere only when ``MIMIR_SEES_IMAGES=1`` says it reads
    them. Otherwise the result's note says the image was not shown.
    """
    if not images:
        return message
    if agent.backend == "anthropic" or os.environ.get("MIMIR_SEES_IMAGES") == "1":
        return {**message, "images": images}
    return {**message, "content": str(message.get("content", "")).replace(
        f"[{PICTURE_NOTE}", f"[{PICTURE_NOTE}, not shown: this model is not given images")}


async def dispatch_tool_calls(tool_calls: list, agent: DispatchAgent, messages: list[dict],
                               execution_context: ExecutionContext, *,
                               bound: Callable[[list[str]], list[str]]) -> None:
    """Run one step's calls (see :class:`ToolDispatcher`); *bound* clamps their results
    to what the history can hold, before they are appended."""
    await ToolDispatcher(agent, messages, execution_context, bound).run(tool_calls)


def _pin_loaded_skill(
    agent: DispatchAgent,
    name: str,
    args: dict,
    call_id: str,
    result: str,
    execution_context: ExecutionContext,
) -> None:
    """Pin a successful skill pull's result in the tail.

    The tail rather than messages[0], which a query may not rewrite without losing the
    prefix cache; history passes honour the pin (``pinned_call_ids``). A reload moves the
    pin to the new result, and the earlier copy becomes ordinary history.
    """
    if name != SKILL_LOAD_TOOL:
        return
    skill = str((args or {}).get("name") or "").strip()
    if not skill:
        return
    succeeded, _summary = summarize_tool_result(name, result, agent.tool_caps)
    if not succeeded:
        return
    loaded: dict = execution_context.bookkeeping.skills_loaded
    _move_pin(execution_context, loaded.get(skill), call_id)
    loaded[skill] = call_id
    emit(notice("skill", skill=skill, how="loaded"))


def _join_skill(
    agent: DispatchAgent,
    name: str,
    call_id: str,
    result: str,
    execution_context: ExecutionContext,
) -> str:
    """*result*, with the skill its tool declares joined the first time in a conversation.

    In the tail, so the prompt prefix holds; pinned like a loaded skill. Not when already
    loaded, invoked by the user, switched off or not the model's to load.
    """
    skill = skill_for(name, agent.tool_caps)
    if not skill or skill in execution_context.bookkeeping.skills_loaded:
        return result
    if skill not in dict(agent.model_invocable_skills()):
        return result
    content = str((agent.skills.get(skill) or {}).get("content") or "").strip()
    if not content:
        return result
    succeeded, _summary = summarize_tool_result(name, result, agent.tool_caps)
    if not succeeded:
        return result
    _move_pin(execution_context, None, call_id)
    execution_context.bookkeeping.skills_loaded[skill] = call_id
    emit(notice("skill", skill=skill, how="joined"))
    return str(result) + joined_skill_block(skill, content)


def _pin_checklist(
    agent: DispatchAgent,
    name: str,
    call_id: str,
    result: str,
    execution_context: ExecutionContext,
) -> None:
    """Pin the latest successful reply that carries the whole checklist (``CHECKLIST_STATE``).

    The note before the query shows the checklist as the turn started, so this reply is
    where the model reads the list as it stands; it must outlast the history budget. Each
    new one takes the pin from the last.
    """
    if not has_cap(name, CHECKLIST_STATE, agent.tool_caps):
        return
    succeeded, _summary = summarize_tool_result(name, result, agent.tool_caps)
    if not succeeded:
        return
    plan = execution_context.plan
    _move_pin(execution_context, plan.checklist_call_id, call_id)
    plan.checklist_call_id = call_id


def _move_pin(execution_context: ExecutionContext, earlier: str | None, call_id: str) -> None:
    """Pin *call_id*, and release *earlier*, which becomes ordinary history."""
    pinned: set = execution_context.bookkeeping.pinned_call_ids
    if earlier:
        pinned.discard(earlier)
    pinned.add(call_id)
