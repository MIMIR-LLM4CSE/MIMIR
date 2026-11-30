"""How each Claude model is asked not to think.

Omitting ``thinking`` leaves the current models thinking. ``disabled`` (effort at most
``high``) for Opus 5, Sonnet 5 and Haiku 5.5; ``between_tools`` (at most ``high``) for
Sonnet 5.5; none for Opus 5.5, Fable and Mythos, which always think, so ``low`` effort.
Older models (4.x) think only when asked.
"""
from __future__ import annotations

_EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Model-name prefixes, longest first so "claude-opus-5-5" is not read as "claude-opus-5".
_ALWAYS_THINK = ("claude-opus-5-5", "claude-fable-", "claude-mythos-")
_BETWEEN_TOOLS = ("claude-sonnet-5-5",)
_DISABLED_UP_TO_HIGH = ("claude-opus-5", "claude-sonnet-5", "claude-haiku-5-5")


def _matches(model: str, prefixes: tuple[str, ...]) -> bool:
    """Whether *model* is one of *prefixes*' models (a dated or suffixed id counts)."""
    name = (model or "").strip().lower()
    return any(name == p or name.startswith(p if p.endswith("-") else p + "-")
               for p in prefixes)


def _at_most_high(effort: str | None) -> str | None:
    if effort in ("xhigh", "max"):
        return "high"
    return effort


def thinking_off(model: str, effort: str | None) -> tuple[dict | None, str | None]:
    """The ``thinking`` field and the effort for a call asked to run without thinking.

    ``(None, effort)`` sends no ``thinking`` field. A model not named here is sent none,
    as before: it does not think unless asked.
    """
    if _matches(model, _ALWAYS_THINK):
        return None, "low"
    if _matches(model, _BETWEEN_TOOLS):
        return {"type": "between_tools"}, _at_most_high(effort)
    if _matches(model, _DISABLED_UP_TO_HIGH):
        return {"type": "disabled"}, _at_most_high(effort)
    return None, effort
