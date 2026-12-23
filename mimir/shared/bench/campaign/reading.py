"""A bench read back: its views and what it last measured."""

from __future__ import annotations

import os
import shutil

from ...atomic import read_json
from ...paths.work_root import PROXY_STORE_DIRNAME, workspace_root
from .. import migrate, replies, snapshots
from ..errors import BenchError
from ..store import BenchStore, name_problem
from . import final
from .doctor import commands_missing, doctor
from .gain import campaign_gain
from .judging import drop_copies
from .manual import MANUAL
from .records import Bench, is_base
from .tries import settle

VIEWS = ("overview", "trial", "final", "trials", "diff", "log", "metrics", "config", "usage", "doctor", "import", "help")


def _summary(b: Bench) -> dict:
    rec, best, rows = b.campaign(), b.best() if b.active() else {}, b.ledger() if b.active() else []
    primary = b.cfg.goal.metric
    return {"bench": b.name, "workspace": b.ws.root, "goal": {"metric": primary, "direction": b.cfg.goal.direction},
            "target": "local" if b.cfg.target.local else f"{b.cfg.target.scheduler}:{b.cfg.target.partition}",
            "campaign": {"id": rec.get("id"), "status": rec.get("status")} if rec else None,
            "baseline": (rec.get("baseline") or {}).get(primary) if rec else None,
            **(campaign_gain(b, rec, best) if best else {"best": None}),
            "trials": sum(1 for r in rows if not is_base(r)),
            "budget": {"max_trials": b.cfg.budget.max_trials, "max_node_hours": b.cfg.budget.max_node_hours},
            "running": rec.get("pending") if rec else None,
            "last": rows[-1] if len(rows) > 1 else None,
            **({"broken": broken} if (broken := commands_missing(b.ws, b.cfg)) else {})}


def previous(b: Bench) -> dict:
    """What a bench whose campaign holds no trial yet (none open, or its baseline still
    measured) last measured: the latest other campaign with trials, its baseline, best, gain
    and trials (``previous``), and, when the latest campaign is a setup that failed, where
    and why (``setup_failed``)."""
    cdir = os.path.join(b.dir(), "campaigns")
    try:
        ids = sorted((c for c in os.listdir(cdir) if not name_problem("", c)), reverse=True)
    except OSError:
        return {}
    out: dict = {}
    latest = b.campaign(ids[0]) if ids else {}
    if latest.get("status") == "failed":
        held = read_json(os.path.join(b.trial_dir(0, ids[0]), "trial.json"), {}) or {}
        tail = [line for line in str(held.get("stderr_tail") or "").splitlines() if line.strip()][-3:]
        out["setup_failed"] = {"campaign": ids[0], "ended": latest.get("ended"),
                               "stopped_at": held.get("stopped_at"), "cause": held.get("cause"),
                               "stderr_tail": "\n".join(tail)[-400:]}
    primary, active = b.cfg.goal.metric, b.active()
    for cid in ids:
        rows = b.ledger(cid) if cid != active else []
        if not rows:
            continue
        rec, best = b.campaign(cid), b.best(cid)
        out["previous"] = {"campaign": {"id": cid, "status": rec.get("status"), "ended": rec.get("ended")},
                           "baseline": (rec.get("baseline") or {}).get(primary),
                           **(campaign_gain(b, rec, best, cid) if best else {"best": None}),
                           "trials": sum(1 for r in rows if not is_base(r))}
        break
    return out


def _import_view(path: str) -> dict:
    """What each proxy of the store *path* becomes, and the call that sets it up."""
    found = migrate.drafts(path)
    for row in found["proxies"]:
        if "fields" in row:
            row["setup"] = replies.proposal("bench_setup", name=row["bench"], from_proxy=found["store"])
    return replies.success(found, why="each proxy drafted as a bench; bench_setup(from_proxy=...) writes it, "
                                      "copies its sessions' records into lab/history and measures its baseline")


def _final_view(b: Bench, cid: str) -> dict:
    """The checks campaign *cid* ended on, judged here once their job ended."""
    held = final.read_back(b, cid)
    if not held:
        raise BenchError(f"no last check in campaign {cid}" if cid else f"{b.name} has closed no campaign",
                         hint="bench_decide(action='end') runs them as it closes a campaign.")
    if held["state"] == "done":
        drop_copies(b, cid)
    return replies.success({"bench": b.name, "campaign": cid, **final.said(held)}, warnings=list(final.warnings(held)))


def status(store: BenchStore, name: str = "", what: str = "overview", trial: int | None = None,
           path: str = "", campaign_id: str = "") -> dict:
    if what not in VIEWS:
        raise BenchError(f"what is one of {', '.join(VIEWS)}")
    if what == "help":
        return replies.success({"manual": MANUAL})
    if what == "import":
        return _import_view(path or workspace_root())
    if not name:
        if what == "usage":
            return replies.success(store.usage())
        rows = []
        for n in store.names():
            try:
                rows.append(_summary(Bench.open(store, n)))
            except BenchError as exc:
                rows.append({"bench": n, "error": exc.cause})
        legacy = os.path.join(workspace_root(), PROXY_STORE_DIRNAME)
        if os.path.isfile(os.path.join(legacy, "registry.json")):
            return replies.success({"dir": store.dir, "benches": rows, "proxy_store": legacy},
                                   next=replies.proposal("bench_status", what="import"),
                                   warnings=[f"{legacy} holds proxies of the server benches replace: "
                                             "bench_status(what='import') says what each becomes (/bench import)"])
        return replies.success({"dir": store.dir, "benches": rows},
                               next=None if rows else replies.proposal("bench_setup", name="<name>", fields={}))
    b = Bench.open(store, name)
    if what == "overview":
        return replies.success(_summary(b))
    if what == "config":
        with open(store.config_path(name), encoding="utf-8") as fh:
            return replies.success({"bench": name, "path": store.config_path(name), "text": fh.read()})
    if what == "usage":
        return replies.success({**store.usage(name), "free_bytes": shutil.disk_usage(store.dir).free})
    if what == "doctor":
        return replies.success(doctor(store, b.ws, b.cfg))
    if what == "trial":
        return settle(store, name, trial, campaign_id)
    if what == "final":
        return _final_view(b, campaign_id or b.last())
    if not b.active():
        raise BenchError(f"{name} has no campaign open, so no trial to read")
    if what == "trials":
        return replies.success({"bench": name, "campaign": b.active(), "trials": b.ledger()})
    best = b.best()
    number = best["trial"] if trial is None else trial
    held = read_json(os.path.join(b.trial_dir(number), "trial.json"))
    if not held:
        raise BenchError(f"no trial {number} in campaign {b.active()}")
    if what == "metrics":
        return replies.success({"bench": name, "trial": number, "values": held.get("values"), "draws": held.get("draws"),
                                "checks": held.get("checks"), "bounds": held.get("bounds")})
    if what == "log":
        logs = {}
        for d, _dirs, files in os.walk(b.trial_dir(number)):
            for f in sorted(files):
                if f.endswith(".log"):
                    with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                        logs[os.path.relpath(os.path.join(d, f), b.trial_dir(number))] = fh.read()[-4000:]
        return replies.success({"bench": name, "trial": number, "logs": logs})
    row = next((r for r in b.ledger() if r["trial"] == number), {})
    against = int(row.get("incumbent") or 0)
    return replies.success({"bench": name, "trial": number, "against": against,
                            "diff": snapshots.diff(store.blobs(name), b.files(against), b.files(number))[:200_000]})
