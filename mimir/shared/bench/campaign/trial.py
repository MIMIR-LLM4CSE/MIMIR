"""One trial's measurement and the check of its answer against the reference."""

from __future__ import annotations

import os
from functools import partial

from ...atomic import read_json
from .. import measure, measure_queue, runner, uncompared
from ..config import BenchConfig, Case
from ..metrics import evaluate_requirements
from ..ratchet import effective_repeat
from .records import Bench, now_utc

# How long one draw of a case, or a check, may run here.
DRAW_TIMEOUT_S = float(os.environ.get("MIMIR_BENCH_DRAW_TIMEOUT_S", "1800"))
# What a trial's fields are held to when they are compared and no rule bounds a norm: as close
# to the reference as the float type keeps, or as the baseline's own draws are to each other.
DEFAULT_ACCURACY = {"l2_rel": {"lte": 1e-10, "of_baseline": 10.0, "precision_floor": True}}


def _rules(cfg: BenchConfig, compared: bool) -> dict[str, dict]:
    """check.metrics, with DEFAULT_ACCURACY when fields are *compared* and no rule bounds a norm."""
    rules = dict(cfg.check.metrics if cfg.check else {})
    if compared and not any(n in rules for n in runner.NORMS):
        rules.update(DEFAULT_ACCURACY)
    return rules


def _bounds(rules: dict[str, dict], baseline: dict, precision: float) -> list[dict]:
    """*rules* as requirements. ``of_baseline`` (times the baseline's own value: for a norm,
    its run-to-run spread) and ``precision_floor`` (what the reference's float type keeps,
    *precision*) loosen a metric's upper bound to the looser of them; with no upper bound,
    ``of_baseline`` is one."""
    out = []
    for metric, rule in rules.items():
        looser = {}
        if "of_baseline" in rule and isinstance(baseline.get(metric), (int, float)):
            looser["of_baseline"] = baseline[metric] * rule["of_baseline"]
        if rule.get("precision_floor") and precision:
            looser["precision_floor"] = precision
        upper = False
        for op, value in rule.items():
            if op not in ("lt", "lte", "gt", "gte", "eq"):
                continue
            bound = {"metric": metric, "operator": op, "threshold": value}
            if op in ("lt", "lte"):
                upper = True
                by, widest = max(looser.items(), key=lambda kv: kv[1], default=("", value))
                if widest > value:
                    bound.update(threshold=widest, loosened_by=by)
            out.append(bound)
        if not upper and "of_baseline" in looser:
            out.append({"metric": metric, "operator": "lte", "threshold": looser["of_baseline"],
                        "of_baseline": rule["of_baseline"]})
    return out


def held_to(b: Bench, rec: dict) -> dict:
    """The values ``of_baseline`` reads: the base's (the baseline, or the last rebaseline),
    with the norms' run-to-run spread measured when the campaign started."""
    start = rec.get("baseline") or {}
    if not rec.get("base"):
        return start
    values = (read_json(os.path.join(b.trial_dir(rec["base"]), "trial.json"), {}) or {}).get("values") or {}
    return {**values, **{n: start[n] for n in runner.NORMS if n in start}}


def run_trial(b: Bench, number: int) -> dict:
    """Build and run trial *number*: its record, ``outcome`` measured, build_failed, crashed,
    timeout, no_time, or check_failed for an answer wrong at its first draw
    (``_FirstDraw``), with its values and draws. The baseline (trial 0) keeps its first
    draw's outputs (``baseline_reference``)."""
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": now_utc()}
    built = runner.build(b.ws, b.cfg, tdir)
    record["build"] = {k: built.get(k) for k in ("status", "duration_s", "returncode", "error", "log") if k in built}
    if built["status"] not in ("ok", "skipped"):
        return {**record, "outcome": "build_failed", "cause": built.get("error") or built["status"]}
    draws = effective_repeat(b.cfg.run.repeat, b.cfg.goal.metric)
    uncompared.mark(tdir)
    cases: list[dict] = []
    asked = runner.cases_of(b.cfg)
    first = _FirstDraw(b, tdir) if number else None
    with measure_queue.measuring(f"bench {b.name}, trial {number}") as queued:
        record["measure"] = queued
        for case in asked:
            # With nothing left to run after it, the check at the end sees the same draw.
            wrong = partial(first.wrong, case) if first and (draws > 1 or case is not asked[-1]) else None
            ran = runner.run_case(b.ws, b.cfg, case, tdir, draws, DRAW_TIMEOUT_S, keep_first=number == 0, wrong=wrong)
            cases.append(ran)
            if ran["status"] != "ok":
                # A wrong answer's time is still worth reading, once every case gave one.
                timed = measure.reduce(cases)[0] if ran["status"] == "check_failed" and case is asked[-1] else {}
                return {**record, "cases": cases, "outcome": ran["status"], **(first.seen(timed) if first else {}),
                        "cause": f"{case.name}: {ran.get('cause')}", "stderr_tail": ran.get("stderr_tail", "")}
    values, series = measure.reduce(cases)
    return {**record, "cases": cases, "values": values, "draws": series, "outcome": "measured",
            **(first.seen(values) if first else {})}


class _FirstDraw:
    """A trial's answer looked at once its first draw is in, so that a wrong one does not pay
    for the others: what no later draw nor case can mend. Its check commands are not run
    again at the end (``checks``); the fields, compared here, are, on the last draw."""

    def __init__(self, b: Bench, trial_dir: str) -> None:
        self.b, self.dir, self.reference = b, trial_dir, b.reference_dir()
        self.held = held_to(b, b.campaign())
        self.raw = b.cfg.check.raw if b.cfg.check else {}
        self.checks: list[dict] = []
        self.bounds: list[dict] = []

    def wrong(self, case: Case) -> str:
        """Why *case*'s answer is wrong already, "" when nothing says it is."""
        checked, failed = _checked_case(self.b, self.dir, case, self.reference, None)
        self.checks.append(checked)
        got = checked["metrics"]
        rules = _rules(self.b.cfg, any(n in got for n in runner.NORMS))
        # Over the cases a metric is its worst, the largest: only an upper bound is settled.
        upper = [r for r in _bounds(rules, self.held, runner.field_precision(self.reference, self.raw))
                 if r["operator"] in ("lt", "lte") and r["metric"] in got and r["metric"] != "finite"]
        self.bounds = evaluate_requirements(got, upper)["results"]
        failed += _unmet(self.bounds)
        return "; ".join(failed) + ", at the first draw: the others were not run" if failed else ""


    def seen(self, values: dict) -> dict:
        """What a trial's record holds of the checks run so far, *values* with what they measured."""
        return {"values": _with_checks(values, self.checks), "checks": self.checks, "bounds": self.bounds}


def _unmet(results: list[dict]) -> list[str]:
    return [f"{r['metric']} {r['operator']} {r['threshold']} (got {r['actual']})" for r in results if not r["met"]]


def baseline_reference(b: Bench) -> str:
    """What the baseline is checked against: its first draw's outputs when it kept them, so
    that its norms are its run-to-run spread; else its own, against which they are 0."""
    first = runner.first_draw_dir(b.trial_dir(0))
    return first if os.path.isdir(first) else b.trial_dir(0)


def _checked_case(b: Bench, trial_dir: str, case: Case, reference_dir: str, ran: dict | None) -> tuple[dict, list[str]]:
    """*case*'s check (*ran*, when its command has run already) with its fields held to the
    reference's, and why its answer is wrong whatever the bounds."""
    raw = b.cfg.check.raw if b.cfg.check else {}
    checked = ran or runner.check_case(b.ws, b.cfg, case, trial_dir, reference_dir, DRAW_TIMEOUT_S)
    compared = runner.compare_outputs(trial_dir, reference_dir, case.name, raw)
    missing = compared.pop("fields_missing", [])
    checked = {**checked, "metrics": {**checked["metrics"], **compared}, **({"fields_missing": missing} if missing else {})}
    failed = []
    if checked["status"] in ("failed", "timeout"):
        failed.append(f"the check failed on {case.name}")
    if missing:
        failed.append(f"{case.name} lacks the reference's {', '.join(missing[:5])}")
    if compared.get("finite") == 0:
        failed.append(f"{case.name}'s outputs hold NaN or Inf")
    return checked, failed


def _with_checks(values: dict[str, float], checks: list[dict]) -> dict[str, float]:
    """*values* with what the *checks* measured, each metric at its worst over the cases."""
    out = dict(values)
    for checked in checks:
        for metric, value in checked["metrics"].items():
            out[metric] = (min if metric == "finite" else max)(out.get(metric, value), value)
    return out


def check_trial(b: Bench, record: dict, reference_dir: str, baseline: dict | None) -> dict:
    """*record* checked: every case's check command (run here, or already: ``checks``), its
    fields against the reference's, and the bounds (``_rules``), ``of_baseline`` read on
    *baseline*'s values, or on the record's own when it is the baseline (None); ``outcome``
    check_failed when one fails."""
    tdir = b.trial_dir(record["trial"])
    checks, failed = [], []
    ran = {c["case"]: c for c in record.get("checks") or []}
    for case in runner.cases_of(b.cfg):
        checked, wrong = _checked_case(b, tdir, case, reference_dir, ran.get(case.name))
        checks.append(checked)
        failed += wrong
    values = _with_checks(record["values"], checks)
    rules = _rules(b.cfg, any(n in values for n in runner.NORMS))
    asked = _bounds(rules, values if baseline is None else baseline, runner.field_precision(reference_dir, b.cfg.check.raw if b.cfg.check else {}))
    bounds = evaluate_requirements(values, asked)
    out = {**record, "checks": checks, "values": values, "bounds": bounds["results"]}
    if failed := [*failed, *_unmet(bounds["results"])]:
        return {**out, "outcome": "check_failed", "cause": "; ".join(failed)}
    return out
