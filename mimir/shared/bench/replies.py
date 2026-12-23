"""The answer every bench tool gives, on ``shared.responses``' shape: fields, a ``next``
call proposed as data (``{"tool", "args"}``, never prose to be parsed), ``warnings`` and
``why``; a failure carries ``BenchError``'s fields."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from ..responses import err, ok
from .errors import BenchError


def proposal(tool: str, **args: Any) -> dict[str, Any]:
    """A call the answer proposes; the model judges whether to make it."""
    return {"tool": tool, "args": {k: v for k, v in args.items() if v is not None}}


def success(fields: dict[str, Any] | None = None, *, next: dict[str, Any] | None = None,
            warnings: list[str] | None = None, why: str = "") -> dict[str, Any]:
    """A tool's success: its fields, then ``warnings``, ``next`` and ``why`` when given."""
    out = ok(fields or {})
    if warnings:
        out["warnings"] = list(warnings)
    if next:
        out["next"] = next
    if why:
        out["why"] = why
    return out


async def answer(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """*fn* off the loop, a ``BenchError`` as its structured refusal."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except BenchError as exc:
        return failure(exc)


def failure(error: BenchError, *, next: dict[str, Any] | None = None,
            fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """A tool's failure: ``error`` is the cause, the command's fields and *fields* follow."""
    said = error.fields()
    cause, hint = said.pop("cause"), said.pop("hint", "")
    out = err(cause, hint, **{**(fields or {}), **said})
    if next:
        out["next"] = next
    return out
