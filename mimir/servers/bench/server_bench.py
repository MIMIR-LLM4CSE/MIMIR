"""MCP bench server: measure one piece of code and keep only what makes it better.

``bench_setup`` writes bench.toml and measures the baseline, ``bench_try`` judges an edit
against the best, ``bench_decide`` keeps, reverts or ends, ``bench_status`` reads it back.
The library is shared/bench; its store lives under MIMIR's state, never in the workspace.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Annotated, Any, Callable

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from ...shared import state
from ...shared.atomic import read_json
from ...shared.bench import campaign, replies
from ...shared.bench.errors import BenchError
from ...shared.bench.store import BenchStore, tree_bytes
from ...shared.capabilities import BACKGROUNDABLE, CODE_EXEC, PLAN_BLOCKED, RECOVERABLE, tool_caps

# bench_status takes an argument named ``campaign``, which hides the module in its body.
_campaign = campaign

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
# The trials the drawer's curve keeps: a drawer a few hundred pixels wide tells no more apart.
_CURVE_MAX = 120
# Long enough for a build and every draw of every case; a draw's own limit is the library's.
_TRIAL_TIMEOUT_S = 14400  # four hours
# A call still going after this is announced as running.
_UNDER_WAY_S = 1.0


def _store() -> BenchStore:
    return BenchStore.at()


async def _answer(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """*fn* off the loop, a ``BenchError`` as its structured refusal."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except BenchError as exc:
        return replies.failure(exc)


async def _measured(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """``_answer`` for a call that measures: once under way it is announced, so that a client
    shows the trial running before its answer comes."""
    work = asyncio.ensure_future(_answer(fn, *args, **kwargs))
    if not (await asyncio.wait({work}, timeout=_UNDER_WAY_S))[0]:
        state.changed(mcp, STATE)
    return await work


Name = Annotated[str, Field(description="The bench's name: letters, digits, '.', '_' or '-'.")]


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, skill="bench", kind="bench", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE,
                      non_batch=True, label="Bench setup: {name}", timeout_secs=_TRIAL_TIMEOUT_S))
@state.announces(mcp, STATE)
async def bench_setup(
    name: Name,
    fields: Annotated[dict | None, Field(description="bench.toml as a mapping of its tables; bench_status(what='help') "
                                                     "shows the schema. Omit to keep the bench's own.")] = None,
    from_file: Annotated[str, Field(description="A bench.toml to read instead of fields, relative to the workspace.")] = "",
    from_step: Annotated[str, Field(description=f"Where to resume: {', '.join(campaign.STEPS)}.")] = "config",
    root: Annotated[str, Field(description="The directory the code lives in; empty: this workspace.")] = "",
    from_proxy: Annotated[str, Field(description="A proxy store (proxy_bench/, or its tree): the proxy named "
                                                 "`name` drafted as the bench, its sessions' records kept in "
                                                 "lab/history.")] = "",
    store_dir: Annotated[str, Field(description="An absolute directory to keep this bench in (as "
                                                "<store_dir>/<name>) instead of MIMIR's state: where a "
                                                "scheduler's nodes see and write it, for its jobs' logs, "
                                                "plans and outputs. Moves an existing bench; refused while "
                                                "a campaign is open.")] = "",
    slower: Annotated[bool, Field(description="In an open campaign: keep the new build or command even if the "
                                              "best measures slower under it (a portable flag, a safer option).")] = False,
) -> dict:
    """Make a bench and measure its baseline in one call: writes bench.toml, runs the doctor,
    builds, runs every case, keeps the outputs as the reference, checks them and opens a
    campaign. A failed step names itself; fix it and call again with from_step. While a
    campaign is open, fields may change build, run and target (the doctor, then the best
    measured again under them, bench.toml put back if either fails), budget and
    keep_outputs; not what is measured or how it is judged. A build or command the best is
    slower under is put back too, unless slower=true; a faster one counts in the gain. On a scheduler whose nodes do
    not see MIMIR's state, store_dir puts the bench where they do."""
    return await _measured(campaign.setup, _store(), root, name, fields=fields, from_file=from_file,
                           from_step=from_step, from_proxy=from_proxy, store_dir=store_dir, slower=slower)


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, skill="bench", kind="bench", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE,
                      non_batch=True, label="Bench try: {note}", run_outcome=_RUN_OUTCOME,
                      timeout_secs=_TRIAL_TIMEOUT_S))
@state.announces(mcp, STATE)
async def bench_try(
    name: Name,
    note: Annotated[str, Field(description="What this trial changes, in a line: the ledger keeps it.")] = "",
    rebaseline: Annotated[bool, Field(description="Measure the best's files again as the base the next trials "
                                                  "are judged on: after a change of machine, of the clock or of "
                                                  "the files outside code.paths.")] = False,
    expects: Annotated[float | None, Field(description="The gain you expect of this edit, in %, before measuring: "
                                                       "kept beside what it brings.")] = None,
) -> dict:
    """Measure the files code.paths covers as they are now: snapshot, build, run, check
    against the reference and judge against the best. The verdict (accept, reject,
    tradeoff, incomparable) comes with its kind, the change and the reason; on a
    scheduler, once the job ends (state=running until then). With rebaseline, the best
    measured again becomes the base (verdict baseline), checked against the reference."""
    return await _measured(campaign.try_trial, _store(), name, note, rebaseline, expects)


@mcp.tool(**tool_caps(arg_roles={"subject": ["name"]}, skill="bench", kind="bench", caps=[PLAN_BLOCKED, CODE_EXEC, BACKGROUNDABLE], reversibility=RECOVERABLE, non_batch=True,
                      label="Bench decide: {action}", timeout_secs=_TRIAL_TIMEOUT_S))
@state.announces(mcp, STATE)
async def bench_decide(
    name: Name,
    action: Annotated[str, Field(description=f"One of {', '.join(campaign.DECISIONS)}.")],
    trial: Annotated[int | None, Field(description="The trial keep, judge or apply names.")] = None,
    reason: Annotated[str, Field(description="Why, for keep and judge: the ledger keeps it.")] = "",
    check: Annotated[bool, Field(description="end: check the best once more first (the final cases, other thread "
                                             "counts, memory, a modest gain measured again).")] = True,
) -> dict:
    """revert puts code.paths back to the best; keep makes a trial the best (a tradeoff
    judged worth it); judge drops an accepted trial; apply merges a trial's edit onto the
    files; end checks the best once more on what no trial ran and closes the campaign,
    whatever the checks say; stop ends the trial running, here or on a scheduler; clean drops the
    closed campaigns but the last; delete removes the bench, its records and its blobs."""
    return await _measured(campaign.decide, _store(), name, action, trial, reason, check)


@mcp.tool(**tool_caps(skill="bench", kind="bench", label="Bench status: {what}", run_outcome=_RUN_OUTCOME))
async def bench_status(
    name: Annotated[str, Field(description="The bench; empty: every bench of this workspace.")] = "",
    what: Annotated[str, Field(description=f"One of {', '.join(campaign.VIEWS)}.")] = "overview",
    trial: Annotated[int | None, Field(description="The trial that trial, diff, log and metrics read; default the one "
                                                   "running (trial), else the best.")] = None,
    path: Annotated[str, Field(description="import: a proxy store (proxy_bench/, or its tree); empty: this "
                                           "workspace's.")] = "",
    campaign: Annotated[str, Field(description="The campaign to read, a closed one too; empty: the one open, "
                                               "else the last (campaigns lists them).")] = "",
    against: Annotated[int | None, Field(description="diff: the trial to compare with; default: the best it was "
                                                     "judged against.")] = None,
) -> dict:
    """Read a bench back: its overview, its campaigns, the trial running (settled once its job ends), the
    last checks of a closed campaign (final), the trials, what they cost and brought (efficiency), a trial's diff, logs or metrics, its configuration, the disk it takes, the
    doctor, what a proxy store becomes as benches (what='import'), or the manual."""
    return await _answer(_campaign.status, _store(), name, what, trial, path, campaign, against)


@state.publish(mcp, STATE, "mimir.bench/1",
               "The workspace's benches: each one's goal, target, campaign, baseline, best, last trial and "
               "its trials' curve; the one followed (selected), pick=<bench> to choose it.")
def bench_state(args: dict) -> dict:
    """Every bench of this workspace as data (``mimir.bench/1``): each with its curve and the
    disk it takes. Until its campaign holds a trial, a bench's curve is its last campaign's
    (``previous``), and a setup that failed since says why (``setup_failed``)."""
    try:
        reply = campaign.status(_store())
    except BenchError as exc:
        return {"benches": [], "error": exc.cause}
    store = _store()
    benches = []
    for row in reply.get("benches", []):
        try:
            b = campaign.Bench.open(store, row["bench"])
            shown = b.active() if b.active() and b.ledger() else ""
            held = {} if shown else campaign.previous(b)
            cid = shown or ((held.get("previous") or {}).get("campaign") or {}).get("id", "")
            benches.append({**row, **held, "points": campaign.curve(b, cid)[-_CURVE_MAX:],
                            "bytes": tree_bytes(store.bench(row["bench"])), "warn_bytes": campaign.WARN_BYTES})
        except BenchError:
            benches.append(row)
    names = [b["bench"] for b in benches]
    active = [b["bench"] for b in benches if (b.get("campaign") or {}).get("status") == "active"]
    pick = str(args.get("pick") or "")
    selected = (pick if pick in names else names[0] if len(names) == 1 else active[0] if len(active) == 1 else "")
    return {"dir": reply.get("dir"), "benches": benches, "selected": selected, "pinned": pick in names}


@mcp.resource("bench://{name}", name="bench",
              description="A bench: its goal, target, campaign, baseline, best, last trial and bench.toml "
                          "(attach with @bench:<name>).")
def _bench_resource(name: str) -> str:
    try:
        summary = campaign.status(_store(), name)
        config = campaign.status(_store(), name, "config")["text"]
    except BenchError as exc:
        return json.dumps({"error": exc.cause})
    return json.dumps({**{k: v for k, v in summary.items() if k != "status"}, "bench_toml": config},
                      ensure_ascii=False, default=str)


@mcp.resource("trial://{name}/{number}", name="bench trial",
              description="One trial of a bench's open campaign: its verdict, values, draws, why and note "
                          "(attach with @trial:<name>/<number>).")
def _trial_resource(name: str, number: str) -> str:
    try:
        b = campaign.Bench.open(_store(), name)
        row = next((r for r in (b.ledger() if b.active() else []) if str(r.get("trial")) == number), None)
    except BenchError as exc:
        return json.dumps({"error": exc.cause})
    if row is None:
        return json.dumps({"error": f"no trial {number} in {name}'s open campaign"})
    tdir = b.trial_dir(int(number))
    held = read_json(os.path.join(tdir, "trial.json"), {}) or {}
    return json.dumps({"bench": name, **row, "draws": held.get("draws"),
                       "machine": read_json(os.path.join(tdir, "machine.json"), None)},
                      ensure_ascii=False, default=str)


if __name__ == "__main__":
    mcp.run()
