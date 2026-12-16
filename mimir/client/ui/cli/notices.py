"""The notices (``protocol.notices``) as the terminal words them: one or more lines each."""

from __future__ import annotations

from typing import Any, Callable

_PLAN = {
    "revising": "↻ Revising the plan in place: {title}",
    "already_recorded": "⏭ Plan already recorded — skipped '{tool}'",
    "explored": "✔ Exploration complete — drafting the plan",
    "explore_thin": "⚠ Exploration thin — unlocking the plan tool",
    "waits_exploration": "⚠ '{tool}' waits for the exploration",
    "approved": "✔ Plan approved — switching to agent mode",
    "reworking": "↻ Reworking the plan per your feedback",
    "rework": "↺ Plan sent back — reworking from scratch",
    "denied": "✗ Plan denied — stopping here",
}

_REFUSED = {
    "args_cut": "⛔ Not running {tool}: its arguments were cut off",
    "repeated_failure": "⛔ Blocking repeated failing call: {tool}",
    "already_watched": "⛔ Already watching that run — you will be resumed when it ends",
    "in_turn_wait": "⛔ Not waiting in-turn — a watcher already holds that run",
    "unknown_args": "⛔ Not running {tool}: it has no parameter {args}",
}

_SKILL = {"loaded": "⊕ Skill loaded: {skill}", "joined": "⊕ Skill joined: {skill}",
          "invoked": "⊙ Skill invoked: {skill}"}

_BACKEND = {
    "waiting": "⏳ Waiting for LLM backend ({backend}) at {url} …",
    "ready": "✅ LLM backend is ready.",
    "still_waiting": "⏳ Still waiting for LLM backend … ({elapsed_s}s elapsed)",
}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _context(n: dict) -> str:
    kind, before, after = n.get("kind"), n.get("before") or 0, n.get("after") or 0
    if kind == "trim":
        return f"✂ Context: {_plural(n.get('evicted') or 0, 'older tool result')} dropped to fit the budget."
    if kind == "compact":
        return (f"⚡ Context: {before:,} → {after:,} after the summary." if n.get("summarised")
                else "⚡ Context: the summary failed; nothing was compacted.")
    if kind == "elide":
        return (f"✂ Context: elided the arguments of {_plural(n.get('calls') or 0, 'failed tool call')} "
                "(the calls did not take effect).")
    if kind == "backstop":
        return (f"⚠ Context backstop: truncated ~{before - after} tokens of older "
                + ("content to fit the model's window." if n.get("fitted")
                   else "content — the prompt is STILL over the window."))
    if kind == "bound":
        return f"✂ Context: a tool result of {before:,} tokens was cut to {after:,} to fit the step budget."
    if kind == "overflow":
        return (f"✂ Context: the provider refused {before:,} tokens as over its window; "
                f"fitting to {after:,} and sending again.")
    return f"Context: {kind}"


def _blocked(n: dict) -> str:
    tool, mode = n.get("tool"), n.get("mode")
    if n.get("why") == "arg":
        return f"⚠ Blocked '{tool}' ({n.get('arg')}={n.get('value') or 'unset'}) in {mode} mode"
    if n.get("why") == "exec":
        return f"⚠ Blocked exec command in {mode} mode: {tool}" + (
            f" — {n['detail']}" if n.get("detail") else "")
    return f"⚠ Blocked '{tool}' in {mode} mode"


def _listed(value) -> str:
    """A list field said as its items; any other value as itself."""
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def _fmt(table: dict[str, str], key: str) -> Callable[[dict], str]:
    return lambda n: table.get(str(n.get(key)), f"{key}: {n.get(key)}").format_map(_Blank(n))


class _Blank(dict):
    """Fields for ``str.format_map``: one missing reads as empty, never a KeyError."""

    def __missing__(self, key: str) -> str:
        return ""


_WORDS: dict[str, Callable[[dict], Any]] = {
    "output_truncated": lambda n: (
        "⚠ Output cut short by the model's max_tokens (finish_reason=length)"
        + (f" at step {n['step']}" if n.get("step") is not None else "")
        + " — this turn is incomplete."),
    "model_retry": lambda n: (
        f"⚠ Model call failed ({n.get('error')}); retrying in {n.get('delay_s')}s "
        f"(attempt {n.get('attempt')}/{n.get('of')})"),
    "model_failed": lambda n: (
        f"⚠ Model call failed ({n.get('error')}); not retried — "
        "the same request would fail the same way"),
    "empty_turn": lambda n: (
        f"ⓘ Empty turn diagnostics — step {n.get('step')}, {n.get('messages')} messages, "
        f"finish_reason={n.get('finish_reason')}, reminders in prompt={len(n.get('reminders') or [])}"
        + (f" ({', '.join(n['reminders'])})" if n.get("reminders") else "")
        + f", tail: {n.get('tail')}"),
    "empty_turn_retry": lambda n: f"↻ Empty turn from the model — retrying ({n.get('attempt')}/{n.get('of')}).",
    "cut_in_tool_call": lambda n: (
        f"⚠ The reply reached the output limit inside a tool call; {n.get('calls')} call(s) "
        "not run, the model is asked to split it."),
    "blocked": _blocked,
    "call_refused": lambda n: _fmt(_REFUSED, "why")({**n, "args": _listed(n.get("args"))}) + (
        f" ({n['detail']})" if n.get("detail") else ""),
    "interrupted": lambda n: ["⚠ Query ended early — state left behind: " + str(n.get("summary") or ""),
                              *(f"  · {row}" for row in n.get("rows") or [])],
    "mode_switched": lambda n: f"↻ Switched to {n.get('mode')} mode mid-run",
    "skill": _fmt(_SKILL, "how"),
    "background_run": lambda n: (f"background job {n['job_key']}: {n.get('state')}" if n.get("job_key")
                                 else f"background run: {n.get('state')}"),
    "verdict_scope": lambda n: (
        f"⚠ Verdict scope '{n.get('scope')}' names `{n.get('named')}`, which "
        + ("did not complete" if n.get("why") == "not_completed" else "is already judged")
        + " — no run credited." if n.get("why") else
        f"⚠ Verdict scope '{n.get('scope')}' matched no outstanding run — applied to all of them. "
        f"Outstanding: {', '.join(n.get('outstanding') or []) or 'none'}"),
    "plan": _fmt(_PLAN, "phase"),
    "compacting": lambda n: "⚡ Intra-query compaction triggered — summarising intermediate steps...",
    "context": _context,
    "history_fit": lambda n: ("⚡ Context budget reached — compacting older history…" if n.get("how") == "compact"
                              else "⚡ Context budget reached — trimming oldest history…"),
    "attached": lambda n: "📎 Attached: " + ", ".join(n.get("uris") or []),
    "nothing_to_move": lambda n: "ⓘ Nothing to move — that run had already finished.",
    "slot_freed": lambda n: "▶ An agent slot freed — this conversation is starting.",
    "checklist_kept": lambda n: "ⓘ Kept the checklist already on disk — it is newer than this session's saved copy.",
    "revert_skipped": lambda n: (
        "⚠ Left unchanged — changed since you were shown the diff, so reverting would discard "
        "that too: " + ", ".join(n.get("files") or [])),
    "detached_answer": lambda n: (f"“{n.get('title')}” is waiting for your decision." if n.get("deferred")
                                  else f"“{n.get('title')}” finished its background turn."),
    "untracked_runs": lambda n: (
        f"⏳ {n.get('count')} {'run is' if n.get('count') == 1 else 'runs are'} still going in this "
        "conversation, untracked since the agent last restarted — ask for their state to pick "
        f"the tracking back up: {'; '.join(n.get('runs') or [])}"),
    "backend": _fmt(_BACKEND, "phase"),
}


def words(event: dict) -> list[str]:
    """The lines *event* reads as in a terminal; one unknown, or of another shape, by its fields."""
    name = str(event.get("notice") or "")
    fields = {k: v for k, v in event.items() if k not in ("type", "notice", "session_id")}
    word = _WORDS.get(name)
    try:
        out = word(fields) if word else None
    except (TypeError, ValueError, KeyError, AttributeError):
        out = None   # fields of another shape than this end knows: said by their values
    if out is None:
        return [f"ⓘ {name}: " + ", ".join(f"{k}={v}" for k, v in fields.items())]
    return [f"  {line}" for line in (out if isinstance(out, list) else [out])]


__all__ = ["words"]
