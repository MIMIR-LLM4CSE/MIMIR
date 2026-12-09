"""What the engine and the harness tell the user of, as data.

A notice is ``{"type": "notice", "notice": <id>, ...fields}``: the facts, never a
sentence. Each frontend words it its own way — the CLI with ``ui/cli/notices``, the
VS Code extension with ``webview/src/notices.ts`` — and may leave one unshown.
"""

from __future__ import annotations

from typing import Any

# The vocabulary, with the fields each notice carries.
NOTICES: dict[str, tuple[str, ...]] = {
    # The model and its replies.
    "output_truncated": ("step",),
    "model_retry": ("error", "delay_s", "attempt", "of"),
    "model_failed": ("error",),
    "empty_turn": ("step", "messages", "finish_reason", "reminders", "tail"),
    "empty_turn_retry": ("attempt", "of"),
    "cut_in_tool_call": ("calls",),
    # Calls not run, and why: `blocked` by the mode, `call_refused` by the loop.
    # `detail`: what the call was about (its command, its salient argument).
    "blocked": ("tool", "mode", "why", "arg", "value", "detail"),
    "call_refused": ("tool", "why", "args", "detail"),
    # The turn.
    "interrupted": ("summary", "rows"),
    "mode_switched": ("mode",),
    "skill": ("skill", "how"),
    "background_run": ("state", "job_key"),
    # `why` is absent when the scope matched no run at all, else `not_completed` or
    # `settled`: it named a run (`named`) a pass or rejection cannot reach.
    "verdict_scope": ("scope", "outstanding", "why", "named"),
    "plan": ("phase", "title", "tool"),
    # The context window: `compacting` starts a summary, `context` says what a pass did.
    "compacting": (),
    "context": ("kind", "before", "after", "evicted", "freed", "calls", "fitted", "summarised"),
    "history_fit": ("how",),
    # The harness, around the turns.
    "attached": ("uris",),
    "nothing_to_move": (),
    "slot_freed": (),
    "checklist_kept": (),
    "revert_skipped": ("files",),
    "detached_answer": ("title", "deferred"),
    "untracked_runs": ("count", "runs"),
    "backend": ("phase", "backend", "url", "elapsed_s"),
}


def notice(name: str, **fields: Any) -> dict:
    """The notice *name* with *fields*, those left None dropped."""
    return {"type": "notice", "notice": name,
            **{k: v for k, v in fields.items() if v is not None}}


__all__ = ["NOTICES", "notice"]
