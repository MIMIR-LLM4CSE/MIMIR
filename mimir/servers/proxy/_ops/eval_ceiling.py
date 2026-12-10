"""Whether an edit can gain what a run must, before it is measured (Amdahl's ceiling).

The edit is the change from the best run's tree to the one about to run; its ceiling is
read from the best run's profile (``_lib/ceiling``). Asked of a single objective, a time
to minimise: another objective, or several, leave it unknown.
"""
from __future__ import annotations

import os

from ....shared.bench import build_trace, ceiling, spec as spec_lib
from .._lib import tree_snapshot
from ....shared.bench.metric_catalog import NOISY_METRICS
from ....shared.bench.profiling import profile_path
from .._lib.ratchet_store import load_best
from ....shared.atomic import read_json
from . import err, ok
from .._lib.store import Store

# The changed files whose edit may reach the code built with them.
_COMPILED = tuple(e for e in ceiling.SOURCE_EXT if e not in (".py", ".pyx"))


def of_tree(st: Store, cfg: dict, tree: str) -> dict:
    """The ceiling of the edit from the best run's tree to snapshot *tree*, with what it is
    read from, or ``{"unknown": why}``."""
    name = cfg.get("proxy_name", "")
    objectives = spec_lib.of(cfg)["objectives"]
    if len(objectives) > 1 or objectives[0]["goal"] != "min" or objectives[0]["metric"] not in NOISY_METRICS:
        return {"unknown": "the session's objective is not a single time to minimise"}
    best = load_best(st, name) or {}
    if not best.get("run_id") or not best.get("tree_snapshot"):
        return {"unknown": "no best run to read a profile of"}
    prof = read_json(profile_path(os.path.join(st.opt_session_runs_dir(name), best["run_id"])))
    if not prof:
        return {"unknown": f"the best run ({best['run_id']}) has no profile"}
    git_dir, root = st.opt_git_dir(), st.real_root()
    changed = tree_snapshot.changed(git_dir, root, best["tree_snapshot"], tree)
    if not changed:
        return {"unknown": "no change from the best run's tree" if changed == [] else
                "the best run's tree cannot be read"}
    odd = ceiling.unplaced(changed, tree_snapshot.listing(git_dir, root, best["tree_snapshot"]) or [])
    if odd:
        return {"unknown": f"the edit changes {', '.join(odd[:3])}, new or not code a CPU "
                           "profile places: it may change everything"}
    rules = build_trace.rules_under(root) if any(c.lower().endswith(_COMPILED) for c in changed) else {}
    found = ceiling.estimate(prof, changed, ceiling.compiled_with(changed, rules, root))
    return {**found, "best_run_id": best["run_id"], "changed": changed}


def refusal(cfg: dict, found: dict) -> dict | None:
    """The refusal of a run whose edit cannot gain the session's margin, or None."""
    need = float(cfg.get("min_improvement", 0.0) or 0.0)
    top = found.get("ceiling")
    if top is None or need <= 0 or top >= need:
        return None
    where = ", ".join(f"{f} {s:.1%}" for f, s in list(found["files"].items())[:4]) or "none of its samples"
    return err(
        f"This edit changes {', '.join(found['changed'][:4])}: in the profile of the best run "
        f"({found['best_run_id']}) the stacks through them hold {where}, at most "
        f"{top:.1%} of its time with what the profile cannot place and the sampling error. "
        f"Removing all of it would gain less than the {need:.1%} a run must gain to be kept.",
        hint="Work where the time is: proxy_eval(op='profile') says where it goes. When "
             "the edit changes more than the profile saw (another algorithm or library, how "
             "the code is built), say what: proxy_eval(op='run', beyond_ceiling='<what>').")


def report(st: Store, proxy_name: str = "") -> dict:
    """The ceiling of the edit on disk now (``proxy_eval_status(op='ceiling')``)."""
    cfg = st.load_opt_config(proxy_name)
    if not cfg:
        return err("No optimization session found.")
    paths = list(cfg.get("optimize_paths") or [])
    if not paths:
        return err("The session tracks no files to compare with its best run.")
    try:
        tree = tree_snapshot.snapshot(st.opt_git_dir(), st.real_root(), paths,
                                      f"ceiling: {cfg.get('proxy_name', '')}")
    except tree_snapshot.SnapshotError as exc:
        return err(f"Could not snapshot the files on disk: {exc}")
    found = of_tree(st, cfg, tree)
    need = float(cfg.get("min_improvement", 0.0) or 0.0)
    if found.get("ceiling") is not None:
        found["min_improvement"] = need
        found["note"] = (f"Removing every stack this edit reaches would gain at most "
                         f"{found['ceiling']:.1%}" + (f", under the {need:.1%} a run must gain: "
                         "op='run' refuses it unless beyond_ceiling says what else changes."
                         if found["ceiling"] < need else "."))
    return ok(found)
