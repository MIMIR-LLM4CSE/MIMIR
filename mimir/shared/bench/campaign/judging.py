"""A measured trial held against the best: the verdict, its record, and the base moved by a
rebaseline."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, replace

from ...atomic import read_json, write_json
from .. import ceiling, measure, replies, snapshots
from ..config import BenchConfig
from ..metric_catalog import NOISY_METRICS
from ..ratchet import RANK_MIN_DRAWS, better_by_rank, objectives_verdict, relative
from .confirm import MODEST, doubtful, measured_again
from .gain import campaign_gain
from .launch import gpu_warning, gpus_said, machine_said, unpaired_said
from .outside import outside_left
from .records import Bench, WARN_BYTES, ledger_row, unit_of, write_record
from .trial import check_trial, held_to
from .turns import copy_of, keep_copy


def _objectives(cfg: BenchConfig) -> list[dict]:
    return [{"metric": cfg.goal.metric, "goal": cfg.goal.direction}, *cfg.goal.also]


def margins_of(b: Bench, best: dict) -> dict[str, float]:
    """Each objective's margin, read on the draws of *best* (a trial's record or best.json):
    it follows the best as trials are kept, and each objective moves by its own noise."""
    return measure.margins(best.get("draws") or {}, [o["metric"] for o in _objectives(b.cfg)])


def ceiling_said(b: Bench, best: dict, files: dict) -> str | None:
    """Amdahl's bound on an edit, from the best's profile, for a single time to minimise."""
    objectives = _objectives(b.cfg)
    if len(objectives) != 1 or objectives[0]["goal"] != "min" or objectives[0]["metric"] not in NOISY_METRICS:
        return None
    before = b.files(best["trial"])
    changed = snapshots.changed(before, files)
    return ceiling.warning(b.profile(best["trial"]), changed, [f for f, sha in before.items() if sha], b.ws.root,
                           margins_of(b, best)[objectives[0]["metric"]])


def not_comparable_here(b: Bench, rec: dict, machine: dict) -> str:
    """Why a trial timed on *machine* cannot be held against the base; "" when it can."""
    base = rec.get("machine") or {}
    if machine.get("machine_signature") != base.get("machine_signature"):
        return (f"this machine ({machine.get('host')}) is not the base's ({base.get('host')}): run where the base "
                "ran, or rebaseline here (bench_try(rebaseline=true))")
    pinned = base.get("power")
    if b.cfg.goal.metric in NOISY_METRICS and pinned and machine.get("power") and machine["power"] != pinned:
        return (f"the clock is set otherwise than for the base (now {machine['power']}, then {pinned}): a governor "
                "or turbo switched moves the time as much as an edit; set it back, or rebaseline "
                "(bench_try(rebaseline=true))")
    return ""


@dataclass(frozen=True)
class _Judged:
    """Values held against the best's: the ratchet's verdict, the objectives bettered and
    worsened, the primary's margin, and whether its median moved past that margin."""

    verdict: str | None
    better: list[str]
    worse: list[str]
    margin: float
    moved: bool


def _against(b: Bench, best: dict, record: dict) -> _Judged:
    """*record*, measured and checked, against *best*, by the margins and the rank test."""
    primary, direction = b.cfg.goal.metric, b.cfg.goal.direction
    margins = margins_of(b, best)
    new, old = record["draws"].get(primary, []), best.get("draws", {}).get(primary, [])
    ranks = ((better_by_rank(new, old, direction), better_by_rank(old, new, direction))
             if min(len(new), len(old)) >= RANK_MIN_DRAWS else (None, None))
    verdict, better, worse = objectives_verdict(True, record["values"], best.get("values"), _objectives(b.cfg),
                                                margins, ranks=ranks)
    value, held = record["values"].get(primary), best.get("values", {}).get(primary)
    moved = value is not None and held is not None and abs(value - held) > abs(held) * margins[primary]
    return _Judged(verdict, better, worse, margins[primary], moved)


def _as_run_beside(best: dict, record: dict) -> dict:
    """*best* as it ran by turns with *record* in the same job; as recorded when it did not."""
    beside = record.get("beside")
    if not beside:
        return best
    return {**best, **{k: {**(best.get(k) or {}), **beside[k]} for k in ("values", "draws")}}


def _node_warning(b: Bench, best: dict, record: dict) -> str:
    """Said of a modest gain timed on other nodes than the best's; "" for any other."""
    there = read_json(os.path.join(b.trial_dir(best["trial"]), "machine.json"), {}) or {}
    ran, held = (sorted(m.get("hosts") or [m.get("host") or ""]) for m in (record.get("machine") or {}, there))
    primary = b.cfg.goal.metric
    share = relative(record["values"].get(primary), best["values"].get(primary), b.cfg.goal.direction)
    if b.cfg.target.local or record.get("beside") or ran == held or share is None or 1 - share >= MODEST:
        return ""
    return (f"this gain is modest and was timed on {', '.join(ran)}, the best on {', '.join(held)}: two nodes of a kind "
            "differ by a few percent. [target] pair = true runs both in each job")


def _looked_at_again(b: Bench, best: dict, record: dict, held: _Judged, warnings: list[str]) -> tuple[_Judged, dict]:
    """*held* once a modest gain on the goal its draws leave in doubt was measured again beside
    the best (``confirm``), kept in *record*; a gain past the margin that the draws did not
    bear out is given the same chance."""
    primary = b.cfg.goal.metric
    unproven = held.moved and not held.better and not held.worse
    if not (unproven or held.verdict == "accept" and primary in held.better) or not doubtful(b, best, record, held.margin):
        return held, {}
    record["again"] = again = measured_again(b, best, record)
    if "not_run" in again:
        if held.verdict == "accept":
            warnings.append(f"this gain is modest and was measured once: {again['not_run']}. Say so with it, or "
                            "raise run.repeat (bench_setup)")
        return held, again
    if again["confirmed"]:
        return replace(held, verdict="accept", better=held.better or [primary]), again
    return replace(held, verdict="reject"), again


def judge_trial(b: Bench, rec: dict, record: dict, incumbent: int, note: str, warnings: list[str]) -> dict:
    """A measured trial checked and judged against the best."""
    best = _as_run_beside(b.best(), record)
    primary = b.cfg.goal.metric
    there = record.get("machine")
    if there and there.get("machine_signature") != (rec.get("machine") or {}).get("machine_signature"):
        return record_verdict(b, rec, record, "incomparable", "machine", incumbent, note, warnings,
                              f"the node ({there.get('host')}, {there.get('cpu_model')}, {gpus_said(there)}) "
                              f"is not the base's kind ({(rec.get('machine') or {}).get('cpu_model')}, "
                              f"{gpus_said(rec.get('machine') or {})}): pin [target] constraint, or rebaseline "
                              "(bench_try(rebaseline=true))")
    if record["outcome"] == "measured":
        record = check_trial(b, record, b.reference_dir(), held_to(b, rec))
    if record["outcome"] != "measured":
        return record_verdict(b, rec, record, "reject", record["outcome"], incumbent, note, warnings, record.get("cause", ""))
    if unverified := gpu_warning(b, record.get("machine") or {}):
        warnings.append(unverified)
    if clock := measure.clock_warning(record.get("cases") or [], primary):
        warnings.append(clock)
    if load := measure.load_warning(record.get("cases") or []):
        warnings.append(load)
    if record.get("unpaired"):
        warnings.append(unpaired_said(record))
    held = _against(b, best, record)
    held, again = _looked_at_again(b, best, record, held, warnings)
    refuted = again.get("confirmed") is False
    kind = "not_confirmed" if refuted else {"accept": "improved", "tradeoff": "tradeoff"}.get(
        held.verdict or "", "regressed" if held.worse else "overlapping" if held.moved else "within_margin")
    why = {"improved": f"better than the best by more than the {held.margin:.1%} margin",
           "tradeoff": f"better on {', '.join(held.better)}, worse on {', '.join(held.worse)}",
           "regressed": f"worse than the best beyond the margin on {', '.join(held.worse)}",
           "overlapping": f"the median moved past the {held.margin:.1%} margin, but the draws overlap the best's too "
                          f"much to tell it from noise ({len(record['draws'].get(primary, []))} draws): a larger "
                          "run.repeat (bench_setup) would settle it",
           "within_margin": f"within the {held.margin:.1%} margin of the best",
           "not_confirmed": "better than the best at first, not once both were measured again by turns"}[kind]
    if "confirmed" in again:
        why += (f" ({'again' if refuted else 'confirmed'}, by turns: {again['trial']:.4g} against the best's "
                f"{again['best']:.4g}, p = {again['p_value']:.2g} over both measures)")
    if record.get("beside") and primary in record["beside"]["values"]:
        why += f" (the best ran by turns with it in this job: {best['values'][primary]:.4g})"
    if held.verdict == "accept" and (elsewhere := _node_warning(b, best, record)):
        warnings.append(elsewhere)
    if held.verdict == "accept" and (grew := measure.memory_warning(record["values"], best.get("values") or {}, primary)):
        warnings.append(grew)
    return record_verdict(b, rec, record, held.verdict or "reject", kind, incumbent, note, warnings, why)


def judge_rebaseline(b: Bench, rec: dict, record: dict, incumbent: int, note: str, warnings: list[str]) -> dict:
    """A rebaseline measured: checked against the campaign's reference as a trial is, so the
    answer cannot drift from where the campaign started, then the best and the base the
    next trials are judged on, with the machine it ran on. One that fails leaves the base
    as it was, and so does a configuration the best is worse under, on the base's own
    machine, unless it was asked to stay (``_reconfigure``)."""
    change = rec.get("reconfiguring") or {}
    if change:
        record = {**record, "configured": change["configured"]}
    if record["outcome"] == "measured":
        record = check_trial(b, record, b.reference_dir(), held_to(b, rec))
    if record["outcome"] != "measured":
        return record_verdict(b, rec, record, "reject", record["outcome"], incumbent, note, warnings,
                              "the rebaseline did not measure the best's answer: " + (record.get("cause") or record["outcome"])
                              + "; the base is unchanged", rebaseline=True)
    machine = record.get("machine") or read_json(os.path.join(b.trial_dir(record["trial"]), "machine.json"), {}) or {}
    counted = bool(change.get("counted")) and not (machine and not_comparable_here(b, rec, machine))
    if counted:
        record["counted"] = True
    if counted and not change["slower"] and (worse := _against(b, b.best(), record).worse):
        return record_verdict(b, rec, record, "reject", "regressed", incumbent, note, warnings,
                              f"the best is worse on {', '.join(worse)} under this configuration, beyond the margin; "
                              "bench_setup(..., slower=true) keeps it anyway", rebaseline=True)
    b.save_campaign({**b.campaign(), "base": record["trial"], **({"machine": machine} if machine else {})})
    for said in (gpu_warning(b, machine), measure.clock_warning(record.get("cases") or [], b.cfg.goal.metric),
                 measure.load_warning(record.get("cases") or [])):
        if said:
            warnings.append(said)
    return record_verdict(b, rec, record, "baseline", "rebaseline", incumbent, note, warnings,
                          "the best measured again: the next trials are judged against it"
                          + (", and what the configuration changed counts in the gain" if counted else ""), rebaseline=True)


def record_stopped(b: Bench, rec: dict, number: int, incumbent: int, note: str, warnings: list[str],
                   rebaseline: bool) -> dict:
    return record_verdict(b, rec, {"trial": number, "outcome": "stopped", "values": {}}, "reject", "stopped", incumbent,
                          note, warnings, "the trial was stopped before it ended", rebaseline=rebaseline)


def config_settled(b: Bench, kept: bool) -> bool:
    """The rebaseline a change of bench.toml asked for has settled: the text as it was is
    dropped when it was *kept*, written back otherwise; whether it was written back."""
    rec = b.campaign()
    if "reconfiguring" not in rec:
        return False
    if not kept:
        with open(b.store.config_path(b.name), "w", encoding="utf-8") as fh:
            fh.write(rec["reconfiguring"]["before"])
    b.save_campaign({k: v for k, v in rec.items() if k != "reconfiguring"})
    return not kept


def record_verdict(b: Bench, rec: dict, record: dict, verdict: str, kind: str, incumbent: int, note: str,
                   warnings: list[str], why: str, rebaseline: bool = False) -> dict:
    primary = b.cfg.goal.metric
    best = _as_run_beside(b.best(), record)
    write_record(b, record["trial"], {**record, "verdict": verdict, "kind": kind, "why": why, "note": note})
    with b.store.lock(b.name):
        rows = b.ledger()
        rows.append({**ledger_row(record, verdict, kind, incumbent, why, note), **({"rebaseline": True} if rebaseline else {})})
        b.write_ledger(rows)
        if verdict in ("accept", "baseline"):
            write_json(os.path.join(b.campaign_dir(), "best.json"),
                       {"trial": record["trial"], "values": record["values"], "draws": record["draws"]}, indent=2)
        if record.get("outcome") != "not_run":
            outside_left(b)
        if config_settled(b, kept=verdict == "baseline"):
            why += "; bench.toml is as it was before the change"
    if verdict in ("accept", "baseline", "tradeoff") and not os.path.isdir(copy_of(b, record["trial"])):
        keep_copy(b, record["trial"])
    prune(b)
    value, base = record.get("values", {}).get(primary), best.get("values", {}).get(primary)
    out = {"bench": b.name, "trial": record["trial"], "verdict": verdict, "kind": kind,
           "feasible": record.get("outcome") == "measured", "value": value, "unit": unit_of(primary),
           "delta_pct": round((value - base) / base * 100, 2) if isinstance(value, (int, float)) and base else None,
           "noise_pct": round(measure.noise(best.get("draws", {}).get(primary, [])) * 100, 2),
           "best": campaign_gain(b, rec, b.best() or best)["best"],
           "machine": machine_said(read_json(os.path.join(b.trial_dir(record["trial"]), "machine.json"), {}) or {},
                                    kind != "machine")}
    if phases := measure.phases(record.get("cases") or []):
        out["phases"] = measure.phases_moved(phases, _phases_of(b, best.get("trial")))
    if record.get("beside"):
        out["beside"] = base
    if record.get("expects") is not None:
        share = relative(value, base, b.cfg.goal.direction)
        out["gain_pct"], out["expected_pct"] = None if share is None else round((1 - share) * 100, 2), record["expects"]
    if again := record.get("again"):
        out["again"] = {k: v for k, v in again.items() if k != "draws"}
    if record.get("stderr_tail"):
        out["stderr_tail"] = record["stderr_tail"]
    if (used := b.store.usage(b.name)["bytes"]) > WARN_BYTES:
        warnings.append(f"the bench takes {used / 1024**3:.1f} GB under {b.store.dir}: MIMIR_BENCH_DIR or "
                        "MIMIR_STATE_HOME moves it, bench_status(what='usage') details it, "
                        "bench_decide(action='clean') drops the closed campaigns")
    nxt = {"accept": replies.proposal("bench_try", name=b.name, note="<the next change>"),
           "reject": replies.proposal("bench_decide", name=b.name, action="revert"),
           "tradeoff": replies.proposal("bench_decide", name=b.name, action="keep", trial=record["trial"],
                                        reason="<why the trade is worth it>"),
           "baseline": replies.proposal("bench_try", name=b.name, note="<the next change>"),
           }.get(verdict) if kind != "outside" else replies.proposal("bench_try", name=b.name, rebaseline=True)
    if rebaseline and verdict != "baseline":
        nxt = None
    return replies.success(out, next=nxt, warnings=warnings, why=why)


def _phases_of(b: Bench, trial: int | None) -> dict[str, float]:
    """The time of each phase *trial* printed, as ``run.phases`` reads them."""
    held = read_json(os.path.join(b.trial_dir(trial), "trial.json"), {}) if b.cfg.run.phases and trial is not None else {}
    return measure.phases((held or {}).get("cases") or [])


def drop_copies(b: Bench, cid: str) -> None:
    """Remove the runnable copies of the closed campaign *cid*, which nothing runs any more."""
    for row in b.ledger(cid):
        shutil.rmtree(copy_of(b, row["trial"], cid), ignore_errors=True)


def prune(b: Bench) -> None:
    """Drop the outputs ``keep_outputs`` does not keep: every trial's but the best's and the
    baseline's (``best``), every trial's (``none``), none (``all``); those of the draws set aside
    for their check; and every runnable copy but the best's, the baseline's and those a
    judgement may make the best (the last trial's, the one the best replaced)."""
    tdir = os.path.join(b.campaign_dir(), "trials")
    held = [n for n in (os.listdir(tdir) if os.path.isdir(tdir) else []) if n.isdigit()]
    rows = b.ledger()
    runnable = {0, b.best().get("trial"), *(r["trial"] for r in rows[-1:]),
                *(r.get("incumbent") for r in rows if r["trial"] == b.best().get("trial"))}
    for n in held:
        if int(n) not in runnable:
            shutil.rmtree(copy_of(b, int(n)), ignore_errors=True)
    if b.cfg.keep_outputs == "all":
        return
    keep = {0, b.best().get("trial", 0), b.campaign().get("base", 0)} if b.cfg.keep_outputs == "best" else set()
    for n in held:
        shutil.rmtree(os.path.join(tdir, n, "draws"), ignore_errors=True)
        if int(n) not in keep:
            shutil.rmtree(os.path.join(tdir, n, "outputs"), ignore_errors=True)
