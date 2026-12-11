"""When each nudge is due: pure reads of the execution_context blackboard.

Verification predicates check reality and apply at every enforcement level; guidance
predicates are a reasoning aid, gated by enforcement and mode through ``tiers``.
"""
from __future__ import annotations

from ...context.context_view import ContextView
import os
from collections.abc import Mapping
from typing import Any
from ..workflow import (
    every_pending_check_spent,
    handback_required,
    has_pending_validation,
    repairable_pending_paths,
    unhonoured_commitments,
)
from ...context.execution_context import (
    failed_runs,
    known_existing_files,
    nudge_count,
)
from ..verification.builtin_check import builtin_check_failures
from ...config.limits import (
    NUDGE_MAX_ENV_CLEANUP,
    NUDGE_MAX_ENV_RESOLUTION,
    NUDGE_MAX_ERROR_RECOVERY,
    NUDGE_MAX_UNFINISHED_PLAN,
    NUDGE_MAX_UNWATCHED_RUN,
    NUDGE_MAX_VALIDATION,
    STUCK_REPAIR_AFTER,
)
from .tiers import guidance_enabled


def untested_edited_sources(execution_context: ContextView) -> list[tuple[str, str]]:
    """``[(source, test)]``: edited Python sources whose ``test_<stem>.py`` exists and did not run."""
    dirty = execution_context.edits.dirty_written_files or set()
    edited_sources = [
        p for p in dirty
        if p.endswith(".py")
        and not (os.path.basename(p).startswith("test_") or os.path.basename(p).endswith("_test.py"))
    ]
    if not edited_sources:
        return []

    known = known_existing_files(execution_context)
    tests_run = execution_context.execution.tests_run or set()
    known_by_base: dict[str, str] = {os.path.basename(p): p for p in known}

    pairs: list[tuple[str, str]] = []
    for src in sorted(edited_sources):
        stem = os.path.basename(src)[:-3]  # strip .py
        for cand in (f"test_{stem}.py", f"{stem}_test.py"):
            test_path = known_by_base.get(cand)
            if test_path and test_path not in tests_run and test_path not in dirty:
                pairs.append((src, test_path))
                break
    return pairs


def needs_incomplete_finalization(execution_context: ContextView, *, waiting: bool = False) -> bool:
    """Whether an answer given now leaves the work unfinished.

    *waiting*: a run still going resumes the work when it ends, so the steps left open
    are the next turn's, not a gap of this one. Every other gap counts as it stands.
    """
    # Open steps on the model's own checklist first, once the turn has started on it:
    # validation alone says nothing about steps never started.
    if not waiting and unhonoured_commitments(execution_context):
        return True

    # The user's refusals reached the hand-back: the work they block is left undone.
    if handback_required(execution_context):
        return True

    # When the auto-escape fired (all files validated or budget-exhausted),
    # finalize_incomplete_answer will already describe residual risk clearly.
    if every_pending_check_spent(execution_context):
        return False

    # Only the check axis blocks. `workflow_state` is steering, not evidence: reading it
    # here would make the recommended axes mandatory; what a run left open, and what a
    # refusal skipped, the completion report states.
    return has_pending_validation(execution_context)


def first_failing_edit_path(execution_context: ContextView) -> str | None:
    """First path with at least one recorded consecutive edit failure, else None.

    Keyed on the per-file failure streak (any patch), so it reflects a model that keeps
    trying differently-anchored edits on the same file, not just identical retries.
    """
    return next((path for path, failures in execution_context.edits.edit_failures.items()
                 if failures.streak >= 1), None)


def should_nudge_validation(execution_context: ContextView) -> bool:
    """The built-in check rejected a file, and there is budget left to repair it.

    Verification layer, every level: the one obligation ``needs_incomplete_finalization``
    blocks on. Triggered by a finding, never by a pending file.
    """
    return (
        bool(builtin_check_failures(execution_context))
        and nudge_count(execution_context, "validation") < NUDGE_MAX_VALIDATION
        and bool(repairable_pending_paths(execution_context))
    )


def should_nudge_error_recovery(execution_context: ContextView) -> bool:
    """Budget left and at least one file is stuck in a repeated edit failure."""
    return (
        nudge_count(execution_context, "error_recovery") < NUDGE_MAX_ERROR_RECOVERY
        and first_failing_edit_path(execution_context) is not None
    )


def worst_failing_run(execution_context: ContextView) -> Mapping[str, Any]:
    """The failing run retried most often, ``{}`` when none failed."""
    runs = failed_runs(execution_context).values()
    return max(runs, key=lambda r: int(r.get("failures", 0)), default={})


def worst_run_failure_streak(execution_context: ContextView) -> int:
    """How many times the most-retried failing command has failed (derived, never stored)."""
    return int(worst_failing_run(execution_context).get("failures", 0))


def should_nudge_stuck_repair(execution_context: ContextView) -> bool:
    """One command has failed ``STUCK_REPAIR_AFTER`` times: said once, as a fact."""
    return (
        nudge_count(execution_context, "stuck_repair") < 1
        and worst_run_failure_streak(execution_context) >= STUCK_REPAIR_AFTER
    )


def should_nudge_unfinished_plan(execution_context: ContextView, *, waiting: bool = False) -> bool:
    """Budget left, the turn committed to something, and its checklist has open steps.

    Verification layer: the evidence is ``- [ ]`` lines the model wrote. False with no
    checklist, never on a discovery-only turn, nor while *waiting* on a run that resumes
    the work: the model was told to end its turn there.
    """
    return (
        not waiting
        and nudge_count(execution_context, "unfinished_plan") < NUDGE_MAX_UNFINISHED_PLAN
        and unhonoured_commitments(execution_context)
    )


def should_nudge_env_resolution(
    execution_context: ContextView, *, level: str, active_mode: str
) -> bool:
    """A check/run failed for a missing module and envs were not enumerated yet."""
    return (
        guidance_enabled("env_resolution", enforcement=level, active_mode=active_mode)
        and bool(execution_context.env.unresolved_modules)
        and not execution_context.env.env_probed
        and nudge_count(execution_context, "env_resolution") < NUDGE_MAX_ENV_RESOLUTION
    )


def should_nudge_env_cleanup(
    execution_context: ContextView, *, level: str, active_mode: str
) -> bool:
    """The agent mutated the environment and is now concluding — offer cleanup."""
    return (
        guidance_enabled("env_cleanup", enforcement=level, active_mode=active_mode)
        and bool(execution_context.env.env_mutations)
        and execution_context.workflow_state == "conclude"
        and nudge_count(execution_context, "env_cleanup") < NUDGE_MAX_ENV_CLEANUP
    )


def should_nudge_unwatched_run(
    execution_context: ContextView, *, level: str, active_mode: str
) -> bool:
    """A scheduler listed work of the user's that no record covers, and the turn is concluding.

    The last moment the record can still be written.
    """
    return (
        guidance_enabled("unwatched_run", enforcement=level, active_mode=active_mode)
        and bool(execution_context.execution.unwatched_runs)
        and execution_context.workflow_state == "conclude"
        and nudge_count(execution_context, "unwatched_run") < NUDGE_MAX_UNWATCHED_RUN
    )

