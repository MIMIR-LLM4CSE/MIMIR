"""A bench read back: its views and what it last measured."""

from __future__ import annotations

import os
import shutil
from collections import Counter

from ...atomic import read_json
from ...paths.work_root import PROXY_STORE_DIRNAME, workspace_root
from .. import migrate, replies, snapshots
from ..errors import BenchError
from ..ratchet import relative
from ..store import BenchStore, name_problem
from . import final, running
from .doctor import commands_missing, doctor
from .gain import campaign_gain, curve
from .judging import drop_copies
from .manual import MANUAL
from .records import Bench, is_base
from .tries import settle

VIEWS = ("overview", "campaigns", "trial", "final", "trials", "efficiency", "diff", "log", "metrics", "config", "usage", "doctor", "import", "help")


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
            **_doing(b, rec),
            **_to_bound(b, rec, best),
            "last": rows[-1] if len(rows) > 1 else None,
            **({"broken": broken} if (broken := commands_missing(b.ws, b.cfg)) else {})}


def _doing(b: Bench, rec: dict) -> dict:
    """The trial running, submitted or here, and with it, here, since when and its note; ``doing``
    is trial, or final for the last checks."""
    here = running.now(b)
    if not here:
        return {"running": rec.get("pending") if rec else None}
    return {"running": here["trial"], "doing": here["what"], "since": here["since"], "running_note": here.get("note", "")}


def _to_bound(b: Bench, rec: dict, best: dict) -> dict:
    """[goal] bound, and the gain the best leaves to it, in %."""
    bound = b.cfg.goal.bound
    if bound is None:
        return {}
    held = campaign_gain(b, rec, best)["best"]["on_start"] if best else None
    share = relative(bound, held, b.cfg.goal.direction)
    return {"bound": bound, **({"left_pct": round((1 - share) * 100, 2)} if share is not None else {})}


def _campaigns(b: Bench) -> list[dict]:
    """Every campaign the bench kept, the latest first."""
    out = []
    for cid in campaign_ids(b):
        rec, best, rows = b.campaign(cid), b.best(cid), b.ledger(cid)
        checks = [row["check"] for row in final.record(b, cid).get("rows") or [] if row["status"] == "failed"]
        out.append({"campaign": cid, "status": rec.get("status"), "started": rec.get("started"), "ended": rec.get("ended"),
                    "trials": sum(1 for r in rows if not is_base(r)),
                    **(campaign_gain(b, rec, best, cid) if best else {"best": None}),
                    **({"failed_checks": checks} if checks else {})})
    return out


def campaign_ids(b: Bench) -> list[str]:
    try:
        return sorted((c for c in os.listdir(os.path.join(b.dir(), "campaigns")) if not name_problem("", c)), reverse=True)
    except OSError:
        return []


def _efficiency(b: Bench, cid: str) -> dict:
    """What campaign *cid*'s trials cost and brought: the seconds building and running, the
    node-hours, each over the gains kept. A cost a row does not hold (an older record) is
    left out, and ``timed`` says how many rows gave one."""
    rows = [r for r in b.ledger(cid) if not is_base(r)]
    kept = [p for p in curve(b, cid) if p["kept"] and not p["base"]]
    timed = [r for r in rows if "run_s" in r or "build_s" in r]
    spent = {k: round(sum(r.get(k) or 0.0 for r in rows), 3) for k in ("build_s", "run_s", "node_hours")
             if any(k in r for r in rows)}
    kinds = Counter(r.get("kind") for r in rows)
    guessed = [{"trial": r["trial"], "expected_pct": r["expects"], "verdict": r.get("verdict")} for r in rows if "expects" in r]
    return {"campaign": cid, "trials": len(rows), "kept": len(kept), "kinds": dict(kinds), "timed": len(timed),
            "spent": spent, **({"per_kept_gain": {k: round(v / len(kept), 3) for k, v in spent.items()}} if kept else {}),
            **campaign_gain(b, b.campaign(cid), b.best(cid), cid), **({"expected": guessed} if guessed else {})}


def previous(b: Bench) -> dict:
    """What a bench whose campaign holds no trial yet (none open, or its baseline still
    measured) last measured: the latest other campaign with trials, its baseline, best, gain
    and trials (``previous``), and, when the latest campaign is a setup that failed, where
    and why (``setup_failed``)."""
    ids = campaign_ids(b)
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
                           "trials": sum(1 for r in rows if not is_base(r)),
                           **({"final": final.said(checks)} if (checks := final.record(b, cid)) else {})}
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
           path: str = "", campaign_id: str = "", against: int | None = None) -> dict:
    """One view of the benches, or of *name*: of its open campaign, else of the last, or of
    *campaign_id*; a diff is *against* the trial's incumbent unless one is given."""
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
    if what == "campaigns":
        return replies.success({"bench": name, "open": b.active() or None, "campaigns": _campaigns(b)})
    cid = campaign_id or b.active() or b.last()
    if not cid or not b.campaign(cid):
        raise BenchError(f"{name} has no campaign {cid or 'yet'}", hint="bench_status(what='campaigns') lists them.")
    held_in = {"bench": name, "campaign": cid}
    if what == "trials":
        return replies.success({**held_in, "trials": b.ledger(cid)})
    if what == "efficiency":
        return replies.success({**held_in, **_efficiency(b, cid)})
    number = b.best(cid).get("trial", 0) if trial is None else trial
    where = b.trial_dir(number, cid)
    held = read_json(os.path.join(where, "trial.json"))
    if not held:
        raise BenchError(f"no trial {number} in campaign {cid}", hint="bench_status(what='trials') lists them.")
    if what == "metrics":
        return replies.success({**held_in, "trial": number, "values": held.get("values"), "draws": held.get("draws"),
                                "checks": held.get("checks"), "bounds": held.get("bounds")})
    if what == "log":
        logs = {}
        for d, _dirs, files in os.walk(where):
            for f in sorted(files):
                if f.endswith(".log"):
                    with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                        logs[os.path.relpath(os.path.join(d, f), where)] = fh.read()[-4000:]
        return replies.success({**held_in, "trial": number, "logs": logs})
    if against is None:
        row = next((r for r in b.ledger(cid) if r["trial"] == number), {})
        against = int(row.get("incumbent") or 0)
    return replies.success({**held_in, "trial": number, "against": against,
                            "diff": snapshots.diff(store.blobs(name), b.files(against, cid), b.files(number, cid))[:200_000]})
