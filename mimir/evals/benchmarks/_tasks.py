"""Tasks kept as directories: ``task.json`` (the query, its limits, what it needs) and
``repo/``, what the workspace starts with; the rest of the directory is the scorer's."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from mimir.runner import BenchTask


def load_dir(tasks_dir: Path, limit: int | None = None) -> list[BenchTask]:
    """The tasks under *tasks_dir*, by name; ``meta`` holds each one's ``dir`` and ``spec``."""
    tasks = []
    for task_dir in sorted(p for p in tasks_dir.iterdir() if (p / "task.json").is_file()):
        spec = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))

        def _setup(workspace: str, repo: Path = task_dir / "repo") -> None:
            shutil.copytree(repo, workspace, dirs_exist_ok=True)

        tasks.append(BenchTask(
            id=task_dir.name, query=spec["query"], max_steps=spec.get("max_steps", 40), setup=_setup,
            requires=tuple(spec.get("requires", ("python3",))), modules=tuple(spec.get("modules", ())),
            level=spec.get("level", ""), timeout_secs=spec.get("timeout_secs"),
            servers=tuple(spec["servers"]) if "servers" in spec else BenchTask.servers,
            meta={"dir": str(task_dir), "spec": spec},
        ))
    return tasks[:limit] if limit is not None else tasks
