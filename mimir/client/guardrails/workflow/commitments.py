"""What the model said it would do this turn, and the checklist steps still open."""
from __future__ import annotations

from ...context.context_view import ContextView
from ...context.todo import load_todo_items


def turn_made_commitments(execution_context: ContextView) -> bool:
    """Did this turn commit to producing something: an edit, or a checklist it started
    on? A checklist written, nothing ticked and nothing edited, is a proposal: the turn
    may set out a plan and stop to ask.
    """
    if execution_context.edits.code_mutation_started:
        return True
    if not execution_context.plan.todo_written:
        return False
    todo_fp = execution_context.plan.todo_file_path
    return bool(todo_fp) and any(it.get("done") for it in load_todo_items(todo_fp))


def unhonoured_commitments(execution_context: ContextView) -> bool:
    """True when this turn promised work and some of it is still undone.

    Required checklist steps left unticked, behind the one question every caller was
    reconstructing by hand.
    """
    return (turn_made_commitments(execution_context)
            and bool(required_unchecked_steps(execution_context)))


def unchecked_checklist_items(execution_context: ContextView) -> list[dict]:
    """Unticked steps of the live checklist, optional ones included; [] without a checklist."""
    todo_fp = execution_context.plan.todo_file_path
    if not todo_fp:
        return []
    # Imported lazily: the prompt package pulls in the extension loader, and the
    # guardrails layer is imported during its construction.
    return [it for it in load_todo_items(todo_fp) if not it.get("done")]


def required_unchecked_steps(execution_context: ContextView) -> list[dict]:
    """Unticked checklist steps the plan did not mark optional."""
    return [it for it in unchecked_checklist_items(execution_context) if not it.get("optional")]
