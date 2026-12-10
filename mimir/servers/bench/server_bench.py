"""MCP bench server: measure one piece of code and keep only what makes it better.

``bench_setup`` writes bench.toml and measures the baseline, ``bench_try`` judges an edit
against the best, ``bench_decide`` keeps, reverts or ends, ``bench_status`` reads it back.
The library is shared/bench; its store lives under MIMIR's state, never in the workspace.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Callable

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from ...shared import state
from ...shared.bench import campaign, replies
from ...shared.bench.errors import BenchError
from ...shared.bench.store import BenchStore
from ...shared.capabilities import BACKGROUNDABLE, CODE_EXEC, PLAN_BLOCKED, RECOVERABLE, tool_caps

mcp = FastMCP("BenchServer", debug=False, log_level="ERROR")

STATE = "bench"
# A trial's answer: crashed when it did not run, failed when its check did not pass,
# measured once it ran the files code.paths covers. A trial on a scheduler answers
# state=running first, and this once it settles.
_RUN_OUTCOME = {
    "id": "trial",
    "crashed_when": {"kind": ["build_failed", "crashed", "timeout", "no_time", "gpu_preflight", "lost"]},
    "failed_when": {"feasible": [False]},
    "measured_when": {"feasible": [True]},
}
# Long enough for a build and every draw of every case; a draw's own limit is the library's.
_TRIAL_TIMEOUT_S = 14400  # four hours


def _store() -> BenchStore:
    return BenchStore.at()


async def _answer(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """*fn* off the loop, a ``BenchError`` as its structured refusal."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except BenchError as exc:
        return replies.failure(exc)


Name = Annotated[str, Field(description="The bench's name: letters, digits, '.', '_' or '-'.")]


@mcp.tool(**tool_caps(kind="bench", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE,
                      non_batch=True, label="Bench setup: {name}", timeout_secs=_TRIAL_TIMEOUT_S))
@state.announces(mcp, STATE)
async def bench_setup(
    name: Name,
    fields: Annotated[dict | None, Field(description="bench.toml as a mapping of its tables; bench_status(what='help') "
                                                     "shows the schema. Omit to keep the bench's own.")] = None,
    from_file: Annotated[str, Field(description="A bench.toml to read instead of fields, relative to the workspace.")] = "",
    from_step: Annotated[str, Field(description=f"Where to resume: {', '.join(campaign.STEPS)}.")] = "config",
    root: Annotated[str, Field(description="The directory the code lives in; empty: this workspace.")] = "",
) -> dict:
    """Make a bench and measure its baseline in one call: writes bench.toml, runs the doctor,
    builds, runs every case, keeps the outputs as the reference, checks them and opens a
    campaign. A failed step names itself; fix it and call again with from_step."""
    return await _answer(campaign.setup, _store(), root, name, fields=fields, from_file=from_file,
                         from_step=from_step)


@mcp.tool(**tool_caps(kind="bench", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE,
                      non_batch=True, label="Bench try: {note}", run_outcome=_RUN_OUTCOME,
                      timeout_secs=_TRIAL_TIMEOUT_S))
@state.announces(mcp, STATE)
async def bench_try(
    name: Name,
    note: Annotated[str, Field(description="What this trial changes, in a line: the ledger keeps it.")] = "",
) -> dict:
    """Measure the files code.paths covers as they are now: snapshot, build, run, check
    against the reference and judge against the best. The verdict (accept, reject,
    tradeoff, incomparable) comes with its kind, the change and the reason; on a
    scheduler, once the job ends (state=running until then)."""
    return await _answer(campaign.try_trial, _store(), name, note)


@mcp.tool(**tool_caps(kind="bench", caps=[PLAN_BLOCKED], reversibility=RECOVERABLE, non_batch=True,
                      label="Bench decide: {action}"))
@state.announces(mcp, STATE)
async def bench_decide(
    name: Name,
    action: Annotated[str, Field(description=f"One of {', '.join(campaign.DECISIONS)}.")],
    trial: Annotated[int | None, Field(description="The trial keep, judge or apply names.")] = None,
    reason: Annotated[str, Field(description="Why, for keep and judge: the ledger keeps it.")] = "",
) -> dict:
    """revert puts code.paths back to the best; keep makes a trial the best (a tradeoff
    judged worth it); judge drops an accepted trial; apply merges a trial's edit onto the
    files; rebaseline measures a new baseline; end closes the campaign."""
    return await _answer(campaign.decide, _store(), name, action, trial, reason)


@mcp.tool(**tool_caps(kind="bench", label="Bench status: {what}", run_outcome=_RUN_OUTCOME))
async def bench_status(
    name: Annotated[str, Field(description="The bench; empty: every bench of this workspace.")] = "",
    what: Annotated[str, Field(description=f"One of {', '.join(campaign.VIEWS)}.")] = "overview",
    trial: Annotated[int | None, Field(description="The trial trial, diff, log and metrics read; default the one "
                                                   "running (trial), else the best.")] = None,
) -> dict:
    """Read a bench back: its overview, the trial running (settled once its job ends), the
    trials, a trial's diff, logs or metrics, its configuration, the disk it takes, the
    doctor, or the manual (what='help')."""
    return await _answer(campaign.status, _store(), name, what, trial)


@state.publish(mcp, STATE, "mimir.bench/1",
               "The workspace's benches: each one's goal, target, campaign, baseline, best and last trial.")
def bench_state(args: dict) -> dict:
    """Every bench of this workspace as data (``mimir.bench/1``)."""
    try:
        reply = campaign.status(_store())
    except BenchError as exc:
        return {"benches": [], "error": exc.cause}
    return {"dir": reply.get("dir"), "benches": reply.get("benches", [])}


if __name__ == "__main__":
    mcp.run()
