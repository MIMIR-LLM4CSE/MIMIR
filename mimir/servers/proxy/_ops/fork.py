"""An axis of an optimisation worked in a copy of the repository (``proxy_manage(op='fork')``).

The parent's proxy set up again for a sub-agent's copy, as ``<parent>-<axis>``: its
registration with its paths moved to the copy, its suite and references (shared through the
store), its spec. Its baseline is the copy's start; the measure queue keeps the forks' timed
runs apart, and ``proxy_merge`` puts the axes back together.
"""
from __future__ import annotations

import json
import os
import re

from .._lib import spec as spec_lib
from .._lib.layout import cache_dir
from .._lib.store import (
    load_opt_config, load_registry, registry_lock, save_opt_config, save_registry, workspace_root,
)
from . import err, eval_session, ok


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32]


def _moved(value, parent_root: str, copy_root: str):
    """*value* with every path under *parent_root* moved under *copy_root* (strings,
    lists and dicts alike)."""
    text = json.dumps(value)
    for root in {parent_root, os.path.realpath(parent_root)}:
        text = text.replace(json.dumps(root + os.sep)[1:-1], json.dumps(copy_root + os.sep)[1:-1])
    return json.loads(text)


def fork(name: str, axis: str) -> dict:
    """Set proxy *name*'s session up again in this copy, for *axis*: ``<name>-<axis>``."""
    if not axis.strip():
        return err("A fork names its axis: what this copy tries, in a few words.")
    parent_cfg = load_opt_config(name)
    if not parent_cfg:
        return err(f"No optimisation session named {name} to fork.",
                   hint="proxy_eval_status(op='graph') lists the sessions.")
    parent = parent_cfg.get("proxy_name", name)
    parent_root = parent_cfg.get("root") or os.path.dirname(cache_dir())
    copy_root = workspace_root()
    if os.path.realpath(copy_root) == os.path.realpath(parent_root):
        return err("This is the parent's own tree, not a copy: a fork works in a sub-agent's copy.",
                   hint="Optimise here with the parent's session itself.")
    entry = (load_registry() or {}).get(parent)
    if not entry:
        return err(f"{parent} is not registered.")
    child = f"{parent}-{_slug(axis)}"
    moved_entry = _moved(entry, parent_root, copy_root)
    paths = _moved(parent_cfg.get("optimize_paths") or [], parent_root, copy_root)
    harness = _moved(parent_cfg.get("proxy_source_path", ""), parent_root, copy_root)
    missing = [p for p in [harness, *paths] if not os.path.exists(p)]
    if missing:
        return err("The copy lacks what the parent's session measures: " + ", ".join(missing),
                   hint="Commit those files in the parent's tree (the copy starts from the last "
                        "commit), then fork again from a new copy.")
    with registry_lock(create=True):
        reg = load_registry() or {}
        reg[child] = {**moved_entry, "forked_from": parent}
        save_registry(reg)
    said = eval_session.init(
        child, parent_cfg.get("benchmark_name", ""), [], harness, paths,
        parent_cfg.get("python_executable", ""), parent_cfg.get("max_hours", 0.0),
        min_improvement=float(parent_cfg.get("min_improvement", 0.02) or 0.0),
        max_stall=int(parent_cfg.get("max_stall", 5)),
        convergence=parent_cfg.get("convergence") or None,
        repeat=int(parent_cfg.get("repeat", 0) or 0), spec=spec_lib.of(parent_cfg))
    if said.get("status") != "ok":
        return said
    cfg = load_opt_config(child) or {}
    cfg["fork"] = {"parent": parent, "axis": axis.strip()}
    if parent_cfg.get("measure"):
        cfg["measure"] = parent_cfg["measure"]
    save_opt_config(cfg)
    return ok({
        "forked": child, "parent": parent, "axis": axis.strip(), "root": copy_root,
        "note": f"{child} is {parent}'s session set up again in this copy, for '{axis.strip()}'. "
                "Measure its start first (it is the copy as it was handed to you), then work "
                "the axis here. Your caller merges what gains (proxy_merge).",
        "next_step": "proxy_eval(op='run', axis='baseline of the copy', confirm=True)",
    })
