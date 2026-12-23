"""What is decided on a campaign: keep, revert, judge, apply, stop, end, clean, delete."""

from __future__ import annotations

import os
import shutil

from ...clock import utc_iso
from ... import jobs
from ...atomic import read_json, write_json
from .. import cluster, replies, snapshots
from ..errors import BenchError
from ..store import BenchStore
from . import final, running
from .gain import campaign_gain
from .judging import config_settled, drop_copies, record_stopped
from .records import Bench, close_campaign, is_base, open_campaign, write_record

DECISIONS = ("keep", "revert", "judge", "apply", "stop", "end", "clean", "delete")


def restore_files(b: Bench, files: dict) -> list[str]:
    """code.paths back to *files*, a file it covers now and *files* lacks removed."""
    target = {**{f: None for f in b.ws.expand(list(b.cfg.code_paths))}, **files}
    return snapshots.restore(b.ws, b.store.blobs(b.name), target)


def _stop(b: Bench, number: int) -> list[str]:
    """Cancel trial *number*'s jobs: the ids cancelled. A failure to cancel raises."""
    held = read_json(os.path.join(b.trial_dir(number), "trial.json"), {}) or {}
    submitted = held.get("jobs") or []
    errors = cluster.cancel(submitted)
    if errors:
        raise BenchError(f"could not cancel trial {number}: {'; '.join(errors)}")
    write_record(b, number, {**held, "outcome": "stopped"})
    return [j["id"] for j in submitted]


def _clean(b: Bench) -> dict:
    """Drop the closed campaigns but the open one and the last (their trials, reference and
    profiles), then the blobs no manifest left names."""
    keep = {b.active(), b.last()} - {""}
    cdir = os.path.join(b.dir(), "campaigns")
    removed: list[str] = []
    with b.store.lock(b.name):
        for cid in sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []:
            if cid in keep:
                continue
            for d in (b.campaign_dir(cid), b.store.reference(b.name, cid), b.lab("profiles", cid)):
                shutil.rmtree(d, ignore_errors=True)
            removed.append(cid)
    collected = b.store.gc(b.name)
    return replies.success({"bench": b.name, "removed": removed, "kept": sorted(keep),
                            "blobs_removed": collected["removed"], "freed_bytes": collected["freed_bytes"]},
                           why=f"{len(removed)} closed campaign(s) and {collected['removed']} unused blob(s) removed")


def _delete(store: BenchStore, name: str) -> dict:
    """Remove the bench *name* whole, refused while a campaign is open."""
    held = read_json(os.path.join(store.bench(name), "active.json"), {}) or {}
    if held.get("campaign"):
        raise BenchError(f"{name} has a campaign open",
                         hint=f"bench_decide(name={name!r}, action='end') closes it first.")
    if not os.path.isdir(store.bench(name)):
        raise BenchError(f"no bench named {name!r}", hint="bench_status() lists them.")
    if os.path.isfile(store.config_path(name)):
        b = Bench.open(store, name)
        final.cancel(b, b.last())
    return replies.success({"bench": name, "freed_bytes": store.remove(name)},
                           why="the bench and everything it kept are gone; the workspace's files are untouched")


def _last_checks(b: Bench, rec: dict, best: dict) -> dict:
    """``final.begin``, whatever stops it told as a check that did not run."""
    try:
        with running.holding(b) as held:
            held.announce(best["trial"], "final")
            return final.begin(b, rec, best, final.watcher(b, rec["id"]))
    except Exception as exc:  # whatever breaks a check, the campaign closes
        return {"state": "done", "rows": [{"check": "best", "status": "not run", "why": str(exc)}]}


def _end(b: Bench, rec: dict, check: bool) -> dict:
    """Close the campaign, its best checked once more (``final``) unless *check* is false; what
    the checks say never keeps it open."""
    if rec.get("pending") is not None:
        _stop(b, rec["pending"])
        config_settled(b, kept=False)
    best, trials = b.best(), sum(1 for r in b.ledger() if not is_base(r))
    gained = campaign_gain(b, rec, best)
    held = _last_checks(b, rec, best) if check else {}
    left = snapshots.differing(b.ws, b.files(best["trial"]))
    close_campaign(b, rec["id"], "ended")
    if held.get("state") != "running":
        drop_copies(b, rec["id"])
    return replies.success({"bench": b.name, "campaign": rec["id"], "trials": trials,
                            "baseline": (rec.get("baseline") or {}).get(b.cfg.goal.metric), **gained,
                            **({"final": final.said(held)} if held else {}),
                            **({jobs.LAUNCHED: final.watcher(b, rec["id"])} if held.get("state") == "running" else {})},
                           warnings=[*final.warnings(held),
                                     *([f"{', '.join(left[:5])} on disk is not the best's (trial {best['trial']}): "
                                        "bench_status(what='diff') shows that trial's edit"] if left else [])],
                           why="the campaign is closed and the run command is free to run again"
                               + ("; the best's last checks are a job: bench_status(what='final') reads them once it ends"
                                  if held.get("state") == "running" else ""))


def decide(store: BenchStore, name: str, action: str, trial: int | None = None, reason: str = "",
           check: bool = True) -> dict:
    if action not in DECISIONS:
        raise BenchError(f"action is one of {', '.join(DECISIONS)}")
    if action == "delete":
        return _delete(store, name)
    b = Bench.open(store, name)
    if action == "clean":
        return _clean(b)
    if action == "stop" and (info := running.stop(b)):
        return replies.success({"bench": name, "stopped": info["trial"], "what": info.get("what", "trial")},
                               why="it was asked to stop: its own answer says stopped")
    running.refuse(b)
    rec = b.campaign()
    if action in ("stop", "end") and rec.get("status") == "measuring":
        stopped = _stop(b, 0)
        close_campaign(b, rec["id"], "stopped")
        return replies.success({"bench": name, "stopped": 0, "jobs": stopped},
                               why="the baseline's jobs are cancelled and the campaign closed")
    if action == "stop" and not b.active() and (cancelled := final.cancel(b, b.last())):
        drop_copies(b, b.last())
        return replies.success({"bench": name, "stopped": "final", "jobs": cancelled},
                               why="the last checks of the closed campaign are cancelled")
    rec = open_campaign(b)
    if action == "stop":
        if rec.get("pending") is None:
            return replies.success({"bench": name, "running": None}, why="no trial is running")
        number = rec["pending"]
        held = read_json(os.path.join(b.trial_dir(number), "trial.json"), {}) or {}
        stopped = _stop(b, number)
        b.save_campaign({k: v for k, v in rec.items() if k != "pending"})
        return record_stopped(b, rec, number, held.get("incumbent", 0), held.get("note", ""),
                              [f"cancelled: {', '.join(stopped) or 'nothing'}"], bool(held.get("rebaseline")))
    if rec.get("pending") is not None and action != "end":
        raise BenchError(f"trial {rec['pending']} is still running",
                         hint="bench_status(what='trial') settles it once its job ends; action='stop' cancels it.")
    rows = b.ledger()
    best = b.best()
    if action == "end":
        return _end(b, rec, check)
    if action == "revert":
        changed = restore_files(b, b.files(best["trial"]))
        return replies.success({"bench": name, "restored_to": best["trial"], "files": changed},
                               next=replies.proposal("bench_try", name=name, note="<another change>"),
                               why="code.paths holds the best's files again")
    row = next((r for r in rows if r["trial"] == trial), None)
    if trial is None or row is None or is_base(row):
        raise BenchError(f"{action} names a settled trial: trial={trial!r}",
                         hint="bench_status(name=..., what='trials') lists them.")
    if action == "apply":
        base = b.files(row["incumbent"] if row.get("incumbent") is not None else 0)
        current = snapshots.take(b.ws, store.blobs(name), b.tracked(b.files(trial)))
        merged, conflicts = snapshots.merge(store.blobs(name), base, current, b.files(trial),
                                            labels=("on disk", f"trial {trial}"))
        if conflicts:
            raise BenchError(f"trial {trial}'s edit overlaps what is on disk in {', '.join(conflicts)}",
                             hint="Nothing was written. bench_status(what='diff', trial=...) shows the edit to apply by hand.")
        changed = restore_files(b, merged)
        return replies.success({"bench": name, "applied": trial, "files": changed},
                               next=replies.proposal("bench_try", name=name, note=f"combine: trial {trial} + ..."),
                               why="the trial's edit is on the files beside what they held; measure the combination")
    if not reason.strip():
        raise BenchError(f"{action} records a judgement: give its reason")
    with store.lock(name):
        for r in rows:
            if r["trial"] == trial:
                r["judged"] = {"action": action, "reason": reason, "at": utc_iso()}
        if action == "keep":
            held = read_json(os.path.join(b.trial_dir(trial), "trial.json"), {}) or {}
            if held.get("outcome") != "measured":
                raise BenchError(f"trial {trial} measured nothing to keep ({held.get('outcome')})")
            write_json(os.path.join(b.campaign_dir(), "best.json"),
                       {"trial": trial, "values": held["values"], "draws": held["draws"], "judged": reason}, indent=2)
        else:  # judge: the ratchet kept it, the judgement does not
            if best.get("trial") == trial:
                back = row.get("incumbent") or 0
                held = read_json(os.path.join(b.trial_dir(back), "trial.json"), {}) or {}
                write_json(os.path.join(b.campaign_dir(), "best.json"),
                           {"trial": back, "values": held.get("values", {}), "draws": held.get("draws", {})}, indent=2)
        b.write_ledger(rows)
    now_best = b.best()["trial"]
    changed = restore_files(b, b.files(now_best))
    return replies.success({"bench": name, "best": now_best, "files": changed}, why=f"recorded: {reason}")
