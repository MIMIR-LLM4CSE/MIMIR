"""Observe ops of an optimization session (``proxy_eval_status``): status, results,
log, runs, diff, config, the graph and the axes tried. Read-only."""

from __future__ import annotations

import json
import os

from . import with_next, err, ok
from .._lib.procs import (
    run_log_path,
    read_log,
    run_state,
    opt_active_run_dir,
)
from .._lib.ratchet import incumbent_of, load_best, read_ledger
from .._lib.report import diff_run_pair, parse_runner_log
from ._eval_ratchet import ratchet_state
from ....shared import build_progress
from .._lib import build, build_files, profiling, requests
from .._lib.store import load_registry, load_opt_config, run_dir_names
from .._lib.layout import opt_session_runs_dir, resolve_proxy_name
from ....shared.atomic import read_json
from ....shared.cluster import work_copy
from .eval_common import (
    LONG_BUILD_S,
    NEXT_RESET_BEST,
    NEXT_RESULTS,
    NEXT_RUN,
    eval_background_descriptor,
    opt_tail_log,
)


# The edge of the attempt graph is `best_run_id` (the incumbent a run was measured
# against), not `launch_tree` (a node's own identity, the state a restore returns to).


# Runs of a session the graph shows at most: the kept ones and the near misses first.
GRAPH_MAX_RUNS = 40
# Runs op='runs' lists, the newest; the best is listed whatever its age.
RUNS_SHOWN = 20


def _graph_rows(ledger: list[dict]) -> tuple[list[dict], int]:
    """The rows the graph shows, in ledger order, and how many it leaves out: every kept
    run and near miss, then the newest of the others, ``GRAPH_MAX_RUNS`` in all."""
    if len(ledger) <= GRAPH_MAX_RUNS:
        return ledger, 0
    keep = {id(r) for r in ledger if r.get("verdict") == "accept" or r.get("near_miss") is not None}
    for row in reversed(ledger):
        if len(keep) >= GRAPH_MAX_RUNS:
            break
        keep.add(id(row))
    shown = [r for r in ledger if id(r) in keep][-GRAPH_MAX_RUNS:]
    return shown, len(ledger) - len(shown)


def graph(proxy_name: str = "") -> dict:
    """Every axis tried in every proxy's session, with the incumbent each was measured against.

    Structure, never causality: attempts on one incumbent are only candidates to combine.
    """
    names = [proxy_name] if proxy_name else sorted(load_registry().keys())
    axes, nodes, edges = [], [], []
    for name in names:
        cfg = load_opt_config(name) or {}
        ledger = read_ledger(name)
        if not cfg and not ledger:
            continue
        best = load_best(name) or {}
        accepted = sum(1 for row in ledger if row.get("verdict") == "accept")
        axes.append({
            "proxy":           name,
            "branch":          cfg.get("branch", ""),
            "metric":          cfg.get("primary_metric", ""),
            "goal":            cfg.get("primary_goal", ""),
            "baseline_run_id": cfg.get("baseline_run_id", ""),
            "best_run_id":     best.get("run_id", ""),
            "best_value":      best.get("primary_value"),
            "runs":            len(ledger),
            "accepted":        accepted,
        })
        shown, omitted = _graph_rows(ledger)
        if omitted:
            axes[-1]["omitted"] = omitted
        for row in shown:
            run_id = row.get("run_id", "")
            nodes.append({
                "proxy":         name,
                "run_id":        run_id,
                "axis":          row.get("axis", ""),
                "verdict":       row.get("verdict", ""),
                "feasible":      bool(row.get("feasible")),
                "primary_value": row.get("primary_value"),
                "launch_tree":   row.get("launch_tree", ""),
                "ts":            row.get("ts", ""),
            })
            parent = incumbent_of(ledger, row)
            if parent and parent != run_id:
                edges.append({"proxy": name, "from": parent, "to": run_id})

    # Attempts that were judged against the same incumbent: each was made without the
    # others in the tree, so none of them contains another's edit.
    from_same: dict[tuple, list[dict]] = {}
    for edge in edges:
        from_same.setdefault((edge["proxy"], edge["from"]), []).append(edge["to"])
    by_id = {(n["proxy"], n["run_id"]): n for n in nodes}
    siblings = [
        {"proxy": proxy, "incumbent": parent,
         "attempts": [{k: by_id[(proxy, run)][k]
                       for k in ("run_id", "axis", "verdict", "primary_value")}
                      for run in runs if (proxy, run) in by_id]}
        for (proxy, parent), runs in sorted(from_same.items()) if len(runs) > 1
    ]

    return ok({
        "axes":  axes,
        "nodes": nodes,
        "edges": edges,
        "from_the_same_point": siblings,
        "note": (
            "An edge points from the incumbent a run was measured against to the run "
            "itself. Attempts under one incumbent were each made without the others, "
            "so they are independent — candidates for being combined, never a promise "
            "that they add up. Only a run that combines them measures that. A rejected "
            "run rules out its code, not its idea: a near miss is a gain to combine, a "
            "regression a version to diagnose."
        ),
    })


# How much of the picture rides back with every settled run. Small on purpose: this is
# appended to a payload the agent reads after each run, not a report it asked for.
_AXES_SHOWN = 8


def axes_tried(proxy_name: str = "") -> dict:
    """A compact account of this session's attempts, attached to results; {} on any failure."""
    try:
        rows = read_ledger(resolve_proxy_name(proxy_name) or "")
    except Exception:
        return {}
    if not rows:
        return {}
    accepted = [{"run_id": r.get("run_id", ""), "axis": r.get("axis", ""),
                 "primary_value": r.get("primary_value")}
                for r in rows if r.get("verdict") == "accept" and not r.get("retired")]
    # A rejection says what one version of an idea did. A gain under the margin is kept to
    # be combined (apply_run), a regression is a version to diagnose; the rest (no gain, or a
    # requirement broken) is a name, deduplicated, so a version is not paid for twice.
    near, regressed, not_kept, seen = [], [], [], set()
    for row in rows:
        axis = (row.get("axis") or "").strip()
        if row.get("verdict") != "reject":
            continue
        if row.get("near_miss") is not None:
            near.append({"run_id": row.get("run_id", ""), "axis": axis, "gain": row["near_miss"]})
        elif row.get("regressed") is not None:
            regressed.append({"run_id": row.get("run_id", ""), "axis": axis, "change": row["regressed"]})
        elif axis and axis not in seen:
            seen.add(axis)
            not_kept.append(axis)
    out = {
        "tried": len(rows),
        "accepted": accepted[-_AXES_SHOWN:],
        **({"near_misses": near[-_AXES_SHOWN:]} if near else {}),
        **({"regressed": regressed[-_AXES_SHOWN:]} if regressed else {}),
        **({"not_kept": not_kept[-_AXES_SHOWN:]} if not_kept else {}),
    }
    notes = []
    # Attempts judged against one incumbent were each made without the others in the
    # tree, so no one of them contains another's edit.
    from_same: dict[str, list[str]] = {}
    for row in rows:
        parent, axis = incumbent_of(rows, row), (row.get("axis") or "").strip()
        if parent and parent != row.get("run_id") and row.get("verdict") == "accept" and axis:
            from_same.setdefault(parent, []).append(axis)
    pairs = [sorted(set(axes)) for axes in from_same.values() if len(set(axes)) > 1]
    if pairs:
        out["independent"] = pairs[-_AXES_SHOWN:]
        notes.append("Axes under one incumbent were each measured without the others, so none "
                     "contains another's edit — worth a run that combines them, never a promise "
                     "that they add up.")
    if near:
        notes.append("A near miss went the right way by less than the margin: proxy_eval(op='apply_run', "
                     "run_id=...) puts its edit on the tree, to combine with another and measure together.")
    if regressed:
        notes.append("A regression rules out that version, not its idea: what made it slower is worth "
                     "finding before the idea is dropped.")
    if not_kept:
        notes.append("not_kept: versions with no measurable gain, or that broke a requirement. Each rules "
                     "out that version, not its idea: another may work, if a profile says why this one did not.")
    if notes:
        out["note"] = " ".join(notes)
    return out


def status(proxy_name: str = "") -> dict:
    resolved = resolve_proxy_name(proxy_name)
    if not resolved:
        return ok(with_next(
            {"state": "no_session", "note": "No proxy name or active session."},
            "proxy_eval(op='init', ...)"))
    run_dir = opt_active_run_dir(resolved)
    if not run_dir and proxy_name:
        # Asked about a named proxy, which is how a watcher asks: the run it followed is
        # gone (cleaned, or the store moved), and only a terminal word ends its poll.
        return ok(with_next(
            {"state": "unknown",
             "note": f"No optimization run of '{proxy_name}' is on record any more."},
            NEXT_RUN))
    if not run_dir:
        return ok(with_next(
            {"state": "no_runs", "note": "No optimization runs found."}, NEXT_RUN))
    rs         = run_state(run_dir)
    last_lines = opt_tail_log(run_dir, 3)
    next_step = {
        "running": "poll proxy_eval_status() again until state is 'done'",
        "pending": "poll proxy_eval_status() again until state is 'done'",
        "done":    NEXT_RESULTS,
        "crashed": "proxy_eval_status(op='log', tail=100) to diagnose the failure",
    }.get(rs["state"], NEXT_RESULTS)
    payload = {
        "run_dir":        run_dir,
        "state":          rs["state"],
        "pid":            rs["pid"],
        "slurm_job_id":   rs["slurm_job_id"],
        "elapsed_s":      rs["elapsed_s"],
        "last_log_lines": last_lines,
    }
    # What the run is doing, when it says. Carried here and not only on the blocking
    # wait's own channel because this op is what a *detached* run is watched through:
    # without it, a run moved to the background goes quiet the moment it is moved.
    for key in ("phase", "percent"):
        if rs.get(key) is not None:
            payload[key] = rs[key]
    # A handle for a run still going, so asking where it is at puts a watcher back on
    # it: the watchers belong to the agent that made them and do not outlive it, while
    # the run — a detached process with its own run dir — carries on regardless.
    # Plural, never ``background_job``: that key says *this call launched it*, and this
    # one only looked.
    if rs["state"] in ("running", "pending"):
        payload["background_jobs"] = [eval_background_descriptor(resolved, run_dir)]
    return ok(with_next(payload, next_step))


def _diagnose(regressed: float) -> str:
    """What to do with a regression before its tree is reset."""
    return (f"It is {regressed:+.0%} slower than the best: the idea may be right and this version "
            "wrong. Before reset_to_best (the files still hold this version), compare "
            "where_time_goes with where_time_goes_best and go down to the instructions: "
            "proxy_eval(op='profile', level=['kernel', 'asm'], focus=<kernel>) for a GPU kernel, "
            "level=['counters', 'asm'], focus=<function> for compiled CPU code. If a fixable "
            "cause shows, try the idea again as axis='<axis> (retry: <cause>)'.")


def _bound_said(r: dict) -> str:
    """Where the best stands against the hardware's bound, in a sentence."""
    if r.get("bound_ratio"):
        return (f"The best is {r['bound_ratio']:g}x the bound ({r['bound']:.4g}, "
                f"{r.get('bound_basis') or 'declared'}).")
    return "No bound is known for this code on this machine."


# A near miss refused by the rank test alone is drawn again with this many replicates,
# when each draw is cheap enough for that to be worth it.
_REDRAW_REPEAT = 9
_REDRAW_MAX_S = 60.0


def _recommend(r: dict, summary: dict, proxy_source: str) -> tuple[str, str]:
    """``(meaning, next_step)`` for the settled verdict: the loop's script."""
    verdict  = r["verdict"]
    best     = r.get("best")
    best_id  = best.get("run_id") if best else None
    best_val = best.get("primary_value") if best else None
    pm, pv   = r["primary_metric"], r["primary_value"]

    if verdict == "noisy":
        return (
            f"Not judged: {r.get('unjudged', 'the timing was too noisy')}. A {pm} measured "
            "this way says more about the machine than about the code, so best, stall and "
            "baseline are unchanged. Quiet the machine first (stop other work on it; ask the "
            "user to fix the clock — performance governor, turbo off — if they can, giving them "
            "the command), or raise the replicates (proxy_eval(op='configure', repeat=...)); "
            "then measure again. If the noise cannot be lowered, set the margin to it "
            "(configure min_improvement) so a gain has to clear it.",
            "quiet the machine or raise repeat, then " + NEXT_RUN)
    if verdict == "incomparable" and r.get("unjudged") == "clock settings":
        ran, base = r["machine"]["run"].get("power"), r["machine"]["baseline"].get("power")
        return (
            f"Not compared: the clock was set otherwise than for the baseline (now {ran}, "
            f"baseline {base}). A governor or turbo switched between two runs moves {pm} as "
            "much as an edit does, so best and stall are unchanged. Put the settings back, or "
            "if these are the ones to keep, proxy_eval(op='rebaseline') under them.",
            "restore the clock settings and run again, or proxy_eval(op='rebaseline')")
    if verdict == "incomparable":
        ran, base = r["machine"]["run"], r["machine"]["baseline"]
        return (
            f"Not compared: this run executed on {ran.get('host', '?')} "
            f"({ran.get('cpu_model') or ran.get('arch', '?')}), a different machine from "
            f"the baseline's {base.get('host', '?')} "
            f"({base.get('cpu_model') or base.get('arch', '?')}). "
            f"A {pm} measured on other hardware says nothing about the edit, so best and "
            "stall are unchanged. Run on the baseline's kind of machine again, or — if "
            "this machine is the real target — re-measure the baseline here.",
            "run again where the baseline ran, or proxy_eval(op='rebaseline', "
            "confirm=True) then run on the target")
    if verdict == "stalled":
        return (
            f"Stalled, not converged: {r['max_stall']} runs without a gain on {pm} (best run "
            f"{best_id}, {pm}={best_val}). {_bound_said(r)} A stop this far from what the hardware "
            "allows says the picture of what limits the code is likely wrong. Before the next edit: "
            "work out the bound (bytes and flops per step against the machine's peaks) and declare "
            "it, proxy_eval(op='configure', spec={'bound': ..., 'bound_basis': ..., 'reason': ...}); "
            "profile down to the instructions (level 'counters' or 'kernel', then 'asm') to see what "
            "saturates; read axes_tried.regressed and near_misses again. One more streak of "
            f"{r['max_stall']} follows before the session converges.",
            "work out the bound and profile, then edit and " + NEXT_RUN)
    if verdict == "converged":
        far = "" if (r.get("bound_ratio") or 0) and r["bound_ratio"] <= 1.5 else (
            f" {_bound_said(r)} Say in the summary how far from it the best stays.")
        return (
            f"Converged: all requirements pass and {pm} did not improve for "
            f"{r['max_stall']} iterations (best run {best_id}, {pm}={best_val}).{far} "
            "Restore the best implementation and summarize.",
            NEXT_RESET_BEST + ", then summarize the results.")
    if verdict == "tradeoff":
        return (
            f"A tradeoff: better on {', '.join(r.get('better') or [])}, worse on "
            f"{', '.join(r.get('worse') or [])} past its tolerance. It is not the best until judged.",
            r.get("next_step") or "judge it with report_verdict naming this run")
    if verdict == "accept":
        return (
            f"Accepted — new best for {pm} ({pv}) with all requirements passing. "
            f"Try to improve {pm} further, or restore the best and summarize if "
            f"satisfied.",
            f"edit '{proxy_source}' to improve {pm}, then {NEXT_RUN} "
            f"(or {NEXT_RESET_BEST} + summarize)")
    if verdict == "reject":
        if r.get("broken"):
            names = ", ".join(sorted({b["metric"] for b in r["broken"]}))
            return (f"Rejected: it breaks a constraint relative to the baseline ({names}).",
                    NEXT_RESET_BEST + f", then edit '{proxy_source}' and {NEXT_RUN}")
        if r.get("regressed") is not None:
            return (_diagnose(r["regressed"]),
                    "profile this tree down to the instructions, then " + NEXT_RESET_BEST)
        if r.get("rank_refused"):
            draws = r.get("primary_replicates") or []
            cheap = draws and pm in ("time_s", "best_time_s", "total_time_s", "wall_time_s") and \
                max(draws) < _REDRAW_MAX_S
            again = (f" Three draws often lack the power to show a real gain: measure it once more "
                     f"with {_REDRAW_REPEAT}, proxy_eval(op='configure', repeat={_REDRAW_REPEAT}), "
                     "then proxy_eval(op='apply_run', run_id=<this run>) and run."
                     if cheap and len(draws) < _REDRAW_REPEAT else "")
            return (f"Requirements pass and the median of {pm} went the right way "
                    f"({r['near_miss']:+.1%}), but its draws did not rank apart from the best's "
                    f"(p={r.get('p_value')}), so the gain is not shown and it is not kept.{again}",
                    (f"configure repeat={_REDRAW_REPEAT}, apply_run this run and " + NEXT_RUN)
                    if again else NEXT_RESET_BEST + f", then edit '{proxy_source}' and {NEXT_RUN}")
        if r.get("near_miss") is not None:
            return (f"Requirements pass and {pm}={pv} went the right way ({r['near_miss']:+.1%}) but "
                    f"by less than the margin ({r.get('min_improvement', 0):.1%}), so it is not kept. It "
                    "stays on record: proxy_eval(op='apply_run', run_id=<this run>) puts it back on the "
                    "tree, to combine with another small gain and measure together.",
                    NEXT_RESET_BEST + f", then edit '{proxy_source}' and {NEXT_RUN}")
        if r["feasible"]:
            why = (f"Requirements still pass but {pm}={pv} did not beat the best "
                   f"({best_val}). This version is not an improvement — revert to the "
                   f"best and try a different approach.")
        else:
            why = ("This change regressed: requirements no longer pass. Revert to "
                   "the best-so-far and try a different modification.")
        return why, NEXT_RESET_BEST + f", then edit '{proxy_source}' and {NEXT_RUN}"

    # verdict is None — not feasible yet, and no best to fall back on.
    passed = summary.get("cases_passed", 0)
    total  = summary.get("cases_total", 0)
    return (
        f"{total - passed} of {total} case(s) failed requirements. "
        f"Read and modify '{proxy_source}' with the file tools, then run again.",
        f"edit '{proxy_source}', then {NEXT_RUN}")


# Beside the run, once its best has been pushed: the push is made once per best.
_CHECKPOINTED = "checkpointed"


def _checkpoint(run_dir: str, best_id: str | None, proxy_name: str) -> str:
    """Push a new best made in a work copy the site purges to the original: a warning
    when the push failed, else "". Here, on the host that sees the original — the run
    settled on the node, which does not."""
    run_id = os.path.basename(os.path.normpath(run_dir))
    flag = os.path.join(run_dir, _CHECKPOINTED)
    root = os.path.realpath(os.environ.get("MCP_FILES_ROOT") or os.getcwd())
    if (best_id != run_id or os.path.exists(flag)
            or not (work_copy.marker(root) or {}).get("purged")):
        return ""
    failed = work_copy.checkpoint(root, f"MIMIR: {proxy_name} best so far ({run_id})")
    if failed:
        return (f"This copy is on a filesystem the site purges and its new best could not "
                f"be pushed to the original ({failed}): push its branch before the site "
                "purges it.")
    with open(flag, "w", encoding="utf-8") as fh:
        fh.write(run_id + "\n")
    return ""


def results(proxy_name: str = "") -> dict:
    """Per-case benchmark results + requirements check, parsed from the run log."""
    resolved = resolve_proxy_name(proxy_name)
    if not resolved:
        return err("No proxy name or active session.")
    run_dir = opt_active_run_dir(resolved)
    if not run_dir:
        return err("No optimization runs found.")

    cases, summary = parse_runner_log(read_log(run_dir))

    final_metrics = read_json(os.path.join(run_dir, "metrics.json"))

    cfg          = load_opt_config(proxy_name)
    proxy_source = cfg.get("proxy_source_path", "")
    complete     = isinstance(final_metrics, dict) and "all_passed" in final_metrics

    # A run stopped by its build has no metrics.json, which without this would be
    # reported as "may still be in progress" — the one answer that hides the cause
    # and invites a wait for a run that is already over.
    bld = build_files.read_report(run_dir)
    if not complete and bld and bld.get("status") not in (None, "ok"):
        log_path = build_files.build_log_path(run_dir)
        return err(
            build.failure_summary(bld) + " — no measurement was taken.",
            hint="Fix the build and run again; nothing was accepted or recorded. "
                 + build.SHELL_HINT,
            run_dir=run_dir,
            state="crashed",
            build=bld,
            build_log=log_path,
            build_log_tail=build_progress.read_tail(log_path, 8192),
            next_step="read build_log_tail, fix the build, then "
                      "proxy_eval(op='run', confirm=True)",
        )

    if not complete:
        # Run has not produced a summary yet — still in progress.
        return ok(with_next({
            "run_dir":        run_dir,
            "state":          run_state(run_dir)["state"],
            "cases":          cases,
            "summary":        summary,
            "final_metrics":  final_metrics,
            "recommendation": "No summary yet — the run may still be in progress.",
        }, "proxy_eval_status() to check the run state"))

    r        = ratchet_state(proxy_name, run_dir, final_metrics, cfg)
    verdict  = r["verdict"]
    best     = r.get("best")
    best_id  = best.get("run_id") if best else None
    best_val = best.get("primary_value") if best else None
    pm, pv   = r["primary_metric"], r["primary_value"]

    recommendation, next_step = _recommend(r, summary, proxy_source)
    checkpoint_warning = _checkpoint(run_dir, best_id, proxy_name)
    if checkpoint_warning:
        recommendation += " WARNING: " + checkpoint_warning

    if r.get("timing_warning"):
        recommendation += " WARNING: " + r["timing_warning"]
    if r.get("memory_warning"):
        recommendation += " WARNING: " + r["memory_warning"]

    # Said only once the run has measured how long its own build takes: a constant
    # cannot know whether this project compiles in two seconds or half an hour, and
    # advising a detach on a two-second build would be noise on every reply.
    build_s = (final_metrics or {}).get("build_s") or 0.0
    recommendation += _long_build_note(build_s)

    # A run of an R&D request goes on with the request: its next variant, or its
    # conclusion, which is what moves it off "trying" on the map.
    axis = str((read_json(os.path.join(run_dir, "config.json")) or {}).get("axis") or "")
    follow = requests.follow_up(axis, read_ledger(resolved))
    if follow:
        next_step = follow.pop("next_step")

    tried = axes_tried(proxy_name)
    prof = read_json(profiling.profile_path(run_dir))
    # A regression's profile beside the best's says what changed.
    best_prof = (read_json(profiling.profile_path(os.path.join(opt_session_runs_dir(resolved), best_id)))
                 if r.get("regressed") is not None and best_id else None)
    counted = harness_counted(final_metrics)

    return ok(with_next({
        "run_dir":        run_dir,
        **({"build_s": build_s} if build_s else {}),
        "state":          run_state(run_dir)["state"],
        "cases":          cases,
        "summary":        summary,
        "final_metrics":  final_metrics,
        "verdict":        verdict,
        "feasible":       r["feasible"],
        "primary_metric": pm,
        "primary_value":  pv,
        "wall_value":     r.get("wall_value"),
        "best":           {"run_id": best_id, "primary_value": best_val},
        "stall":          r["stall"],
        "recommendation": recommendation,
        # Attached rather than asked for: the moment the next edit is chosen is right
        # here, and a call the agent has to remember to make is one it will not make.
        **({"axes_tried": tried} if tried else {}),
        **({"request_progress": follow} if follow else {}),
        # Same reason: where this code spends its time is what picks the next axis.
        **({"where_time_goes": profiling.top(prof)} if prof else {}),
        **({"where_time_goes_best": profiling.top(best_prof)} if best_prof else {}),
        **{k: r[k] for k in ("values", "better", "worse", "broken", "regressed", "near_miss",
                             "p_value", "unjudged", "bound", "bound_basis", "bound_ratio")
           if r.get(k) is not None},
        **({"timing_warning": r["timing_warning"]} if r.get("timing_warning") else {}),
        **({"memory_warning": r["memory_warning"]} if r.get("memory_warning") else {}),
        **({"clock_warning": r["clock_warning"]} if r.get("clock_warning") else {}),
        **({"build_warning": r["build_warning"]} if r.get("build_warning") else {}),
        **({"build_note": r["build_note"]} if r.get("build_note") else {}),
        **{k: r[k] for k in ("ceiling", "beyond_ceiling", "ceiling_note") if r.get(k) is not None},
        **({"harness_counted": counted} if counted else {}),
    }, next_step))


def harness_counted(final_metrics: dict | None) -> str:
    """What a run's figures include of its harness, when the harness marks no measured
    region (``_lib/region.py``); "" when it does."""
    results = [r for r in (final_metrics or {}).get("results") or [] if isinstance(r.get("metrics"), dict)]
    if not results or any(r["metrics"].get("regions") for r in results):
        return ""
    return ("The harness marks no measured region, so time_s (unless it reports its own) and the "
            "peak memory include its start, its inputs and its checks. A harness written for the "
            "next session should mark the call to the code: mimir_region.py, .h or .f90 "
            "(servers/proxy/region), copied beside it.")


def _long_build_note(build_s: float) -> str:
    """Advice to detach the next run, or "" when the build is not worth it."""
    if not build_s or build_s < LONG_BUILD_S:
        return ""
    return (f" This run spent {build_s:.0f}s building. Pass background=True to the "
            "next run: it detaches immediately and you are resumed with the verdict, "
            "so the wait is not yours to sit through.")


def log(proxy_name: str = "", tail: int = 50) -> dict:
    tail = max(1, min(tail, 500))
    resolved = resolve_proxy_name(proxy_name)
    if not resolved:
        return err("No proxy name or active session.")
    run_dir = opt_active_run_dir(resolved)
    if not run_dir:
        return err("No optimization runs found.")

    if not os.path.isfile(run_log_path(run_dir)):
        return err("Log file not yet created — run may not have started writing output.")
    content = read_log(run_dir)

    all_lines = content.splitlines()
    rs        = run_state(run_dir)
    return ok(with_next({
        "run_dir":     run_dir,
        "state":       rs["state"],
        "total_lines": len(all_lines),
        "lines":       all_lines[-tail:],
    }, "proxy_eval(op='status') for the ratchet verdict on this run."))


def runs_list(proxy_name: str = "") -> dict:
    resolved = resolve_proxy_name(proxy_name)
    if not resolved:
        return ok(with_next({"runs": [], "count": 0,
                              "note": "No proxy name or active session."},
                             "proxy_eval(op='init', ...) to start a session."))
    session_dir = opt_session_runs_dir(resolved)
    if not os.path.isdir(session_dir):
        return ok(with_next({"runs": [], "count": 0},
                             "proxy_eval(op='run', confirm=True) to produce a first run."))

    all_names = run_dir_names(session_dir)
    best        = load_best(resolved)
    best_run_id = best.get("run_id") if best else None
    names = sorted(all_names)[-RUNS_SHOWN:]
    if best_run_id in all_names and best_run_id not in names:
        names = [best_run_id, *names]
    runs: list[dict] = []
    for name in names:
        run_dir = os.path.join(session_dir, name)
        rs      = run_state(run_dir)
        entry: dict = {"run_id": name, "run_dir": run_dir,
                       "state": rs["state"], "elapsed_s": rs["elapsed_s"],
                       "is_best": name == best_run_id}
        m = read_json(os.path.join(run_dir, "metrics.json"))
        if isinstance(m, dict):
            for k in ("cases_passed", "cases_total", "all_passed",
                      "best_case", "best_time_s", "convergence_order"):
                entry[k] = m.get(k)
        runs.append(entry)
    return ok(with_next(
        {"runs": runs, "count": len(all_names), "best_run_id": best_run_id,
         **({"omitted": len(all_names) - len(names)} if len(all_names) > len(names) else {})},
        "proxy_eval(op='diff') to compare the last two runs."))


def runs_diff(run_a: str = "", run_b: str = "", proxy_name: str = "") -> dict:
    resolved = resolve_proxy_name(proxy_name)
    if not resolved:
        return err("No proxy name or active session.")
    session_dir = opt_session_runs_dir(resolved)
    if not os.path.isdir(session_dir):
        return err("No optimization runs found.")

    all_runs = run_dir_names(session_dir)

    def _resolve(rid: str, default_idx: int) -> str:
        # A run of this session, by its id: a path naming anything else reads nothing,
        # since this op asks for no approval to read what it opens.
        return os.path.join(session_dir, os.path.basename(rid or all_runs[default_idx]))

    payload, error = diff_run_pair(all_runs, run_a, run_b, _resolve)
    if error:
        return err(error, hint="Run proxy_eval(op='run', confirm=True) more times first.")
    return ok(with_next(payload,
                         "proxy_eval(op='results') for the ratchet view across all runs."))


# A patch longer than this is cut: it is read, not applied (apply_run applies).
PATCH_MAX_CHARS = 200_000


def run_patch(run_id: str, against: str = "", proxy_name: str = "") -> dict:
    """The code run *run_id* changed, as unified diffs: against the run it was measured on,
    or against run *against*. Read from the trees snapshotted at their launches."""
    from .._lib.ratchet import incumbent_tree
    from .._lib.store import opt_git_dir, workspace_root
    from .._lib import tree_snapshot
    cfg = load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.")
    ledger = read_ledger(cfg.get("proxy_name", ""))
    by_id = {r.get("run_id"): r for r in ledger}
    row = by_id.get(run_id)
    if row is None or not row.get("launch_tree"):
        return err(f"No settled run {run_id} with a launch tree.",
                   hint="proxy_eval_status(op='runs') lists the runs.")
    if against:
        base = (by_id.get(against) or {}).get("launch_tree") or ""
        if not base:
            return err(f"No settled run {against} with a launch tree.")
    else:
        base = incumbent_tree(cfg, ledger, row)
        if not base:
            return err(f"The tree {run_id} was measured against is not on record.")
    text = tree_snapshot.patch(opt_git_dir(), workspace_root(), base, row["launch_tree"])
    cut = len(text) > PATCH_MAX_CHARS
    return ok({
        "run_id": run_id, "against": against or row.get("incumbent_run_id") or "baseline",
        "axis": row.get("axis", ""), "verdict": row.get("verdict"),
        "patch": text[:PATCH_MAX_CHARS] + ("\n… (cut)" if cut else ""),
        **({"truncated": True} if cut else {}),
        **({"note": "No change between the two trees."} if not text.strip() else {}),
    })


def metrics_of(proxy_name: str = "") -> dict:
    """The catalogue as this session can use it, its spec, and how the spec changed."""
    from .._lib import metric_catalog, spec as spec_lib
    from .._lib.layout import spec_history_file
    from .._lib.store import load_suite
    cfg = load_opt_config(proxy_name)
    if not cfg:
        return ok({"metrics": metric_catalog.of_session({}), "spec": None,
                   "note": "No session: what each metric needs is said against an empty one."})
    entry = (load_registry() or {}).get(cfg.get("proxy_name", "")) or {}
    suite = load_suite(cfg.get("benchmark_name", "")) or {}
    checked = bool(suite.get("cases")) and all(c.get("reference_name") for c in suite["cases"])
    history = []
    try:
        with open(spec_history_file(cfg.get("proxy_name", "")), encoding="utf-8") as fh:
            history = [json.loads(line) for line in fh if line.strip()]
    except (OSError, ValueError):
        pass
    unchecked = None if checked else (
        "Nothing checks this session's solution: a fast but wrong run would be kept. Seal a "
        "reference for every case (proxy_exec op='benchmark_create') and bound l2_rel.")
    return ok(with_next({"metrics": metric_catalog.of_session(cfg, suite, entry), "spec": spec_lib.of(cfg),
                         "history": history, "solution_checked": checked,
                         **({"warning": unchecked} if unchecked else {})},
                        "proxy_eval(op='configure', spec=...) changes what it optimises and under what."))


def config_get(proxy_name: str = "") -> dict:
    cfg = load_opt_config(proxy_name)
    if not cfg:
        return ok(with_next({"config": None, "note": "No optimization session initialized."},
                             "proxy_eval(op='init', ...)"))
    return ok(with_next({"config": cfg},
                         "proxy_eval(op='configure', ...) to change it, or op='run' to use it."))


# The ledger rows a session's summary carries, the newest.
_SUMMARY_RUNS = 5


def session_summary(name: str) -> dict:
    """A session as an attachment reads it: what it optimises, its baseline, its best and
    its latest runs."""
    cfg = load_opt_config(name)
    if not cfg:
        return {"error": f"no optimisation session named {name}"}
    from .._lib import spec as spec_lib
    rows = read_ledger(cfg.get("proxy_name", name))
    keep = ("run_id", "axis", "verdict", "primary_value", "p_value", "near_miss", "regressed")
    return {
        "proxy": cfg.get("proxy_name", name), "spec": spec_lib.of(cfg),
        "optimize_paths": cfg.get("optimize_paths"), "baseline_run_id": cfg.get("baseline_run_id"),
        "best": load_best(cfg.get("proxy_name", name)), "runs": len(rows),
        "latest": [{k: r[k] for k in keep if r.get(k) is not None} for r in rows[-_SUMMARY_RUNS:]],
    }


def run_summary(proxy: str, run_id: str) -> dict:
    """One run as an attachment reads it: its ledger row and what each case measured."""
    row = next((r for r in read_ledger(proxy) if r.get("run_id") == run_id), None)
    metrics = read_json(os.path.join(opt_session_runs_dir(proxy), os.path.basename(run_id),
                                     "metrics.json")) or {}
    if row is None and not metrics:
        return {"error": f"no run {run_id} in {proxy}"}
    cases = [{"case_id": r.get("case_id"), "passed": r.get("passed"),
              **{k: v for k, v in (r.get("metrics") or {}).items()
                 if isinstance(v, (int, float, str)) and not isinstance(v, bool)}}
             for r in metrics.get("results") or []]
    return {"proxy": proxy, "run_id": run_id, **({"ledger": row} if row else {}), "cases": cases}
