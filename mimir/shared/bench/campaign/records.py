"""A bench and its campaigns' records: where each file is, what a ledger row holds, how a campaign
opens and closes, and the seal on the measured program meanwhile."""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from ... import exec_seals
from ...atomic import read_json, write_json
from ...paths.state import active_session_id, workspace_id
from .. import config as config_mod, runner, snapshots
from ..config import BenchConfig
from ..errors import BenchError
from ..profiling import PROFILE_FILE
from ..store import BenchStore
from ..workspace import Workspace

# Above this a bench's directory is worth a word in every answer.
WARN_BYTES = int(float(os.environ.get("MIMIR_BENCH_WARN_GB", "5")) * 1024**3)


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Bench:
    """One bench: its store, its workspace, its name and its configuration."""

    store: BenchStore
    ws: Workspace
    name: str
    cfg: BenchConfig

    @classmethod
    def open(cls, store: BenchStore, name: str, root: str = "") -> "Bench":
        path = store.config_path(name)
        if not os.path.isfile(path):
            raise BenchError(f"no bench named {name!r} in {store.dir}",
                             hint="bench_status() lists the benches; bench_setup(name=..., fields=...) makes one.")
        held = (store.index().get(name) or {}).get("workspace")
        ws = Workspace.at(root or held or os.getcwd()).of_files(store.files(name))
        return cls(store, ws, name, config_mod.load(path))

    # ── paths and records ──────────────────────────────────────────────────

    def dir(self) -> str:
        return self.store.bench(self.name)

    def active(self) -> str:
        return str((read_json(os.path.join(self.dir(), "active.json"), {}) or {}).get("campaign") or "")

    def last(self) -> str:
        """The campaign closed last, "" before any."""
        return str((read_json(os.path.join(self.dir(), "last.json"), {}) or {}).get("campaign") or "")

    def campaign_dir(self, cid: str = "") -> str:
        return self.store.campaign(self.name, cid or self.active())

    def campaign(self, cid: str = "") -> dict:
        cid = cid or self.active()
        return (read_json(os.path.join(self.campaign_dir(cid), "campaign.json"), {}) or {}) if cid else {}

    def save_campaign(self, record: dict) -> None:
        write_json(os.path.join(self.campaign_dir(record["id"]), "campaign.json"), record, indent=2)

    def best(self, cid: str = "") -> dict:
        return read_json(os.path.join(self.campaign_dir(cid), "best.json"), {}) or {}

    def ledger(self, cid: str = "") -> list[dict]:
        rows = []
        with contextlib.suppress(OSError):
            with open(os.path.join(self.campaign_dir(cid), "ledger.jsonl"), encoding="utf-8") as fh:
                for line in fh:
                    with contextlib.suppress(ValueError):
                        rows.append(json.loads(line))
        return rows

    def write_ledger(self, rows: list[dict], cid: str = "") -> None:
        path = os.path.join(self.campaign_dir(cid), "ledger.jsonl")
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)
        os.replace(tmp, path)

    def trial_dir(self, number: int, cid: str = "") -> str:
        return self.store.trial(self.name, cid or self.active(), number)

    def reference_dir(self, cid: str = "") -> str:
        return self.store.reference(self.name, cid or self.active())

    def files(self, trial: int, cid: str = "") -> dict:
        return snapshots.load(os.path.join(self.trial_dir(trial, cid), "manifest.json"))

    def lab(self, *parts: str) -> str:
        """A path among the records kept around the ratchet: profiles, requests, merges."""
        return os.path.join(self.store.lab(self.name), *parts)

    def profiling(self) -> dict | None:
        """The last profile asked of the scheduler's nodes: its jobs and its ``state``."""
        return read_json(self.lab("profiling.json"))

    def profile(self, trial: int, cid: str = "") -> dict | None:
        """Trial *trial*'s profile (``lab_profile`` with its files on disk), or None. A
        rebaseline holds the files of the best it measured again: without a profile of
        its own, it has that one's, unless the way they are built or run changed."""
        cid = cid or self.active()
        found = read_json(self.lab("profiles", cid, f"trial-{trial}", PROFILE_FILE))
        if found is not None or not trial:
            return found
        row = next((r for r in self.ledger(cid) if r.get("trial") == trial), {})
        if row.get("kind") == "rebaseline" and row.get("incumbent") is not None and not row.get("configured"):
            return self.profile(row["incumbent"], cid)
        return None

    def tracked(self, also: dict | None = None) -> list[str]:
        """The files code.paths covers now, and those a manifest names (gone since, maybe)."""
        return sorted(set(self.ws.expand(list(self.cfg.code_paths))) | set(also or {}))


# The ledger's kinds of a row that measured the best as the base of what follows, not a
# change: the campaign's start and each rebaseline.
BASE_KINDS = ("baseline", "rebaseline")


def is_base(row: dict) -> bool:
    """Whether *row* measured the best's files rather than a change: the start, or a
    rebaseline, settled or not."""
    return row.get("kind") in BASE_KINDS or bool(row.get("rebaseline"))


def unit_of(metric: str) -> str:
    return "s" if metric.endswith("_s") else ""


def ledger_row(record: dict, verdict: str, kind: str, incumbent: int | None, why: str, note: str = "") -> dict:
    return {"trial": record["trial"], "at": now_utc(), "note": note, "verdict": verdict, "kind": kind,
            "incumbent": incumbent, "values": record.get("values", {}), "why": why,
            "feasible": record.get("outcome") == "measured",
            **({"beside": record["beside"]["values"]} if record.get("beside") else {}),
            **_cost(record),
            **{k: record[k] for k in ("node_hours", "configured", "counted", "expects") if k in record}}


def _cost(record: dict) -> dict:
    """When a trial started, the seconds its build and its runs took, and the session it was for;
    each only when known."""
    built = (record.get("build") or {}).get("duration_s")
    ran = [d.get("wall_s") or 0.0 for c in record.get("cases") or [] for d in c.get("draws") or []]
    held = {"started": record.get("started"), "build_s": built, "run_s": round(sum(ran), 3) if ran else None,
            "session": active_session_id()}
    return {k: v for k, v in held.items() if v not in (None, "")}


def write_record(b: Bench, number: int, record: dict) -> None:
    write_json(os.path.join(b.trial_dir(number), "trial.json"), record, indent=2)


def open_campaign(b: Bench) -> dict:
    rec = b.campaign()
    if rec.get("status") == "measuring":
        raise BenchError(f"{b.name}'s baseline is still running",
                         hint=f"bench_status(name={b.name!r}, what='trial') settles it once its job ends.")
    if rec.get("status") != "active":
        raise BenchError(f"{b.name} has no campaign open",
                         hint=f"bench_setup(name={b.name!r}, from_step='build') measures a baseline and opens one.")
    return rec


def command_values(ws: Workspace, cfg: BenchConfig) -> dict[str, str]:
    """What the commands may name, for a check that renders them without running a trial."""
    return runner.case_values(ws, runner.cases_of(cfg)[0], ".", ".")


SEAL_OWNER = "bench"


def _seal_key(b: Bench) -> str:
    return f"bench-{workspace_id(b.ws.root)}-{b.name}"


def seal_program(b: Bench) -> None:
    """Refuse running the program the run command names, while the campaign is open."""
    try:
        argv = runner.render(b.cfg.run.cmd, command_values(b.ws, b.cfg))
    except BenchError:
        return
    program = ""
    for arg in argv:
        with contextlib.suppress(BenchError):
            if not arg.startswith("-") and os.path.isfile(candidate := b.ws.path(b.ws.rel(arg))):
                program = candidate
                break
    if not program:
        return
    exec_seals.seal(SEAL_OWNER, _seal_key(b), [program],
                    refusal="Running the program under a bench campaign directly is a measurement outside the ratchet.",
                    hint=f"bench_try(name={b.name!r}) runs it, builds it and judges it. bench_decide(name={b.name!r}, "
                         "action='end') closes the campaign and lifts this.",
                    measured=[b.ws.path(f) for f in b.ws.expand(list(b.cfg.code_paths))])


def close_campaign(b: Bench, cid: str, status: str) -> None:
    rec = b.campaign(cid) or {"id": cid}
    b.save_campaign({**rec, "status": status, "ended": now_utc()})
    write_json(os.path.join(b.dir(), "last.json"), {"campaign": cid})
    with contextlib.suppress(OSError):
        os.remove(os.path.join(b.dir(), "active.json"))
    exec_seals.unseal(_seal_key(b))
