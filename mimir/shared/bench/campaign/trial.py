"""One trial's measurement and the check of its answer against the reference."""

from __future__ import annotations

import os
from functools import partial

from ...clock import utc_iso
from ...atomic import read_json
from .. import measure, measure_queue, runner, uncompared
from ..config import BenchConfig, Case
from ..metrics import evaluate_requirements
from ..ratchet import effective_repeat
from .records import Bench

# How long one draw of a case, or a check, may run here.
DRAW_TIMEOUT_S = float(os.environ.get("MIMIR_BENCH_DRAW_TIMEOUT_S", "1800"))
# What a trial's fields are held to when they are compared and no rule bounds a norm: as close
# to the reference as the float type keeps, or as the baseline's own draws are to each other.
DEFAULT_ACCURACY = {"l2_rel": {"lte": 1e-10, "of_baseline": 10.0, "precision_floor": True}}
# And to a known answer, when none does: about as close as the start is.
DEFAULT_KNOWN = {"known_l2_rel": {"lte": 1e-10, "of_baseline": 1.1, "precision_floor": True}}


def _rules(cfg: BenchConfig, got: dict) -> dict[str, dict]:
    """check.metrics, with DEFAULT_ACCURACY when *got* holds norms and no rule bounds one, and
    DEFAULT_KNOWN likewise for those against a known answer."""
    rules = dict(cfg.check.metrics if cfg.check else {})
    for prefix, default in (("", DEFAULT_ACCURACY), (runner.KNOWN, DEFAULT_KNOWN)):
        norms = [prefix + n for n in runner.NORMS]
        if any(n in got for n in norms) and not any(n in rules for n in norms):
            rules.update(default)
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
    values = (read_json(os.path.join(b.trial_dir(rec["base"], rec.get("id", "")), "trial.json"), {}) or {}).get("values") or {}
    spread = [*runner.NORMS, *(runner.KNOWN + n for n in runner.NORMS)]
    return {**values, **{n: start[n] for n in spread if n in start}}


def run_trial(b: Bench, number: int) -> dict:
    """Build and run trial *number*: its record, ``outcome`` measured, build_failed, crashed,
    timeout, no_time, or check_failed for an answer wrong at its first draw
    (``_FirstDraw``), with its values and draws. The baseline (trial 0) keeps its first
    draw's outputs (``baseline_reference``)."""
    tdir = b.trial_dir(number)
    record: dict = {"trial": number, "started": utc_iso()}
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
            ran = runner.run_case(b.ws, b.cfg, case, tdir, draws, DRAW_TIMEOUT_S, wrong=wrong)
            cases.append(ran)
            if ran["status"] != "ok":
                # A wrong answer's time is still worth reading, once every case gave one.
                timed = measure.reduce(cases)[0] if ran["status"] == "check_failed" and case is asked[-1] else {}
                return {**record, "cases": cases, "outcome": ran["status"], **(first.seen(timed) if first else {}),
                        "cause": f"{case.name}: {ran.get('cause')}", "stderr_tail": ran.get("stderr_tail", "")}
        failed = _drawn_more(b, tdir, cases)
    if failed:
        return {**record, "cases": cases, "outcome": failed["status"], **(first.seen({}) if first else {}),
                "cause": f"{failed['case']}: {failed.get('cause')}", "stderr_tail": failed.get("stderr_tail", "")}
    values, series = measure.reduce(cases)
    return {**record, "cases": cases, "values": values, "draws": series, "outcome": "measured",
            **(first.seen(values) if first else {})}


def _drawn_more(b: Bench, trial_dir: str, cases: list[dict]) -> dict | None:
    """More draws of a short run whose first ones disagree (``measure.more_draws``), added to
    *cases*; the run that failed among them, None when none did."""
    series = measure.reduce(cases)[1]
    each_s = sum(row["wall_s"] for ran in cases for row in ran["draws"]) / max(1, len(cases[0]["draws"]))
    more = measure.more_draws(series.get(b.cfg.goal.metric) or [], each_s)
    for case, held in zip(runner.cases_of(b.cfg), cases) if more else ():
        ran = runner.run_case(b.ws, b.cfg, case, trial_dir, more, DRAW_TIMEOUT_S, since=len(held["draws"]))
        if ran["status"] != "ok":
            return ran
        held["draws"] += ran["draws"]
        held["clocks_khz"] += ran["clocks_khz"]
        for busy in ("run", "others"):
            held["cores"][busy] += ran["cores"][busy]
    return None


class _FirstDraw:
    """A trial's answer looked at once its first draw is in, so that a wrong one does not pay
    for the others: what no later draw nor case can mend. Its check commands are not run
    again at the end (``checks``), where every other answer is checked."""

    def __init__(self, b: Bench, trial_dir: str) -> None:
        self.b, self.dir, self.reference = b, trial_dir, b.reference_dir()
        self.held = held_to(b, b.campaign())
        self.raw = b.cfg.check.raw if b.cfg.check else {}
        self.checks: list[dict] = []
        self.bounds: list[dict] = []

    def wrong(self, case: Case) -> str:
        """Why *case*'s answer is wrong already, "" when nothing says it is."""
        checked, failed = _checked_answer(self.b, self.dir, case, self.reference, 0, self.dir, None)
        self.checks.append(checked)
        got = checked["metrics"]
        rules = _rules(self.b.cfg, got)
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
    """What the baseline is checked against: its first draw's outputs when they were set aside,
    so that its norms are its run-to-run spread; else its own, against which they are 0."""
    first = runner.draw_dir(b.trial_dir(0), 0)
    return first if os.path.isdir(first) else b.trial_dir(0)


def _checked_answer(b: Bench, trial_dir: str, case: Case, reference_dir: str, draw: int, at: str,
                    ran: dict | None, cid_reference: str = "") -> tuple[dict, list[str]]:
    """*case*'s answer at draw *draw*, its outputs under *at*: its check (*ran*, when its command
    has run already) with its fields held to the reference's and to the known answer's (the
    open campaign's, or under *cid_reference*), and why it is wrong whatever the bounds."""
    raw = b.cfg.check.raw if b.cfg.check else {}
    checked = ran or runner.check_case(b.ws, b.cfg, case, trial_dir, reference_dir, DRAW_TIMEOUT_S, draw, at)
    compared = runner.compare_outputs(at, reference_dir, case.name, raw)
    missing = compared.pop("fields_missing", [])
    known = runner.compare_known(at, cid_reference or b.reference_dir(), case.name, raw)
    unlike = known.pop("fields_missing", [])
    checked = {**checked, "draw": draw, "metrics": {**checked["metrics"], **compared, **known},
               **({"fields_missing": missing} if missing else {})}
    failed = []
    if checked["status"] in ("failed", "timeout"):
        failed.append(f"the check failed on {case.name}")
    if missing:
        failed.append(f"{case.name} lacks the reference's {', '.join(missing[:5])}")
    if unlike:
        failed.append(f"{case.name} lacks the known answer's {', '.join(unlike[:5])}")
    if compared.get("finite") == 0:
        failed.append(f"{case.name}'s outputs hold NaN or Inf")
    return checked, failed


def _checked_case(b: Bench, record: dict, case: Case, reference_dir: str) -> tuple[list[dict], list[str]]:
    """Every different answer *case* gave over its draws, checked, and why any is wrong, naming
    the draw when they differ. A check command that reads no ``{trial.outputs}`` sees no
    draw's in particular: it runs once."""
    tdir = b.trial_dir(record["trial"])
    ran = {c.get("draw"): c for c in record.get("checks") or [] if c["case"] == case.name}
    count = max((len(c["draws"]) for c in record.get("cases") or [] if c["case"] == case.name), default=1)
    given = runner.answers(tdir, case.name, count)
    by_draw = bool(b.cfg.check and "{trial.outputs}" in b.cfg.check.cmd)
    checks, failed = [], []
    for draw, at in given:
        held = ran.get(draw) if by_draw else next(iter(ran.values()), None)
        checked, wrong = _checked_answer(b, tdir, case, reference_dir, draw, at, held)
        if not by_draw:
            ran = {draw: checked}
        checks.append(checked)
        failed += [f"{said}, at draw {draw + 1} of {count}" if len(given) > 1 else said for said in wrong]
    return checks, failed


def held_answer(b: Bench, cid: str, case: Case, at: str, reference_dir: str, ran: dict | None, held: dict,
                printed: dict) -> tuple[dict, list[str]]:
    """An answer outside the trials (campaign *cid*'s last checks), its outputs under *at*: the
    norms and the metrics it gave, *printed* by its run included, and why it is wrong: against
    *reference_dir*'s, or past a bound on a metric it has, ``of_baseline`` read on *held*."""
    row = ran or runner.check_row(case.name, None, "")
    checked, failed = _checked_answer(b, at, case, reference_dir, 0, at, row, b.reference_dir(cid))
    got = {**printed, **checked["metrics"]}
    raw = b.cfg.check.raw if b.cfg.check else {}
    asked = [r for r in _bounds(_rules(b.cfg, got), held, runner.field_precision(reference_dir, raw)) if r["metric"] in got]
    return got, failed + _unmet(evaluate_requirements(got, asked)["results"])


def _with_checks(values: dict[str, float], checks: list[dict]) -> dict[str, float]:
    """*values* with what the *checks* measured, each metric at its worst over the cases."""
    out = dict(values)
    for checked in checks:
        for metric, value in checked["metrics"].items():
            out[metric] = (min if metric == "finite" else max)(out.get(metric, value), value)
    return out


def check_trial(b: Bench, record: dict, reference_dir: str, baseline: dict | None) -> dict:
    """*record* checked: every case's check command (run here, or already: ``checks``) on each
    different answer its draws gave, their fields against the reference's, and the bounds (``_rules``), ``of_baseline`` read on
    *baseline*'s values, or on the record's own when it is the baseline (None); ``outcome``
    check_failed when one fails."""
    checks: list[dict] = []
    failed: list[str] = []
    for case in runner.cases_of(b.cfg):
        checked, wrong = _checked_case(b, record, case, reference_dir)
        checks += checked
        failed += wrong
    values = _with_checks(record["values"], checks)
    rules = _rules(b.cfg, values)
    asked = _bounds(rules, values if baseline is None else baseline, runner.field_precision(reference_dir, b.cfg.check.raw if b.cfg.check else {}))
    bounds = evaluate_requirements(values, asked)
    out = {**record, "checks": checks, "values": values, "bounds": bounds["results"]}
    unmet = [said + _where(checks, r) for r in bounds["results"] if not r["met"] for said in _unmet([r])]
    if failed := [*failed, *unmet]:
        return {**out, "outcome": "check_failed", "cause": "; ".join(failed)}
    return out


def _where(checks: list[dict], result: dict) -> str:
    """The answer that gave an unmet bound its value, "" when they all did or none is known."""
    given = [c for c in checks if result["metric"] in c["metrics"]]
    wrong = [c for c in given if c["metrics"][result["metric"]] == result["actual"]]
    if not wrong or len(wrong) == len(given):
        return ""
    return f" on {wrong[0]['case']}, draw {wrong[0]['draw'] + 1}"
