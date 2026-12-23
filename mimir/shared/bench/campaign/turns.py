"""Versions of the code drawn by turns from their runnable copies: a machine that slows or
warms falls on each alike, where one version drawn after the other takes it for a gain."""

from __future__ import annotations

import os
import shutil

from .. import measure, measure_queue, runner, uncompared, versions
from ..workspace import Workspace
from .records import Bench
from .trial import DRAW_TIMEOUT_S


def copy_of(b: Bench, trial: int) -> str:
    """Where trial *trial*'s runnable copy is, when one was kept."""
    return os.path.join(b.trial_dir(trial), "version")


def keep_copy(b: Bench, trial: int) -> str:
    """Copy the project as trial *trial* left it, built: "" once it runs there, else why not."""
    try:
        began = os.stat(os.path.join(b.trial_dir(trial), uncompared.MARK)).st_mtime
    except OSError:
        began = 0.0
    return versions.keep(b.ws, b.cfg, b.files(trial), copy_of(b, trial), began)


def by_turns(b: Bench, sides: dict[str, int], out: str, draws: int) -> tuple[dict[str, list[float]], str]:
    """The goal's metric over *draws* runs of each side, ``{side: trial}``, from its copy, their
    order turned round at each draw; and why it stopped, "" when it did not. The logs go
    under *out*/<side>."""
    cases: dict[str, list[dict]] = {side: [] for side in sides}
    try:
        with measure_queue.measuring(f"bench {b.name}, {' and '.join(sides)} by turns"):
            for case in runner.cases_of(b.cfg):
                rows: dict[str, list[dict]] = {side: [] for side in sides}
                for k in range(draws):
                    for side in list(sides)[::1 if k % 2 == 0 else -1]:
                        there = Workspace(copy_of(b, sides[side]), b.ws.files)
                        ran = runner.run_case(there, b.cfg, case, os.path.join(out, side), 1, DRAW_TIMEOUT_S, since=k)
                        if ran["status"] != "ok":
                            return {}, f"the {side} did not run ({case.name}: {ran.get('cause')})"
                        rows[side] += ran["draws"]
                for side in sides:
                    cases[side].append({"case": case.name, "draws": rows[side]})
    finally:
        for side in sides:
            for left in ("outputs", "draws"):
                shutil.rmtree(os.path.join(out, side, left), ignore_errors=True)
    series = {side: measure.reduce(ran)[1].get(b.cfg.goal.metric) or [] for side, ran in cases.items()}
    return series, next((f"the {side} gave no {b.cfg.goal.metric}" for side, held in series.items() if not held), "")
