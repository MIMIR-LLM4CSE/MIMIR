"""The nudge cascade: at most one reminder per step, verification before guidance."""
from __future__ import annotations

from ...context.context_view import ContextView
from ...context.execution_context import ExecutionContext
import logging
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from .messages import (
    env_cleanup_nudge_message,
    env_resolution_nudge_message,
    error_recovery_nudge_message,
    stuck_repair_nudge_message,
    regression_nudge_message,
    unexercised_code_nudge_message,
    unfinished_plan_nudge_message,
    unwatched_run_nudge_message,
    validation_nudge_message,
)
from ...config.models import resolve_enforcement
from ...config.limits import (
    EXERCISE_BUDGET,
)
from ...core.ports import NudgeAgent
from ..workflow import required_unchecked_steps
from .exercise import exercise_route, should_nudge_regression, should_nudge_unexercised_code
from .predicates import (
    first_failing_edit_path,
    should_nudge_env_cleanup,
    should_nudge_env_resolution,
    should_nudge_error_recovery,
    should_nudge_stuck_repair,
    should_nudge_unfinished_plan,
    should_nudge_unwatched_run,
    should_nudge_validation,
    untested_edited_sources,
    worst_failing_run,
)
from .reminders import inject_reminder


logger = logging.getLogger(__name__)


def _fire_nudge(
    execution_context: ExecutionContext,
    messages: list[dict[str, Any]],
    category: str,
    content: str,
    budget_key: str = "",
) -> bool:
    """Count the nudge under *budget_key* (else its category), append it, and return True."""
    counts = execution_context.nudges.nudge_counts
    key = budget_key or category
    counts[key] = counts.get(key, 0) + 1
    logger.debug("nudge fired: category=%s budget=%s count=%d", category, key, counts[key])
    inject_reminder(messages, content, category=category,
                    execution_context=execution_context)
    return True


def maybe_append_nudge(
    *,
    agent: NudgeAgent,
    query: str,
    active_mode: str,
    execution_context: ExecutionContext,
    messages: list[dict[str, Any]],
) -> bool:
    """Append at most one nudge: verification before guidance, core rows before packs.

    Verification checks reality and runs at every level; guidance is skipped at "off" and
    filtered at "light" by ``tiers.GUIDANCE_BY_LEVEL_MODE`` (docs/POLICY.md, "Nudge cascade").
    """
    level = resolve_enforcement(agent)
    for layer in ("verification", "guidance"):
        # Guidance nudges are a weak-model compatibility shim — skipped entirely when
        # the model's enforcement level is "off", core and application alike.
        if layer == "guidance" and level == "off":
            break
        for nudge in _cascade(agent, layer):
            if not nudge.fires(agent, query, active_mode, execution_context, level):
                continue
            content = nudge.text(agent, execution_context)
            if content.strip():
                return _fire_nudge(execution_context, messages, nudge.name, content,
                                   nudge.budget_key)
    _log_no_nudge(execution_context, level=level, active_mode=active_mode)
    return False


def nudge_pending(
    *,
    agent: NudgeAgent,
    query: str,
    active_mode: str,
    execution_context: ContextView,
) -> bool:
    """True if :func:`maybe_append_nudge` would fire now; predicates only, no side effect.

    Read before the model call, so a turn a nudge will send back is held off the screen.
    A row whose render comes back empty still counts as pending.
    """
    level = resolve_enforcement(agent)
    layers = ("verification",) if level == "off" else ("verification", "guidance")
    return any(nudge.fires(agent, query, active_mode, execution_context, level)
               for layer in layers for nudge in _cascade(agent, layer))


def _log_no_nudge(
    execution_context: ContextView,
    *,
    level: str,
    active_mode: str,
) -> None:
    """Log, at debug level, the state the predicates read on a turn where nothing fired."""
    if not logger.isEnabledFor(logging.DEBUG):
        return
    logger.debug(
        "no nudge: level=%s mode=%s state=%s mutated=%s counts=%s",
        level,
        active_mode,
        execution_context.workflow_state,
        bool(execution_context.edits.code_mutation_started),
        execution_context.nudges.nudge_counts,
    )


class Nudge(Protocol):
    """What the cascade asks of a nudge, built-in (``CoreNudge``) or a pack's
    (``NudgeRule``)."""

    @property
    def name(self) -> str: ...      # nudge_counts category and toggle key

    @property
    def layer(self) -> str: ...     # "verification" | "guidance"

    @property
    def budget_key(self) -> str: ...

    def fires(self, agent: NudgeAgent, query: str, mode: str, ec: ContextView,
              level: str) -> bool: ...

    def text(self, agent: NudgeAgent, ec: ContextView) -> str: ...


def _enabled(agent: NudgeAgent, name: str) -> bool:
    return agent.toggles.enabled("nudge", name)


def _cascade(agent: NudgeAgent, layer: str) -> list[Nudge]:
    """The enabled nudges of *layer*, in the order they are tried: the core table, then
    the packs, so a built-in reality check always wins over an application's."""
    nudges: list[Nudge] = [n for n in CORE_NUDGES if n.layer == layer]
    nudges += agent.extensions.nudge_rules(layer)
    return [n for n in nudges if _enabled(agent, n.name)]


def maybe_inject_env_resolution(
    *,
    agent: NudgeAgent,
    active_mode: str,
    execution_context: ExecutionContext,
    messages: list[dict[str, Any]],
) -> bool:
    """Fire the env-resolution nudge right after the failing call: the one place it speaks."""
    if not _enabled(agent, "env_resolution"):
        return False
    level = resolve_enforcement(agent)
    if level == "off":
        return False
    if not should_nudge_env_resolution(
        execution_context, level=level, active_mode=active_mode
    ):
        return False
    return _fire_nudge(
        execution_context, messages, "env_resolution",
        env_resolution_nudge_message(execution_context),
    )


# The built-in nudges, as an ordered table of the same shape as a pack's ``NudgeRule``.
# Verification rows check reality and run at every enforcement level; guidance rows
# carry their enforcement/mode gate in their predicate (``tiers.guidance_enabled``).
# Order is priority: the first row of the layer that fires is the one sent. Each
# predicate also holds its per-category cap. A new built-in nudge is one row plus its
# predicate.
@dataclass(frozen=True)
class CoreNudge:
    name: str        # nudge_counts category / toggle key
    layer: str       # "verification" | "guidance"
    should_fire: Callable[[NudgeAgent, str, str, ContextView, str], bool]  # (agent, query, mode, ec, level)
    render: Callable[[NudgeAgent, ContextView], str]                       # (agent, ec) -> text
    budget_key: str = ""  # counter charged when rows ration a shared budget; default = name

    # Per-category caps and (for guidance) the enforcement/mode gate live inside each
    # row's ``should_fire``, so the row answers the cascade's interface directly.

    def fires(self, agent: NudgeAgent, query: str, mode: str, ec: ContextView, level: str) -> bool:
        return self.should_fire(agent, query, mode, ec, level)

    def text(self, agent: NudgeAgent, ec: ContextView) -> str:
        return str(self.render(agent, ec) or "")


CORE_NUDGES: tuple[CoreNudge, ...] = (
    # ── Verification (reality checks; always run, independent of enforcement) ──
    # The client already attaches a structured failure diagnosis automatically, so
    # the model does not need to request one itself — just steer it to re-read.
    CoreNudge(
        "error_recovery", "verification",
        lambda agent, query, mode, ec, level: should_nudge_error_recovery(ec),
        lambda agent, ec: error_recovery_nudge_message(first_failing_edit_path(ec) or ""),
    ),
    CoreNudge(
        "stuck_repair", "verification",
        lambda agent, query, mode, ec, level: should_nudge_stuck_repair(ec),
        lambda agent, ec: stuck_repair_nudge_message(worst_failing_run(ec)),
    ),
    # The one required advisory row (an unchecked modified file blocks the conclusion), yet
    # after `stuck_repair`: a model circling a failure is not stuck on finishing its checks.
    CoreNudge(
        "validation", "verification",
        lambda agent, query, mode, ec, level: should_nudge_validation(ec),
        lambda agent, ec: validation_nudge_message(ec),
    ),
    CoreNudge(
        "regression", "verification",
        lambda agent, query, mode, ec, level: should_nudge_regression(ec),
        lambda agent, ec: regression_nudge_message(untested_edited_sources(ec)),
        budget_key=EXERCISE_BUDGET,
    ),
    # Between them by design: `regression` covers an edit whose tests already exist,
    # this one the change that has no run at all behind it.
    CoreNudge(
        "unexercised", "verification",
        lambda agent, query, mode, ec, level: should_nudge_unexercised_code(agent, ec),
        lambda agent, ec: unexercised_code_nudge_message(
            sorted(ec.edits.dirty_written_files or ()), exercise_route(agent, ec)[0]),
        budget_key=EXERCISE_BUDGET,
    ),
    CoreNudge(
        "unfinished_plan", "verification",
        lambda agent, query, mode, ec, level: should_nudge_unfinished_plan(
            ec, waiting=agent.host.awaits_run()),
        lambda agent, ec: unfinished_plan_nudge_message(required_unchecked_steps(ec)),
    ),
    # ── Guidance (reasoning shim; each predicate owns its enforcement/mode gate) ──
    CoreNudge(
        "env_cleanup", "guidance",
        lambda agent, query, mode, ec, level: should_nudge_env_cleanup(ec, level=level, active_mode=mode),
        lambda agent, ec: env_cleanup_nudge_message(ec),
    ),
    CoreNudge(
        "unwatched_run", "guidance",
        lambda agent, query, mode, ec, level: should_nudge_unwatched_run(ec, level=level, active_mode=mode),
        lambda agent, ec: unwatched_run_nudge_message(ec),
    ),
)
