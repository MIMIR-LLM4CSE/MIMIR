from __future__ import annotations

import inspect
import json
import logging
import os
from typing import Any

import anyio
from mcp.shared.exceptions import McpError
from mcp.types import CONNECTION_CLOSED

from ...shared.jobs import launched
from ...shared.paths.state import scratch_dir
from ..config import paths
from ..config.models import (
    APPROVED_SCOPES_META,
    CALLER_MODE_META,
    CALLER_MODEL_META,
    GRANTABLE_TOOLS_META,
    GRANTABLE_WRITERS_META,
    SUBAGENT_LEVEL_META,
)
from ..tools.capabilities import (
    CACHEABLE,
    CODE_NAV,
    DELEGATE,
    EDIT,
    JUDGE,
    PLAN_BLOCKED,
    PLAN_READONLY,
    SENSITIVE,
    has_cap,
    is_write,
    names_with_cap,
    target_path_arg,
)
from ..context.checkpoints import Checkpoints
from ..context.execution_context import ExecutionContext, failed_runs, unsettled_runs
from ..context.paths import absolute_workspace_path, is_scratch_path
from ..core.ports import ExecutorAgent
from ..protocol.event_sink import captured_emitter
from ..guardrails.observations import record_tool_observation
from ..guardrails.policy.approval import APPROVAL_MODE_META
from ..guardrails.policy.engine import evaluate_tool_preconditions
from ..guardrails.policy.readonly_exempt import is_readonly_invocation
from ..guardrails.policy.toollist import grantable_tools, grantable_writers
from ..protocol.tool_result import json_error_payload, normalize_tool_content, parse_tool_payload
from . import bash_effect
from .normalizer import make_hashable

logger = logging.getLogger(__name__)

_CONTINUATION_CHUNK = 120
_OUTLINE_HINT_MAX_SYMBOLS = 40
# Symbol kinds that have a body worth reading. The budget is spent in document order, so
# without a filter a Python file's imports and a TypedDict's fields fill all forty slots
# and every function in the file goes unlisted. Spans both backends' vocabularies (LSP
# kind names and ctags kind names).
_OUTLINE_STRUCTURAL_KINDS = frozenset({
    "class", "function", "method", "constructor", "struct", "interface", "enum",
    "type", "typedef", "union", "namespace", "module", "subroutine", "prototype",
    "macro",
})


def _build_continuation_hint(agent: ExecutorAgent, tool_name: str, payload: dict) -> str:
    """A MORE_CONTENT hint when the window the server returned stops short of the file's end."""
    if not payload.get("truncated"):
        return ""
    path = payload.get("path") or ""
    total = payload.get("total_lines")
    next_start = payload.get("next_start_line")
    if not path or not total or not next_start:
        return ""
    next_end = min(int(next_start) + _CONTINUATION_CHUNK - 1, int(total))
    capped = (
        f" At most {payload['line_cap']} lines are returned per call."
        if payload.get("line_cap") else ""
    )
    return (
        f"\n\nMORE_CONTENT: '{os.path.basename(path)}' has {total} lines; you received"
        f" lines {payload.get('start_line')}–{payload.get('end_line')}.{capped}"
        f" Continue with start_line={next_start}, end_line={next_end} — or search for the"
        f" symbol you need instead of walking the file."
    )


async def _build_outline_hint(
    agent: ExecutorAgent, tool_name: str, payload: dict, execution_context: ExecutionContext | None,
) -> str:
    """A symbol map of the file a truncated read showed a slice of (once per file per query)."""
    if execution_context is None or not payload.get("truncated"):
        return ""
    path = payload.get("path") or ""
    if not path or not agent.is_code_filepath(path):
        return ""
    outline_tools = sorted(names_with_cap(CODE_NAV, agent.tool_caps))
    if not outline_tools:
        return ""

    counts = execution_context.nudges.nudge_counts
    key = f"outline_hint:{agent.normalize_workspace_path(path)}"
    if not isinstance(counts, dict) or counts.get(key):
        return ""
    counts[key] = 1

    try:
        # No execution_context: this call is the machine's, not the model's, and
        # read_files/checked_paths are discovery *evidence* the gates count. An
        # annotation must not clear a gate on the model's behalf.
        result = await agent.run_tool(outline_tools[0], {"path": path}, execution_context=None)
        symbols = (parse_tool_payload(result) or {}).get("symbols") or []
    except Exception:
        logger.debug("_build_outline_hint: a best-effort step failed and was skipped", exc_info=True)
        return ""
    if not symbols:
        return ""

    named = [s for s in symbols if s.get("name") and s.get("line")]
    structural = [s for s in named if s.get("kind") in _OUTLINE_STRUCTURAL_KINDS]
    # Kind alone does not separate a definition from an import: a language server reports
    # `from typing import Iterable` as a class, because that is what Iterable is. What
    # separates them is a body — an import spans its own single line.
    with_body = [s for s in structural if int(s.get("end_line") or 0) > int(s["line"])]
    # A backend that reports neither ends nor usable kinds still gets a map.
    listable = with_body or structural or named
    listed = ", ".join(
        f"{s.get('name')}:{s.get('line')}"
        + (f"-{s['end_line']}" if int(s.get("end_line") or 0) > int(s.get("line") or 0) else "")
        for s in listable[:_OUTLINE_HINT_MAX_SYMBOLS]
    )
    if not listed:
        return ""
    hidden = len(listable) - _OUTLINE_HINT_MAX_SYMBOLS
    more = f" (+{hidden} more)" if hidden > 0 else ""
    return (
        f"\n\nOUTLINE: symbols defined in '{os.path.basename(path)}', as name:start-end"
        f" (end omitted where the backend does not report one) — read the whole span of"
        f" the one you need in a single call, instead of paging toward its end a few"
        f" lines at a time."
        f"\n{listed}{more}"
    )


def _build_verdict_due_hint(
    agent: ExecutorAgent, execution_context: ExecutionContext | None, before: set[str],
) -> str:
    """A VERDICT_DUE line on the result of a call that left an unjudged run, naming the judge tool."""
    if execution_context is None:
        return ""
    opened = sorted(set(unsettled_runs(execution_context)) - before)
    if not opened:
        return ""
    tool = sorted(names_with_cap(JUDGE, agent.tool_caps))
    if not tool:
        return ""
    return (
        f"\n\nVERDICT_DUE: exit 0 says this reached its end, not that its answer is"
        f" right, and nothing downstream can read this output for you. If it showed"
        f" something worth recording, report it with {tool[0]} (run=\"{opened[0]}\"),"
        f" naming the number, message or behaviour you read it from. If it settles"
        f" nothing — a trivial command, a check whose exit code was the whole finding —"
        f" moving on without one is fine."
    )


def _build_imputation_hint(
    agent: ExecutorAgent, execution_context: ExecutionContext | None, before: set[str],
) -> str:
    """An IMPUTATION_DUE line when this call left a run red for the first time.

    A red exit does not say whose fault it was; asked on the failing result, where the model
    decides what to do about it.
    """
    if execution_context is None:
        return ""
    opened = sorted(set(failed_runs(execution_context)) - before)
    if not opened:
        return ""
    tool = sorted(names_with_cap(JUDGE, agent.tool_caps))
    if not tool:
        return ""
    return (
        f"\n\nIMPUTATION_DUE: this failed, which says nothing about whose fault it is."
        f" If the cause is in the change, fix it and re-run. If it is a prerequisite this"
        f" environment does not have — a build to configure, a package, a dataset, an"
        f" allocation — say so with {tool[0]} (verdict=\"blocked\", run=\"{opened[0]}\")"
        f" and move on: that is a complete ending, not a failure to report, and it costs"
        f" you no retry budget."
    )


def _path_stamp(agent: ExecutorAgent, arguments: dict) -> tuple | None:
    """``(mtime_ns, size)`` of the file this call names, or ``None``: what keeps the read cache honest."""
    raw = arguments.get("path") or arguments.get("filepath") or ""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        st = os.stat(absolute_workspace_path(agent.normalize_workspace_path(raw) or raw))
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _fork_base_stem(stem: str) -> str:
    """*stem* minus a trailing ``_<word>`` (kept only if three characters or more remain), or ""."""
    base, sep, _suffix = stem.rpartition("_")
    return base if sep and len(base) >= 3 else ""


def _build_fork_hint(
    agent: ExecutorAgent, tool_name: str, arguments: dict, result: str,
    execution_context: ExecutionContext | None,
    require_edit_cap: bool = True,
) -> str:
    """Flag a write that duplicates an existing file, or a probe outside the scratchpad.

    An annotation, once per query, said while the cheap repair is one call away.
    ``require_edit_cap=False`` for the shell path, which observed the file's creation.
    """
    if execution_context is None:
        return ""
    if require_edit_cap and not has_cap(tool_name, EDIT, agent.tool_caps):
        return ""
    counts = execution_context.nudges.nudge_counts
    if not isinstance(counts, dict) or counts.get("fork_hint"):
        return ""
    path = agent.normalize_workspace_path(arguments.get("path") or "")
    if not path or is_scratch_path(path):
        return ""
    try:
        payload = json.loads(result)
    except Exception:
        logger.debug("_build_fork_hint: a best-effort step failed and was skipped", exc_info=True)
        return ""
    # Only a *new* file can be a fork; rewriting one in place is the behaviour we want.
    if not isinstance(payload, dict) or payload.get("operation") != "created":
        return ""

    stem, _ext = os.path.splitext(os.path.basename(path))
    parent = os.path.dirname(path)
    # This agent's scratchpad, named by its own session: the hint compares where the
    # file landed against where *this* conversation's throwaway work belongs, and the
    # active-session pointer would hand a concurrent session another one's directory.
    scratch = scratch_dir(paths.STATE_DIR, agent.session_id)

    base = _fork_base_stem(stem)
    if base:
        for other in sorted(execution_context.edits.dirty_written_files or ()):
            if other == path or os.path.dirname(other) != parent:
                continue
            if os.path.splitext(os.path.basename(other))[0] == base:
                counts["fork_hint"] = 1
                return (
                    f"\n\nFORK_SUSPECTED: '{os.path.basename(path)}' reads as a second copy"
                    f" of '{os.path.basename(other)}', written earlier in this query. If it"
                    f" supersedes that file, edit it in place and delete what it replaces —"
                    f" leaving both makes the working copy ambiguous. If it is a check you"
                    f" only need while working, it belongs in your scratchpad ({scratch})."
                )

    is_probe_name = stem.startswith("test_") or stem.endswith("_test")
    in_tests_dir = "tests" in parent.split(os.sep)
    if is_probe_name and not in_tests_dir:
        counts["fork_hint"] = 1
        return (
            f"\n\nPROBE_PLACEMENT: '{os.path.basename(path)}' is named like a check but"
            f" sits outside a tests/ directory. A check worth keeping goes in the"
            f" project's test directory; one you only need while working belongs in your"
            f" scratchpad ({scratch}), where it is not reported as produced work."
        )
    return ""


async def run_post_write_validation(
    agent: ExecutorAgent,
    tool_name: str,
    arguments: dict[str, Any],
    execution_context: ExecutionContext | None,
) -> str:
    """The AUTO_VALIDATION annotation for a write by an EDIT tool, or "" (best-effort).

    Separate so a caller can run it outside the write's timeout budget.
    """
    target_path = agent.normalize_workspace_path(arguments.get("path"))
    if not (has_cap(tool_name, EDIT, agent.tool_caps) and target_path):
        return ""
    try:
        auto_validation = await agent.auto_validate_written_file(target_path, execution_context)
    except Exception:
        logger.debug("run_post_write_validation: a best-effort step failed and was skipped", exc_info=True)
        return ""
    if auto_validation:
        return "\n\nAUTO_VALIDATION\n" + auto_validation
    return ""


async def run_post_tool_annotations(
    agent: ExecutorAgent,
    tool_name: str,
    arguments: dict[str, Any],
    result: str,
    execution_context: ExecutionContext | None,
) -> str:
    """Everything appended to a successful result: the built-in annotation, then the hooks.

    A hook that fails is skipped.
    """
    text = await run_post_write_validation(agent, tool_name, arguments, execution_context)
    for rule in agent.extensions.post_tool_rules():
        try:
            produced = rule.run(agent, tool_name, arguments, result + text, execution_context)
            if inspect.isawaitable(produced):
                produced = await produced
        except Exception:
            logger.debug("run_post_tool_annotations: a best-effort step failed and was skipped", exc_info=True)
            continue
        if produced:
            text += str(produced)
    return text


def _make_subagent_progress_cb(call_id: str):
    """Turn a delegating tool's progress notifications into events under its row, or None.

    None without a row id or a bound front-end.
    """
    # Captured here, not read inside the callback: the callback runs on the session's
    # receive loop, a task started at connect time whose context predates the sink.
    emit_event = captured_emitter()
    if not call_id or emit_event is None:
        return None

    async def _on_progress(progress: float, total: float | None, message: str | None) -> None:
        # Runs on the session's receive loop: parse, emit, return. Anything slow here
        # stalls every response on that session.
        try:
            payload = json.loads(message or "")
        except Exception:
            logger.debug("_on_progress: a best-effort step failed and was skipped", exc_info=True)
            return
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return
        kind = payload.get("t")
        # Child call ids come from the child's own model ("c1", "c2"), so siblings
        # collide — namespace them under the parent's row id.
        child_id = f"{call_id}:{payload.get('i', '')}"
        if kind == "tc":
            emit_event({
                "type": "subagent_event", "kind": "tool_call", "parent_id": call_id,
                "id": child_id, "name": payload.get("n", ""),
                "label": payload.get("l", ""), "detail": payload.get("d", ""),
                # `tool_kind`, not `kind`: this event's own `kind` already says which
                # half of the child's activity it carries.
                "tool_kind": payload.get("k", ""), "doing": payload.get("w", ""),
            })
        elif kind == "tr":
            emit_event({
                "type": "subagent_event", "kind": "tool_result", "parent_id": call_id,
                "id": child_id, "ok": bool(payload.get("ok")),
                "summary": payload.get("s", ""), "duration_ms": payload.get("ms"),
                "target": payload.get("f"),
            })
        elif kind == "end":
            emit_event({
                "type": "subagent_event", "kind": "end", "parent_id": call_id,
                "dropped": payload.get("dropped", 0),
            })
        elif kind == "hb":
            # The child is in a model turn: nothing to show as a row, but the row that
            # spawned it would otherwise be indistinguishable from a hung call.
            emit_event({
                "type": "subagent_event", "kind": "heartbeat", "parent_id": call_id,
                "waiting_secs": payload.get("s", 0),
            })

    return _on_progress


async def execute_tool_call(
    *,
    agent: ExecutorAgent,
    tool_name: str,
    arguments: dict[str, Any],
    execution_context: ExecutionContext | None = None,
    run_auto_validation: bool = True,
    call_id: str = "",
    record_observations: bool = True,
) -> str:
    """Run the policy-and-execution pipeline for one tool call.

    ``run_auto_validation`` False lets the dispatcher validate under its own budget;
    ``call_id`` is the UI row a verdict will badge; ``record_observations`` False is for the
    client's own calls (a watcher's poll), still gated but not credited to the agent.
    """
    evaluation = evaluate_tool_preconditions(
        agent=agent,
        tool_name=tool_name,
        arguments=arguments,
        execution_context=execution_context,
    )
    if evaluation.violation is not None:
        return evaluation.violation

    tool_name = evaluation.tool_name
    arguments = evaluation.arguments
    execution_context = evaluation.execution_context

    # Serve read-only tool calls from the per-query cache.
    cache: dict = agent.turn.tool_cache
    cache_key: tuple | None = None
    cache_stamp: tuple | None = None
    if has_cap(tool_name, CACHEABLE, agent.tool_caps):
        cache_key = (tool_name, make_hashable(arguments))
        cache_stamp = _path_stamp(agent, arguments)
        hit = cache.get(cache_key)
        if hit is not None:
            cached_text, cached_stamp = hit
            if cached_stamp == cache_stamp:
                return cached_text
            # The file moved under us — a write that went around the edit tools (a
            # shell redirect, a script, the user's own editor). Fall through and read
            # it again rather than answer from a copy that is now wrong.
            del cache[cache_key]

    # In batch mode, snapshot the target file before the first write so we can
    # produce a diff and revert if the user rejects the batch at the end of turn.
    if agent.approvals.batch_mode:
        path = agent.normalize_workspace_path(
            target_path_arg(tool_name, arguments, agent.tool_caps))
        if path:
            agent.approvals.batch.record_snapshot(path)
    # Whatever the mode, a write is kept for a rewind to the message that led to it.
    checkpoints = Checkpoints.of(agent.session_id) if record_observations else None
    written_target = ""
    if checkpoints is not None and is_write(tool_name, agent.tool_caps):
        written_target = agent.normalize_workspace_path(
            target_path_arg(tool_name, arguments, agent.tool_caps))
        if written_target:
            checkpoints.note_before(written_target)

    if tool_name not in agent.tool_owner:
        available = sorted(agent.tool_owner.keys())
        return json_error_payload(
            f"Unknown tool '{tool_name}'. This tool does not exist.",
            available_tools=available,
        )
    session = agent.sessions[agent.tool_owner[tool_name]]
    # Taken before the call and read after it: a shell write is the one mutation in the
    # system that returns no diff, so what it did has to be observed rather than
    # reported. Returns None for a read-only command, and never raises.
    effect_probe = bash_effect.capture(agent, tool_name, arguments, execution_context)
    # The progress callback costs nothing when a server never reports. The approval mode and
    # the model ride on every call: a server that spawns a sub-agent needs both, and its own
    # environment is frozen at spawn.
    call_meta: dict[str, Any] = {APPROVAL_MODE_META: agent.approvals.approval_mode,
                 CALLER_MODEL_META: agent.model}
    if has_cap(tool_name, DELEGATE, agent.tool_caps):
        # Only the delegation channel gets these, and only because it hands them on:
        # what the caller may grant a child, and the mode that set of tools was
        # computed under. Sent per call rather than declared once, because both move
        # with the user (a mode switch, a server toggled off) while the server that
        # spawns the child keeps the environment it started with.
        granted = grantable_tools(agent)
        call_meta[GRANTABLE_TOOLS_META] = granted
        call_meta[GRANTABLE_WRITERS_META] = grantable_writers(agent, granted)
        call_meta[CALLER_MODE_META] = agent.mode
        call_meta[APPROVED_SCOPES_META] = agent.approvals.scopes_for(granted)
        call_meta[SUBAGENT_LEVEL_META] = agent.subagent_level
    try:
        result = await session.call_tool(
            tool_name, arguments, progress_callback=_make_subagent_progress_cb(call_id),
            meta=call_meta)
    except Exception as exc:  # noqa: BLE001 — only a dead server is handled here
        if not server_gone(exc):
            raise
        owner = agent.tool_owner[tool_name]
        if not await agent.restart_server(owner):
            raise  # the dispatch says the server is gone for good
        if not _safe_to_resend(tool_name, arguments, agent.tool_caps):
            return json_error_payload(
                f"The '{owner}' server stopped during this call and was started again. "
                "Whether the call took effect is unknown: check its effect (read the "
                "file, list the runs) before making it again.")
        result = await agent.sessions[owner].call_tool(
            tool_name, arguments, progress_callback=_make_subagent_progress_cb(call_id),
            meta=call_meta)
    pictures: list[dict] = []
    normalized = normalize_tool_content(result, pictures)
    if pictures and execution_context is not None and call_id:
        execution_context.bookkeeping.held_images[call_id] = pictures

    if written_target and checkpoints is not None:
        checkpoints.note_written(written_target)

    runs_before = set(unsettled_runs(execution_context)) if execution_context else set()
    failed_before = set(failed_runs(execution_context)) if execution_context else set()
    if record_observations:
        record_tool_observation(agent, tool_name, arguments, normalized, execution_context, call_id)

    # Invalidate cached reads for a path when it has just been written.
    if has_cap(tool_name, EDIT, agent.tool_caps):
        written_path = agent.normalize_workspace_path(arguments.get("path") or "")
        if written_path:
            stale = [k for k in cache if has_cap(k[0], CACHEABLE, agent.tool_caps) and written_path in str(k)]
            for k in stale:
                del cache[k]

    # The tool's own payload, before any annotation is appended to it: the hints below
    # that read it as JSON must not be handed a blob with earlier hints already on it.
    payload_text = normalized

    payload_dict = parse_tool_payload(payload_text) or {}
    normalized += _build_continuation_hint(agent, tool_name, payload_dict)
    normalized += await _build_outline_hint(agent, tool_name, payload_dict, execution_context)

    normalized += _build_verdict_due_hint(agent, execution_context, runs_before)
    normalized += _build_imputation_hint(agent, execution_context, failed_before)

    normalized += _build_fork_hint(agent, tool_name, arguments, payload_text, execution_context)
    # Not for a run that is still going: the probe was taken before the command
    # started and would report the disk halfway through a build. An effect that has
    # not finished happening is not an effect to annotate.
    if not launched(payload_dict):
        if checkpoints is not None:
            bash_effect.keep_originals(effect_probe, checkpoints)
        normalized += bash_effect.report(effect_probe)
        # A file created by the shell is a fork candidate exactly like one created by
        # the edit tool — `cp solver.py solver.py.bak` was the observed case. The probe
        # already knows what appeared, so this reuses the existing rule instead of
        # adding one.
        for created in bash_effect.created_paths(effect_probe):
            normalized += _build_fork_hint(
                agent, tool_name, {"path": created},
                json.dumps({"operation": "created"}), execution_context,
                require_edit_cap=False,
            )

    # Cached with its annotations, stamped with the state of the file it read. The
    # annotations are part of the answer: cached without them, a repeat of the same
    # read came back missing the very lines telling it where to resume.
    if cache_key is not None:
        cache[cache_key] = (normalized, cache_stamp)

    # Auto-validation is advisory and runs AFTER the write has already succeeded
    # (the file is on disk). When the dispatcher opts out (run_auto_validation=
    # False) it runs the same ladder itself under a separate timeout budget, so a
    # slow validator can never cancel the completed write; every other caller keeps
    # it inline. Either way it is best-effort — see run_post_write_validation.
    if run_auto_validation:
        normalized += await run_post_tool_annotations(
            agent, tool_name, arguments, normalized, execution_context
        )

    return normalized


def server_gone(exc: BaseException) -> bool:
    """Whether *exc* says a tool's server process is gone, not that the tool failed."""
    if isinstance(exc, McpError):
        return exc.error.code == CONNECTION_CLOSED
    return isinstance(exc, (anyio.ClosedResourceError, anyio.BrokenResourceError,
                            anyio.EndOfStream))

def _safe_to_resend(tool_name: str, arguments: dict, caps: Any) -> bool:
    """Whether running *tool_name* twice changes nothing a single run would not."""
    if has_cap(tool_name, PLAN_BLOCKED, caps) or has_cap(tool_name, SENSITIVE, caps):
        return False
    if has_cap(tool_name, PLAN_READONLY, caps):
        return is_readonly_invocation(tool_name, arguments, caps)
    return not is_write(tool_name, caps)

