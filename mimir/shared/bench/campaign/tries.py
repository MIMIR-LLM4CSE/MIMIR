"""A trial from its snapshot to its verdict, at once here or once its jobs ended."""

from __future__ import annotations

import os

from ... import jobs
from ...atomic import read_json, write_json
from ...cluster import cpu_facts
from .. import cluster, replies, snapshots
from ..errors import BenchError
from ..store import BenchStore
from . import running
from .baseline import finish_baseline
from .judging import ceiling_said, judge_rebaseline, judge_trial, not_comparable_here, record_stopped, record_verdict
from .launch import collected, no_profile_running, pending_answer, start_trial
from .outside import outside_moved, outside_state
from .records import Bench, is_base, open_campaign, write_record


def try_trial(store: BenchStore, name: str, note: str, rebaseline: bool = False, expects: float | None = None) -> dict:
    """Snapshot code.paths, build, run, check and judge against the best; on a scheduler,
    submit and judge when ``settle`` finds the job ended. With *rebaseline*, measure the
    best's files again as the base the next trials are judged on (``judge_rebaseline``): on another
    machine, with the clock or the files outside code.paths as they are now. *expects* is
    the gain the edit should bring, in %, kept beside what it brought."""
    b = Bench.open(store, name)
    rec = open_campaign(b)
    if rec.get("pending") is not None:
        raise BenchError(f"trial {rec['pending']} is still running",
                         hint=f"bench_status(name={name!r}, what='trial') settles it once its job ends; "
                              "bench_decide(action='stop') cancels it.")
    no_profile_running(b)
    # A submission is short: the job it leaves is the campaign's ``pending``.
    with running.holding(b) as held:
        return _tried(b, rec, note, rebaseline, expects, held)


def _next_number(b: Bench) -> int:
    """The number after every trial's, one that left no row (its process was killed) included."""
    tdir = os.path.join(b.campaign_dir(), "trials")
    return max([r["trial"] for r in b.ledger()] + [int(n) for n in os.listdir(tdir) if n.isdigit()]) + 1


def _tried(b: Bench, rec: dict, note: str, rebaseline: bool, expects: float | None, held: running.Held) -> dict:
    with b.store.lock(b.name):
        rows = b.ledger()
        used = sum(1 for r in rows if not is_base(r))
        if not rebaseline and b.cfg.budget.max_trials is not None and used >= b.cfg.budget.max_trials:
            raise BenchError(f"the budget of {b.cfg.budget.max_trials} trials is spent",
                             hint="bench_decide(action='end') closes the campaign; a larger [budget] needs a new setup.")
        hours = sum(r.get("node_hours") or 0.0 for r in rows)
        if b.cfg.budget.max_node_hours is not None and hours >= b.cfg.budget.max_node_hours:
            raise BenchError(f"the budget of {b.cfg.budget.max_node_hours} node-hours is spent ({hours:.3g} used)",
                             hint="bench_decide(action='end') closes the campaign; a larger [budget] needs a new setup.")
        number = _next_number(b)
        best = b.best()
        files = snapshots.take(b.ws, b.store.blobs(b.name), b.tracked(b.files(best["trial"])))
        if rebaseline and files != b.files(best["trial"]):
            raise BenchError("a rebaseline measures the best again, and code.paths holds other files",
                             hint=f"bench_decide(name={b.name!r}, action='revert') puts the best back; "
                                  "bench_try without rebaseline judges the edit.")
        note = note or ("rebaseline" if rebaseline else "")
        snapshots.save(os.path.join(b.trial_dir(number), "manifest.json"), files, trial=number, note=note)
        held.announce(number, note=note)
    warnings = []
    if not rebaseline and files == b.files(best["trial"]):
        warnings.append("code.paths holds exactly the best's files: this trial measures the noise")
    elif not rebaseline and (said := ceiling_said(b, best, files)):
        warnings.append(said)
    incumbent = best["trial"]
    asked = {} if expects is None else {"expects": expects}
    not_run = {"trial": number, "outcome": "not_run", "values": {}, **asked}
    if b.cfg.target.local:
        machine = cpu_facts.local_machine()
        write_json(os.path.join(b.trial_dir(number), "machine.json"), machine, indent=2)
        if not rebaseline and (why := not_comparable_here(b, rec, machine)):
            return record_verdict(b, rec, not_run, "incomparable", "machine", incumbent, note, warnings, why)
    if not rebaseline and (moved := outside_moved(rec.get("outside"), outside_state(b.ws, list(b.cfg.code_paths)))):
        return record_verdict(b, rec, not_run, "incomparable", "outside", incumbent, note, warnings,
                              f"files outside code.paths changed since the last run ({', '.join(moved[:10])}): "
                              "put them back, or rebaseline to measure against them")
    try:
        record = {**start_trial(b, number, b.reference_dir(), None if rebaseline else incumbent), **asked}
        if record["outcome"] == "pending":
            b.save_campaign({**b.campaign(), "pending": number})
            write_record(b, number, {**record, "note": note, "incumbent": incumbent, "warnings": warnings,
                                      **({"rebaseline": True} if rebaseline else {})})
            return pending_answer(b, record, why=f"the {'rebaseline' if rebaseline else 'trial'}'s job is submitted; "
                                           "its answer comes when it ends")
        if rebaseline:
            return judge_rebaseline(b, rec, record, incumbent, note, warnings)
        return judge_trial(b, rec, record, incumbent, note, warnings)
    except running.Stopped:
        return record_stopped(b, rec, number, incumbent, note, warnings, rebaseline)


# What a submitted trial's job ending without a measurement is called.
_DID_NOT_RUN = ("build_failed", "crashed", "timeout", "no_time", "gpu_preflight", "lost")


def _jobs_ended(held: dict) -> None:
    """Write a settled trial's ending beside each of its submissions, for the client's scan.

    A trial settled before its jobs' directories said so would read as running there."""
    word = (held.get("answer") or {}).get("state") or ""
    cluster.settled(held.get("jobs") or [], word if jobs.is_terminal(word) else "unknown")


def settle(store: BenchStore, name: str, number: int | None = None, campaign_id: str = "") -> dict:
    """Trial *number* (default: the one running) of *campaign_id* (default: the open one, else
    the last) as it stands: ``state`` running while its job is queued or running; once it
    ended, read back and judged, once (a later call answers the same). A closed campaign's
    trial is only read back: closing it stopped what was running."""
    b = Bench.open(store, name)
    rec = b.campaign()
    if not rec or (campaign_id and campaign_id != b.active()):
        cid = campaign_id or b.last()
        held = read_json(os.path.join(b.trial_dir(number, cid), "trial.json"), {}) if cid and number is not None else {}
        if held:
            _jobs_ended(held)
            return held.get("answer") or replies.success({"bench": name, "trial": number, "state": "done",
                                                          "outcome": held.get("outcome")})
        if campaign_id:
            raise BenchError(f"no trial {number} in campaign {campaign_id}")
        raise BenchError(f"{name} has no campaign open, so no trial to settle")
    if number is None:
        if here := running.now(b):
            return replies.success({"bench": name, "trial": here["trial"], "state": "running", "since": here["since"]})
        number = 0 if rec.get("status") == "measuring" else rec.get("pending")
    if number is None:
        raise BenchError(f"{name} has no trial running", hint="bench_status(what='trials') lists the settled ones.")
    path = os.path.join(b.trial_dir(number), "trial.json")
    with store.lock(name):
        held = read_json(path, {}) or {}
        if not held:
            raise BenchError(f"no trial {number} in campaign {b.active()}")
        if held.get("outcome") == "pending" and cluster.state(held["jobs"]) != "running":
            write_json(path, {**held, "outcome": "collecting"}, indent=2)
            go = True
        else:
            go = False
    if not go:
        if held.get("outcome") in ("pending", "collecting") and not held.get("answer"):
            return replies.success({"bench": name, "trial": number, "state": "running",
                                    "jobs": [{k: j[k] for k in ("id", "plan", "log")} for j in held["jobs"]]})
        _jobs_ended(held)
        if held.get("answer"):
            return held["answer"]
        return replies.success({"bench": name, "trial": number, "state": "done", "verdict": held.get("verdict"),
                                "kind": held.get("kind"), "values": held.get("values")}, why=held.get("why", ""))
    record = collected(b, held)
    if record.get("machine"):
        write_json(os.path.join(b.trial_dir(number), "machine.json"), record["machine"], indent=2)
    if number == 0:
        answer = finish_baseline(b, record, list(held.get("steps") or []))
    else:
        rec = {k: v for k, v in b.campaign().items() if k != "pending"}
        b.save_campaign(rec)
        warnings = list(held.get("warnings") or [])
        if b.cfg.target.build_on != "login" and snapshots.differing(b.ws, b.files(number)):
            warnings.append("code.paths changed while the job ran: it built what was on disk when it started, "
                            "which may not be the trial's snapshot")
        settle_with = judge_rebaseline if held.get("rebaseline") else judge_trial
        answer = settle_with(b, rec, record, held.get("incumbent", 0), held.get("note", ""), warnings)
    answer = {**answer, "state": "crashed" if record["outcome"] in _DID_NOT_RUN else "done"}
    settled = read_json(path, {}) or {}
    write_json(path, {**settled, "answer": answer}, indent=2)
    return answer
