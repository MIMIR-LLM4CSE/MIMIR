"""What the model said it would do this turn, and the checklist steps still open."""
from __future__ import annotations

from ...context.context_view import ContextView
from ...context.todo import load_todo_items
from ...context.execution_context import (
    unwritten_declared_files,
)


def turn_made_commitments(execution_context: ContextView) -> bool:
    """Did this turn commit to producing something: an edit, a declared target, a
    checklist it started on? A checklist written, nothing ticked and nothing edited, is
    a proposal: the turn may set out a plan and stop to ask.
    """
    if (execution_context.edits.code_mutation_started
            or execution_context.edits.declared_edit_set):
        return True
    if not execution_context.plan.todo_written:
        return False
    todo_fp = execution_context.plan.todo_file_path
    return bool(todo_fp) and any(it.get("done") for it in load_todo_items(todo_fp))


def unhonoured_commitments(execution_context: ContextView) -> bool:
    """True when this turn promised work and some of it is still undone.

    The two halves of "promised and then skipped" that the codebase already defines
    separately — files named and never written, and required checklist steps left
    unticked — behind the one question every caller was reconstructing by hand.
    """
    if not turn_made_commitments(execution_context):
        return False
    if unwritten_declared_files(execution_context):
        return True
    return any(
        not it.get("optional") for it in unchecked_checklist_items(execution_context)
    )


def unchecked_checklist_items(execution_context: ContextView) -> list[dict]:
    """Unticked steps of the live checklist, optional ones included; [] without a checklist."""
    todo_fp = execution_context.plan.todo_file_path
    if not todo_fp:
        return []
    # Imported lazily: the prompt package pulls in the extension loader, and the
    # guardrails layer is imported during its construction.
    return [it for it in load_todo_items(todo_fp) if not it.get("done")]
