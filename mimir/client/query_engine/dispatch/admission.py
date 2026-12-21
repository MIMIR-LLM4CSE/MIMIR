"""Which of a step's calls run: the guards a call meets before anything executes.

Every call the model made is answered — run, or refused with a payload saying why —
so the history keeps one result per call. Refused here: an exact duplicate within the
step, a write already applied earlier in the query, a call whose arguments were cut
off, a call that has already failed identically too often, and the two ways of waiting
on a run a watcher already holds.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any

from ...config.limits import HARD_REPEAT_LIMIT
from ....shared.jobs import job_key_of
from ...tools.bash_classify import bash_command_is_readonly, segment_program, shell_segments
from ...tools.capabilities import is_write, shell_command_args
from ...context.execution_context import ExecutionContext
from ...core.ports import DispatchAgent
from ...protocol.event_sink import emit
from ...protocol.notices import notice
from ...protocol.tool_call import DOING_ARG, UNPARSED_ARGUMENTS, as_dict, normalize_arguments, written_form
from ...protocol.tool_result import json_error_payload
from ...tool_execution.normalizer import make_hashable
from ...tools.display import clip_doing, tool_arg_preview


@dataclass
class Call:
    """One call the model made, as the dispatcher handles it."""

    name: str
    args: dict
    call_id: str
    # The model's own sentence about the call (DOING_ARG), taken out of the arguments:
    # it is display, and everything downstream — dedup, policy, execution — must see
    # the arguments the tool will actually be given.
    doing: str = ""
    # The call as the model wrote it, description included.
    written: str = ""
    # A synthetic result answering the call instead of running it.
    refused: str | None = None

    @property
    def key(self) -> tuple:
        return (self.name, make_hashable(self.args))


@dataclass
class Admission:
    """A step's calls after the guards: the ones answered here or run, in order, and the
    ones not run at all, each with the reason its tool message will give."""

    calls: list[Call] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def _read_call(agent: DispatchAgent, idx: int, tc: Any) -> Call:
    tc = as_dict(tc)
    fn = as_dict(tc.get("function", {}))
    args = normalize_arguments(fn.get("arguments") or {})
    # The description is taken out into a COPY, never popped in place:
    # `normalize_arguments` hands back the very dict the assistant message holds, and
    # that message is the record of what the model issued — `take_deferred_calls` reads
    # the calls back out of it to resume a deferred step. Taken out before the dedup key,
    # because two calls differing only in their description are the same call.
    doing = ""
    if isinstance(args, dict) and DOING_ARG in args:
        doing = clip_doing(args[DOING_ARG])
        args = {k: v for k, v in args.items() if k != DOING_ARG}
    call_id = tc.get("id") if isinstance(tc.get("id"), str) and tc.get("id") else f"call_{idx}"
    return Call(fn.get("name", ""), args, call_id, doing, written_form(fn))


def admit(tool_calls: list, agent: DispatchAgent, execution_context: ExecutionContext) -> Admission:
    """Read the step's calls and decide, for each, whether it runs."""
    admission = Admission()
    # (name, args) -> the id of the first call issued that way in this step.
    seen: dict[tuple, str] = {}
    # Per-query loop-control state (dedup + spin guards), outside the schema.
    lc = execution_context.bookkeeping.loop_control
    for idx, tc in enumerate(tool_calls):
        call = _read_call(agent, idx, tc)
        if UNPARSED_ARGUMENTS in call.args:
            call.refused = json_error_payload(
                f"The arguments of this {call.name} call are not valid JSON — most likely "
                "the call was cut off at the output limit — so it was not run.",
                hint="Issue the call again, complete. For a large write, split it into "
                     "several smaller calls.",
            )
            emit(notice("call_refused", tool=call.name, why="args_cut"))
            admission.calls.append(call)
            continue
        unknown, known = _unknown_arguments(agent, call)
        if unknown:
            # A server drops what its schema does not name and answers ok: the model
            # then believes a setting was applied that never reached the tool.
            call.refused = json_error_payload(
                f"{call.name} has no parameter {', '.join(unknown)}: the call was not run.",
                hint=(f"Its parameters: {', '.join(known)}. Issue the call again with "
                      "those only." if known else "It takes no parameters."),
            )
            emit(notice("call_refused", tool=call.name, why="unknown_args",
                        args=unknown, detail=_detail(call)))
            admission.calls.append(call)
            continue
        key = call.key
        # Not run, yet answered under its own id — left without one, the history repair
        # paired it by position with the next unanswered result, and the model read
        # another call's outcome as its own.
        if key in seen:
            admission.skipped.append((call.call_id, f"Not run: identical to call {seen[key]} "
                                                    "in this step; its result answers both."))
            continue
        seen[key] = call.call_id
        if is_write(call.name, agent.tool_caps):
            # A write already dispatched earlier in this query (after a nudge, say).
            if key in lc.write_calls:
                admission.skipped.append((call.call_id, "Not run: this exact write was "
                                                        "already applied earlier in this query."))
                continue
            lc.write_calls.add(key)
        elif lc.call_fails.get(key, 0) >= HARD_REPEAT_LIMIT:
            # Hard backstop: an identical non-write call that already failed this often
            # gets feedback instead of spinning to the step ceiling.
            call.refused = _repeat_blocked_payload(call.name, lc.call_fails[key])
            emit(notice("call_refused", tool=call.name, why="repeated_failure",
                        detail=_detail(call)))
        # A run a watcher is already holding answers both of these on its own: asking
        # whether it is done, and spending the turn waiting for it. Refused rather than
        # nudged — the fact is a lookup, not a judgement. Outside the write/non-write
        # branch on purpose (whether a tool writes has nothing to do with whether a run
        # is being watched), and never over a block already decided.
        if call.refused is None:
            watched_key = _asks_whether_a_watched_run_is_done(agent, call.name, call.args)
            if watched_key:
                call.refused = _watched_poll_blocked_payload(watched_key)
                emit(notice("call_refused", tool=call.name, why="already_watched",
                            detail=_detail(call)))
            elif _waits_by_blocking_the_turn(agent, call.name, call.args):
                call.refused = _blocking_wait_payload()
                emit(notice("call_refused", tool=call.name, why="in_turn_wait",
                            detail=_detail(call)))
        admission.calls.append(call)
    return admission


def _detail(call: Call) -> str | None:
    """What a refused call was about, for whoever reads the notice; None when nothing stands out."""
    return tool_arg_preview(call.name, call.args) or None


def _unknown_arguments(agent: DispatchAgent, call: Call) -> tuple[list[str], list[str]]:
    """``(unknown, known)``: the arguments of *call* its tool's schema does not name, and
    the names it does. Nothing unknown for a tool without a schema of named parameters,
    or one that admits more (``additionalProperties``)."""
    for tool in agent.tools or ():
        fn = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(fn, dict) or fn.get("name") != call.name:
            continue
        params = fn.get("parameters")
        if not isinstance(params, dict):
            return [], []
        props = params.get("properties")
        if not isinstance(props, dict) or params.get("additionalProperties"):
            return [], []
        known = [name for name in props if name != DOING_ARG]
        return sorted(k for k in call.args if k not in props), known
    return [], []


# ── Guards for a run something else is already watching ───────────────────────
# Both read the runs the host's watcher holds. In the dispatch, the model's path, not in a
# policy gate: the watcher's own probes call ``agent.run_tool`` directly and must not be refused.


def _asks_whether_a_watched_run_is_done(
    agent: DispatchAgent, name: str, args: dict,
) -> str | None:
    """The job_key this call asks the state of, when a watcher already answers it; else None.

    Compared with the descriptor's ``status_op`` by containment; its ``summary_op`` (a
    progress read) is always allowed.
    """
    for descriptor in agent.host.watched():
        if _op_matches(descriptor.get("summary_op"), name, args):
            return None            # progress, not "are we there yet" — always allowed
        if _op_matches(descriptor.get("status_op"), name, args):
            return job_key_of(descriptor) or "?"
    return None


# Op args that only say where a job is (its files, the campaign it belongs to); a call
# naming the job without them is still a call about that job.
_LOCATORS = frozenset({"run_dir", "campaign"})


def _op_matches(op: Any, name: str, args: dict) -> bool:
    """True when the call *name(args)* is the descriptor op *op*: every identifying arg of
    the op appears in the call with the same value."""
    if not isinstance(op, dict) or op.get("tool") != name:
        return False
    op_args = op.get("args")
    if not isinstance(op_args, dict):
        return False
    return all(args.get(k) == v for k, v in op_args.items() if k not in _LOCATORS)


def reads_progress_of_a_watched_run(agent: DispatchAgent, name: str, args: dict) -> str | None:
    """The job_key whose output this call reads while a watcher holds it, else None.

    Allowed, but the result reminds the model to end its turn rather than poll.
    """
    for descriptor in agent.host.watched():
        if _op_matches(descriptor.get("summary_op"), name, args):
            return job_key_of(descriptor) or "?"
    return None


def watched_progress_note(job_key: str) -> str:
    """Appended to a progress read of a watched run."""
    return (
        f"\n\n[background] Job '{job_key}' is still being watched: you will be resumed "
        "automatically with its results when it finishes, and reading its output again "
        "will not bring that sooner. If there is other useful work in this task, carry "
        "on with it now. If the only thing left is waiting for this run, end your turn "
        "and say what you are waiting for."
    )


def stops_a_watched_run(agent: DispatchAgent, name: str, args: dict) -> str | None:
    """The job_key this call stops, when it is a watched run's ``cancel_op``; else None."""
    for descriptor in agent.host.watched():
        if _op_matches(descriptor.get("cancel_op"), name, args):
            return job_key_of(descriptor) or None
    return None


def _waits_by_blocking_the_turn(agent: DispatchAgent, name: str, args: dict) -> bool:
    """True when this call's command opens with ``sleep`` and then only reads a run a
    watcher holds (fail-open): ``sleep 60; tail <its log>`` is the turn spent on that run.
    A bare ``sleep``, or one before a read of anything else, waits for work of its own."""
    command_args = shell_command_args(name, agent.tool_caps)
    if command_args is None:
        return False
    marks = agent.host.watched_marks()
    if not marks:
        return False
    root = agent.workspace_root or ""
    for arg in command_args:
        command = args.get(arg)
        if not isinstance(command, str) or not command.strip():
            continue
        segments = shell_segments(command, allow_expansion=True)
        if not segments or len(segments) < 2:
            continue
        program = segment_program(list(segments[0].argv))
        if not (program and os.path.basename(program) == "sleep"):
            continue
        reads = segments[1:]
        if all(bash_command_is_readonly(shlex.join(seg.argv)) for seg in reads) and any(
            _names_a_mark(token, marks, root) for seg in reads for token in seg.argv[1:]
        ):
            return True
    return False


def _names_a_mark(token: str, marks: list[str], root: str) -> bool:
    """Whether *token* names one of *marks*: a path at or under a path mark (relative to
    *root* when relative), or an id mark as a whole word of it (``job-42.log`` names 42)."""
    path = os.path.normpath(os.path.join(root, token)) if root else os.path.normpath(token)
    for mark in marks:
        if "/" in mark:
            base = os.path.normpath(mark)
            if path == base or path.startswith(base.rstrip("/") + "/"):
                return True
        elif re.search(rf"(?<![\w]){re.escape(mark)}(?![\w])", token):
            return True
    return False


def _watched_poll_blocked_payload(job_key: str) -> str:
    """Synthetic result for a call asking whether a watched run has finished."""
    return json_error_payload(
        (
            f"Background job '{job_key}' is being watched, so its state was not read. "
            "You will be resumed automatically with its results the moment it finishes."
        ),
        hint=(
            "Do not ask again whether it is done. If there is other useful work in this "
            "task, carry on with it now. If the only thing left is waiting for this run, "
            "end your turn and say what you are waiting for. Reading the run's output "
            "for progress is still available if you need to see how far along it is."
        ),
    )


def _blocking_wait_payload() -> str:
    """Synthetic result for a turn spent waiting on a run something else is watching."""
    return json_error_payload(
        (
            "This command waits on a run that is already being watched for you, so it "
            "was not run. Blocking the turn this way also delays "
            "the completion notice it is waiting for, and any message the user sends "
            "meanwhile."
        ),
        hint=(
            "You will be resumed automatically when the run finishes. If there is other "
            "useful work in this task, carry on with it now. If the only thing left is "
            "waiting, end your turn and say what you are waiting for."
        ),
    )


def _repeat_blocked_payload(tool_name: str, fails: int) -> str:
    """Synthetic tool result returned in place of an over-repeated failing call."""
    return json_error_payload(
        (
            f"This exact call failed {fails} times already and was not retried. "
            "Repeating an identical failing call is blocked."
        ),
        hint=(
            "Do not repeat this call. Either change the approach (different arguments, "
            "a different tool, or resolve the underlying environment/precondition), or "
            "stop and conclude clearly that you cannot proceed and why."
        ),
    )
