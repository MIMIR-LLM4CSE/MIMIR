"""Trial 0: the code as it is measured, its outputs made the reference, the campaign opened."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone

from ...clock import utc_iso
from ...atomic import write_json
from ...cluster import cpu_facts
from .. import build_trace, measure, replies, runner, snapshots, uncompared
from ..errors import BenchError
from ..ratchet import NOISE_CEILING
from ..store import tree_bytes
from . import running
from .judging import margins_of, prune
from .launch import gpu_warning, machine_said, no_profile_running, pending_answer, start_trial
from .outside import outside_left, outside_state
from .records import Bench, close_campaign, ledger_row, seal_program, unit_of, write_record
from .trial import baseline_reference, check_trial
from .turns import keep_copy

# Above this the reference's outputs are worth a word: every trial reads as much again here.
REFERENCE_WARN_BYTES = 2 * 1024**3


def measure_baseline(b: Bench, steps: list[dict]) -> dict:
    """Trial 0 of a new campaign, started: measured at once here, or submitted and
    finished when its job has ended (``settle``)."""
    no_profile_running(b)
    # The stamp resolves to the second, and a setup retried within it would reopen the
    # campaign that just failed: a suffix keeps each one its own, and the order.
    stamp = cid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    n = 2
    while os.path.exists(b.store.campaign(b.name, cid)):
        cid, n = f"{stamp}-{n}", n + 1
    os.makedirs(b.store.campaign(b.name, cid))
    write_json(os.path.join(b.dir(), "active.json"), {"campaign": cid})
    files = snapshots.take(b.ws, b.store.blobs(b.name), b.tracked())
    snapshots.save(os.path.join(b.trial_dir(0), "manifest.json"), files, trial=0)
    b.save_campaign({"id": cid, "status": "measuring", "started": utc_iso(), "workspace": b.ws.root,
                     "outside": outside_state(b.ws, list(b.cfg.code_paths))})
    with running.holding(b) as held:
        held.announce(0)
        try:
            _keep_known(b)
            record = start_trial(b, 0, b.trial_dir(0))
        except running.Stopped as exc:
            record = {"trial": 0, "outcome": "stopped", "cause": exc.cause}
        except BenchError:
            close_campaign(b, cid, "failed")
            raise
    if record["outcome"] == "pending":
        write_record(b, 0, {**record, "steps": steps})
        return pending_answer(b, record, why="the baseline's job is submitted; its answer comes when it ends")
    return finish_baseline(b, record, steps)


def _keep_known(b: Bench) -> None:
    """Copy the known answers ([check] references) into the campaign's reference, where nothing
    a trial edits reaches them."""
    if b.cfg.check is None or not b.cfg.check.references:
        return
    source = runner.references_dir(b.ws, b.cfg)
    for case in b.cfg.cases or runner.cases_of(b.cfg):
        if os.path.isdir(held := os.path.join(source, case.name)):
            shutil.copytree(held, runner.outputs_dir(runner.known_dir(b.reference_dir()), case.name))


def finish_baseline(b: Bench, record: dict, steps: list[dict]) -> dict:
    """The baseline measured: checked against its own outputs, which become the reference,
    its draws' spread the noise, and the campaign open with it as the best."""
    cid = b.active()

    def stop(step: str, hint: str, cause: str, **fields: object) -> dict:
        write_record(b, 0, {**record, "verdict": "failed", "stopped_at": step})
        close_campaign(b, cid, "failed")
        return replies.failure(BenchError(f"the setup stopped at the {step}: {cause}", hint=hint),
                               next=replies.proposal("bench_setup", name=b.name, from_step="build"),
                               fields={"bench": b.name, "stopped_at": step,
                                       "steps": [*steps, {"step": step, "ok": False, "cause": cause, **fields}]})

    if record["outcome"] == "build_failed":
        return stop("build", "Fix the build, then set up again from the build.", record["cause"],
                    **record.get("build", {}), stderr_tail=record.get("stderr_tail", ""))
    steps.append({"step": "build", "ok": True, **record.get("build", {})})
    if record["outcome"] == "gpu_preflight":
        return stop("run", "The job held fewer GPUs than [target] gpus asks: check the partition and its "
                           "GPU request (gres, or the queue's own) before the code.", record["cause"])
    if record["outcome"] != "measured":
        return stop("run", "Fix the run, then set up again from the build.", record.get("cause") or record["outcome"],
                    outcome=record["outcome"], stderr_tail=record.get("stderr_tail", ""))
    primary = b.cfg.goal.metric
    if primary not in record["values"]:
        return stop("run", f"[goal] names a metric the run measures, or the run prints {primary}=<value>.",
                    f"the baseline measured no {primary}: it has {', '.join(sorted(record['values']))}")
    steps.append({"step": "run", "ok": True, "values": record["values"]})
    record = check_trial(b, record, baseline_reference(b), None)
    if record["outcome"] != "measured":
        return stop("check", "The baseline fails its own check, its draws against its first: the code does "
                             "not give the same answer twice (bound the error with of_baseline, which reads "
                             "that spread) or the check is wrong. A known_* bound unmet says the starting code "
                             "is itself that far from the known answer.",
                    record["cause"], checks=record["checks"])
    known = {n: v for n, v in record["values"].items() if n.startswith(runner.KNOWN)}
    steps.append({"step": "check", "ok": True, "cases": len(record["checks"]),
                  **({"against_the_known_answer": known} if known else {})})
    ref = b.reference_dir()
    outputs = os.path.join(b.trial_dir(0), "outputs")
    if os.path.isdir(outputs):
        shutil.copytree(outputs, os.path.join(ref, "outputs"), dirs_exist_ok=True)
    machine = record.get("machine") or cpu_facts.local_machine()
    snapshots.save(os.path.join(ref, "manifest.json"), b.files(0), campaign=cid)
    write_json(os.path.join(ref, "machine.json"), machine, indent=2)
    steps.append({"step": "reference", "ok": True, "dir": ref})
    noise = measure.noise(record["draws"].get(primary, []))
    margin = margins_of(b, record)[primary]
    warnings = ([f"the baseline's draws spread {noise:.0%}: a gain smaller than that cannot be told from noise"]
                if noise > NOISE_CEILING else [])
    code = [b.ws.path(f) for f in b.ws.expand(list(b.cfg.code_paths))]
    if rebuild := build_trace.rebuild_note(b.ws.root, code, float(record.get("build", {}).get("duration_s") or 0)):
        warnings.append(rebuild)
    if unverified := gpu_warning(b, record.get("machine") or {}):
        warnings.append(unverified)
    if clock := measure.clock_warning(record.get("cases") or [], primary):
        warnings.append(clock)
    if load := measure.load_warning(record.get("cases") or []):
        warnings.append(load)
    measured_s = sum(sum(d.get("wall_s", 0.0) for d in c.get("draws") or []) for c in record.get("cases") or [])
    if unread := uncompared.warning(b.ws, b.cfg, b.trial_dir(0)):
        warnings.append(unread)
    if cost := measure.build_warning(float(record.get("build", {}).get("duration_s") or 0), measured_s):
        warnings.append(cost)
    if (held := tree_bytes(os.path.join(ref, "outputs"))) > REFERENCE_WARN_BYTES:
        warnings.append(f"the reference's outputs take {held / 1024**3:.1f} GB: every trial writes as much and its "
                        "fields are compared with them on this machine. Smaller cases, or fewer fields written, "
                        "make each trial cheaper")
    phases = measure.phases(record.get("cases") or [])
    if b.cfg.run.phases and not phases:
        warnings.append("run.phases.regex found no phase in the run's output: no trial will say where its time moved")
    steps.append({"step": "baseline", "ok": True, "value": record["values"][primary],
                  **({"phases": phases} if phases else {}), "noise_pct": round(noise * 100, 2),
                  "margin_pct": round(margin * 100, 2), "draws": record["draws"].get(primary)})
    b.save_campaign({**b.campaign(), "status": "active", "machine": machine, "noise": noise, "margin": margin,
                     "baseline": record["values"]})
    write_record(b, 0, {**record, "verdict": "baseline", "kind": "baseline"})
    write_json(os.path.join(b.campaign_dir(), "best.json"),
               {"trial": 0, "values": record["values"], "draws": record["draws"]}, indent=2)
    b.write_ledger([ledger_row(record, "baseline", "baseline", None, "the baseline")])
    outside_left(b)
    keep_copy(b, 0)
    prune(b)
    seal_program(b)
    steps.append({"step": "campaign", "ok": True, "campaign": cid})
    return replies.success({"bench": b.name, "campaign": cid, "trial": 0, "steps": steps,
                            "baseline": {"value": record["values"][primary], "unit": unit_of(primary)},
                            "machine": machine_said(machine, True)},
                           next=replies.proposal("bench_try", name=b.name, note="<what this trial changes>"),
                           warnings=warnings, why="the baseline is measured; edit code.paths, then try")
