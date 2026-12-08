"""Where each phase of a cluster eval run goes: the build's placement, resolved once.

The registration's metadata, else the run phase's value. ``constraint``,
``nodelist``, ``gpus``, ``ntasks`` and ``exclusive`` never fall through to the build;
``comment`` does. ``resolve_build`` is None without a build partition (one job).
"""

from __future__ import annotations

# Fields a build inherits from the run phase when neither the call nor the
# registration names one. Everything else is either build-only or deliberately
# not inherited (see the module docstring).
_INHERITED = ("cpus_per_task", "mem", "wall_time", "account")


def run_placement(
    *,
    partition: str,
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    constraint: str = "",
    nodelist: str = "",
    ntasks: int = 1,
    exclusive: bool = False,
    comment: str = "",
) -> dict:
    """The measurement phase's placement, as one dict to pass around and record."""
    return {
        "partition":     partition,
        "gpus":          gpus,
        "cpus_per_task": cpus_per_task,
        "mem":           mem,
        "wall_time":     wall_time,
        "account":       account,
        "constraint":    constraint,
        "nodelist":      nodelist,
        "ntasks":        ntasks,
        "exclusive":     exclusive,
        "comment":       comment,
    }


def resolve_build(entry: dict, run: dict) -> dict | None:
    """Where this proxy's build goes, or None to keep build and run in one job.

    *entry* is the registry entry, whose ``build_*`` metadata says it once for every run
    the ratchet submits; *run* the placement returned by :func:`run_placement`.
    """
    partition = entry.get("build_partition", "")
    if not partition:
        return None

    out = {
        "partition":  partition,
        "constraint": entry.get("build_constraint", "") or "",
        "nodelist":   "",
        "gpus":       0,  # nothing compiles faster for holding one
        "ntasks":     1,
        "exclusive":  False,
        # The comment labels the submission, not a phase of it: both jobs of a split
        # run are the same work, and whoever reads the queue wants the same answer
        # from either one.
        "comment":    run.get("comment", "") or "",
    }
    for field in _INHERITED:
        out[field] = entry.get(f"build_{field}") or run.get(field)
    return out
