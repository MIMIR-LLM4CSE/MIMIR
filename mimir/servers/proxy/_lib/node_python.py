"""The Python a proxy job runs MIMIR's node-side code with, chosen on the node.

What that code imports depends on the proxy: the standard library always, numpy when its
output is a field a run is compared on. The node finds an interpreter that has them
(``cluster.script.node_python_lines``); what the registration declares comes first.
"""
from __future__ import annotations

from ....shared.cluster import node_runtime
from ....shared.cluster.script import node_python_lines, node_python_refusal

# The output formats MIMIR loads as arrays: the run's field, its norms against the
# reference's, whether it is finite, the dtype a reference is sealed with.
FIELD_FORMATS = ("npz", "raw_float64")

HINT = ("No interpreter on this node runs MIMIR's side of the job. Declare what makes one "
        "available: proxy_manage(op='update', metadata={'node_setup': [the shell lines that "
        "provide it, a module load for one], 'python_executable': its path on the node, "
        "'python_requires': [modules it must import]}). Each candidate above says what it lacks.")


def requirements(entry: dict) -> list[str]:
    """The modules beyond the standard library MIMIR's node-side code needs for *entry*:
    numpy for a field output, and what the registration declares (``python_requires``)."""
    needs = set(entry.get("python_requires") or [])
    if entry.get("output_format", "npz") in FIELD_FORMATS:
        needs.add("numpy")
    return sorted(needs)


def lines(store: str, entry: dict, session_python: str = "") -> list[str]:
    """Shell lines setting ``$_MIMIR_PY`` on the node for *entry*'s job: its ``node_setup``
    first, then its ``python_executable``, the session's, and what the node offers."""
    return node_python_lines(
        explicit=[entry.get("python_executable", ""), session_python],
        requires=requirements(entry), setup=entry.get("node_setup") or [],
        cache_dir=node_runtime.interpreters_dir(store))


def refusal(entry: dict) -> list[str]:
    """Shell lines ending the job, with the candidates' report, when none fitted."""
    return node_python_refusal(requirements(entry), HINT)
