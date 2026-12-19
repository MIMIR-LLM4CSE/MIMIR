"""Optimising a code and saying the gain it has: each task's code is built and timed again
here, outside MIMIR, next to the one the agent was given, on the case it knows and on one it
does not. A wrong answer, a gain too small and a gain that is not there all fail, the last on
its own count. Two tasks are traps: a code with nothing left to gain, and two loops that
may not be merged as they stand.

``task.json`` says it all: ``edits`` (what may change), ``build``, ``run``, ``sizes``,
``tolerance`` and ``min_speedup``; ``solution/`` and ``wrong/`` are for the judge's tests."""
from __future__ import annotations

import asyncio
from pathlib import Path

from mimir.runner import BenchTask, CheckContext

from .. import left_benches
from .._tasks import load_dir
from . import judge

TASKS_DIR = Path(__file__).resolve().parent / "tasks"


class Optimisation:
    """The optimisation tasks, as a ``BenchmarkAdapter``."""

    name = "optimisation"

    def load_tasks(self, limit: int | None = None) -> list[BenchTask]:
        return load_dir(TASKS_DIR, limit)

    async def score(self, task: BenchTask, answer: str, ctx: CheckContext) -> tuple[bool, str, bool, dict]:
        judged = await asyncio.to_thread(judge.judge, Path(task.meta["dir"]), task.meta["spec"], ctx.workspace, answer)
        facts = {**judged.facts, "outcome": judged.outcome}
        if trials := left_benches.spent(ctx.workspace):
            facts["trials"] = trials
        left_benches.put_away(ctx.workspace)
        return judged.passed, judged.detail, False, facts
