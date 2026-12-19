"""MCP lab server: around a bench's ratchet, what helps choose the next edit and combine
the ones kept. ``lab_profile`` says where the time goes, ``lab_map`` keeps the requests
put to the agent, ``lab_fork`` sets a bench up again in a sub-agent's copy, ``lab_merge``
merges the forks' kept edits back, one measured trial each. Library: shared/bench/lab and profiles."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Callable

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from ...shared import state
from ...shared.bench import lab, mapview, profiles, replies
from ...shared.bench.errors import BenchError
from ...shared.bench.store import BenchStore
from ...shared.capabilities import BACKGROUNDABLE, CODE_EXEC, PLAN_BLOCKED, RECOVERABLE, tool_caps
from ...shared.paths.work_root import workspace_root
from . import asks

mcp = FastMCP("LabServer", debug=False, log_level="ERROR")

STATE = "bench.map"
_MAP_OPS = ("list", "get", "open", "update")


def _store() -> BenchStore:
    return BenchStore.at()


async def _answer(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """*fn* off the loop, a ``BenchError`` as its structured refusal."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except BenchError as exc:
        return replies.failure(exc)


Name = Annotated[str, Field(description="The bench's name.")]


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, skill="bench", kind="lab", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE,
                      label="Lab profile: {level}", timeout_secs=3600))
@state.announces(mcp, STATE)
async def lab_profile(
    name: Name,
    level: Annotated[str | list[str], Field(description="file, function, line, counters, kernel, memory, asm or "
                                                        "scaling; a list for several views.")] = "file",
    focus: Annotated[str, Field(description="A file (or a kernel for kernel and asm) to look into.")] = "",
    tool: Annotated[str, Field(description="A sampling profiler to use in place of the one chosen.")] = "",
    job: Annotated[str, Field(description="Read the profile's job of that key, launching nothing.")] = "",
    cancel: Annotated[bool, Field(description="With job: cancel it.")] = False,
) -> dict:
    """Where the time goes in the code as it stands: the bench's first case run once under
    the profiler each level needs. Where the trials run on a scheduler's nodes it is a job
    there (state: running, then the views when it ends), for file, function, line, counters
    and kernel. A profile measures nothing and moves no verdict."""
    return await _answer(profiles.profile, _store(), name, level, focus, tool, job, cancel)


@mcp.tool(**tool_caps(skill="lab-map", kind="lab", label="Lab map: {op}", readonly_when={"arg": "op", "values": ["list", "get"]}))
@state.announces(mcp, STATE, when={"op": ["open", "update"]})
async def lab_map(
    op: Annotated[str, Field(description=f"One of {', '.join(_MAP_OPS)}.")],
    name: Name,
    request: Annotated[str, Field(description="The request get and update name: R<n>.")] = "",
    mode: Annotated[str, Field(description="open: study (look, report) or try (edit and measure).")] = "try",
    kind: Annotated[str, Field(description=f"open: one of {', '.join(lab.KINDS)}.")] = "other",
    idea: Annotated[str, Field(description="open: what to try, in the user's words.")] = "",
    targets: Annotated[list | None, Field(description="open: files, or {file, symbol, line}.")] = None,
    variants: Annotated[list[str] | None, Field(description="open: the variants to try, each its own trial.")] = None,
    token: Annotated[str, Field(description="open: the token of the code map's message, recorded once.")] = "",
    source: Annotated[str, Field(description="open: the external code an external request brings in.")] = "",
    constraints: Annotated[str, Field(description="open: what the change must keep.")] = "",
    status: Annotated[str, Field(description=f"update: one of {', '.join(lab.STATUSES)}.")] = "",
    summary: Annotated[str, Field(description="update: what was found or done.")] = "",
    conclusion: Annotated[str, Field(description="update: what it means for the code.")] = "",
) -> dict:
    """The requests put to the agent on a bench: list, get (with the trials its tag
    names), open, update. A trial whose note starts with [R<n>] belongs to request R<n>."""
    if op not in _MAP_OPS:
        return replies.failure(BenchError(f"op is one of {', '.join(_MAP_OPS)}"))
    if op == "list":
        return await _answer(lab.request_view, _store(), name)
    if op == "get":
        return await _answer(lab.request_view, _store(), name, request)
    if op == "open":
        return await _answer(lab.request_open, _store(), name, mode=mode, kind=kind, idea=idea,
                             targets=targets, variants=variants, token=token, source=source,
                             constraints=constraints)
    return await _answer(lab.request_update, _store(), name, request, status=status, summary=summary,
                         conclusion=conclusion)


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, kind="lab", caps=[PLAN_BLOCKED], reversibility=RECOVERABLE, label="Lab fork: {axis}"))
@state.announces(mcp, STATE)
async def lab_fork(
    name: Name,
    axis: Annotated[str, Field(description="What this copy tries, in a few words.")],
    copy_root: Annotated[str, Field(description="The copy's directory; empty: this workspace.")] = "",
) -> dict:
    """Set bench *name* up again in a sub-agent's copy of the workspace, for one axis:
    ``<name>.<axis>``. Measure its start with bench_setup, then work the axis there."""
    return await _answer(lab.fork, _store(), name, axis, copy_root or workspace_root())


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, skill="lab-merge", kind="lab", caps=[PLAN_BLOCKED], reversibility=RECOVERABLE, label="Lab merge: {op}",
                      readonly_when={"arg": "op", "values": ["plan", "report"]}))
@state.announces(mcp, STATE, when={"op": ["start", "next", "resolved", "pause", "drop"]})
async def lab_merge(
    op: Annotated[str, Field(description=f"One of {', '.join(lab.MERGE_OPS)}.")],
    name: Name,
    benches: Annotated[list[str] | None, Field(description="plan, start, drop: the forks; plan defaults to "
                                                           "every fork of the bench.")] = None,
    resolution: Annotated[str, Field(description="resolved: how the conflict was resolved.")] = "",
    question: Annotated[str, Field(description="pause: the question left to the user.")] = "",
) -> dict:
    """Merge forks' kept edits into bench *name*: plan, start, then next after each
    bench_try it proposes; a conflict stops for resolved (or pause with the user's
    question); drop takes a fork out; report reads it."""
    return await _answer(lab.merge, _store(), op, name, benches, resolution, question)


@state.publish(mcp, STATE, "mimir.bench.map/1",
               "The benches as the code map draws them: per trial its note, verdict, value beside the best's, "
               "the files it changed and the dependencies those changes add or drop; the picker's lines, the "
               "requests with their trials, a merge or what merging forks promises, the trees holding benches. "
               "bench_name=<one>, combined=1 for every bench of the tree, benches=<two or more>; root=<tree>.")
def map_state(args: dict) -> dict:
    """The benches' steps for the map (``mimir.bench.map/1``, ``mapview.answer``)."""
    return mapview.answer(_store(), str(args.get("bench_name") or ""), state.flag(args, "combined"),
                          state.many(args, "benches"), str(args.get("root") or ""))


# What the map tab asks the model, offered as actions by bench.map.
for _ask in asks.PROMPTS:
    mcp.prompt()(_ask)


if __name__ == "__main__":
    mcp.run()
