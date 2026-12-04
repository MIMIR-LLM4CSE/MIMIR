"""What a refusal tells the model: the violation payload, the evidence it lacks, a path to clarify."""
from __future__ import annotations

from ...context.context_view import ContextView
import json
import logging
import os
import sys
from ...protocol import human_pause
from ...context import known_existing_files
from ...tools.capabilities import EDIT, REMOVE, has_cap
from ...core.ports import PolicyAgent
from ...protocol.tool_result import payload_json


logger = logging.getLogger(__name__)


def _is_interactive_session(agent: PolicyAgent) -> bool:
    """Return True if it is reasonable to prompt the human mid-run."""
    if agent.non_interactive:
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:
        logger.debug("_is_interactive_session: a best-effort step failed and was skipped", exc_info=True)
        return False


def _collect_candidate_paths(path: str, execution_context: ContextView | None) -> list[str]:
    """Collect likely candidate paths related to `path` from execution context."""
    if execution_context is None:
        return []

    target_base = os.path.basename(path).lower()
    known: set[str] = known_existing_files(execution_context)

    similar_by_dir = execution_context.discovery.similar_candidates_by_dir
    if isinstance(similar_by_dir, dict):
        for paths in similar_by_dir.values():
            if isinstance(paths, set):
                known.update(str(x) for x in paths if x)

    candidates = sorted({
        p for p in known
        if os.path.basename(p).lower() == target_base or target_base in p.lower()
    })
    return candidates


def clarify_path(
    *,
    agent: PolicyAgent,
    tool_name: str,
    path: str,
    execution_context: ContextView | None,
) -> str | None:
    """Ask the user to confirm or correct an ambiguous target path.

    Called when a write/delete policy block is caused by an unrecognised path.
    Returns the confirmed path if the user replies, or None to let the violation
    propagate unchanged.
    """
    if not _is_interactive_session(agent):
        return None

    # Limit prompts to path-sensitive file mutation tools. Driven off the live
    # capability registry (EDIT or REMOVE) rather than a hardcoded tool list, so
    # adding/merging/renaming file tools needs no change here. Batch-edit tools
    # (no single `path` arg) never reach this branch — see the caller's path gate.
    registry = agent.tool_caps
    if not (has_cap(tool_name, EDIT, registry) or has_cap(tool_name, REMOVE, registry)):
        return None

    candidates = _collect_candidate_paths(path, execution_context)

    prompt_parts = [f"\n⚠️  Policy check: {tool_name!r} on unconfirmed path '{path}'."]
    if candidates:
        prompt_parts.append("   Similar known paths:")
        for i, c in enumerate(candidates[:5], 1):
            prompt_parts.append(f"     {i}. {c}")
        prompt_parts.append(
            "   Enter a number to select, paste the correct path, or press Enter to cancel: "
        )
    else:
        prompt_parts.append("   Enter the correct path or press Enter to cancel: ")

    try:
        # Waiting on the user, not on the tool (see human_pause): this prompt is
        # raised from inside the tool call it guards.
        with human_pause.human_pause():
            reply = input("\n".join(prompt_parts)).strip()
    except (EOFError, KeyboardInterrupt):
        return None

    if not reply:
        return None

    if reply.isdigit() and candidates:
        idx = int(reply) - 1
        if 0 <= idx < len(candidates):
            return candidates[idx]

    return reply


def violation_kind(violation: str) -> str | None:
    """The ``violation_kind`` a JSON violation declares, or None."""
    try:
        payload = json.loads(violation)
    except ValueError:
        return None
    return payload.get("violation_kind") if isinstance(payload, dict) else None


def enrich_violation_payload(
    *,
    violation: str,
    policy_stage: str,
    execution_context: ContextView | None,
    tool_name: str,
) -> str:
    """Attach metadata to JSON policy violations; keep non-JSON violations untouched."""
    try:
        payload = json.loads(violation)
    except Exception:
        logger.debug("enrich_violation_payload: a best-effort step failed and was skipped", exc_info=True)
        return violation

    if not isinstance(payload, dict):
        return violation

    payload.setdefault("policy_stage", policy_stage)
    payload.setdefault("tool", tool_name)
    if execution_context is not None:
        payload.setdefault("state", execution_context.workflow_state)
    payload.setdefault("status", "error")
    return payload_json(payload)
