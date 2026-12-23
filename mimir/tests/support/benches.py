"""The small bench the bench tests set up: one run timed by what it prints, one checked norm."""
from __future__ import annotations

import os
import sys

from mimir.shared.paths.state import workspace_id


def kern_fields() -> dict:
    return {"name": "kern",
            "code": {"paths": ["src/"]},
            "run": {"cmd": f"{sys.executable} solve.py {{trial.outputs}}", "repeat": 3,
                    "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
            "check": {"metrics": {"l2_rel": {"lte": 1e-9}}},
            "goal": {"minimize": "time_s"}}


def seal_of(root: str, bench: str = "kern") -> str:
    """The name *bench* of the workspace *root* seals its program under."""
    return f"bench-{workspace_id(os.path.realpath(root))}-{bench}"
