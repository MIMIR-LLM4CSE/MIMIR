"""The cluster-workspace tool's operations: the copy made where the compute nodes see the
work (``shared.cluster.work_copy``), and the session moving its work root to it. Where the
copy goes is the agent's choice, with the user."""
from __future__ import annotations

import os

from ...shared.cluster import shared_roots, work_copy
from ...shared.handoff import HANDOFF_RUBRIC
from ...shared.paths.extensions import MIMIR_MD_FILENAME
from ...shared.paths.work_root import WORK_ROOT_SWITCH
from ...shared.responses import err, ok


def _work_root() -> str:
    return os.path.realpath(os.environ.get("MCP_FILES_ROOT") or os.getcwd())


def copy(root: str) -> dict:
    """Copy this workspace under *root*; refused only where the copy cannot be made."""
    if not root:
        return err("root is required: the directory to copy under.",
                   hint="A directory the compute nodes see with room for the project: "
                        "mimir.hpc.sharedDir when set, $WORK, $SCRATCH or the site's own "
                        "names for them (slurm_node_profile says what a probe saw).")
    origin = _work_root()
    root = os.path.abspath(os.path.expanduser(root))
    offers = shared_roots.room(root)
    if not offers["usable"]:
        return err(f"{root} {offers['why']}.")
    size = shared_roots.tree_size(origin)["bytes"]
    if size is not None and offers["free_bytes"] < size:
        return err(f"{root} has {offers['free_bytes']} bytes free and the project takes "
                   f"{size}: the copy would not fit.")
    purged = any(c["purged"] and os.path.realpath(c["path"]) == os.path.realpath(root)
                 for c in shared_roots.candidates())
    record, why = work_copy.copy_project(origin, root, purged=purged)
    if not record:
        return err(why)
    work = record["copy"]
    notes = os.path.join(work, MIMIR_MD_FILENAME)
    return ok({
        "copy": record,
        "room": offers,
        "note": (
            f"The work is done in {work} from now on, whichever session does it"
            + (f", and goes back as the branch {record['branch']}, pushed to the original "
               "(git push origin) for the user to merge" if record["git"] else "")
            + ". Ask the user where that session lives:\n"
            f"- a new MIMIR session opened in {work}: {notes} already says what the copy "
            "is; add to it what that session needs about the work so as not to start from "
            "zero:\n" + HANDOFF_RUBRIC +
            f"  It reads {MIMIR_MD_FILENAME} on start.\n"
            f"- this session: cluster_workspace(op='adopt', path='{work}', confirm=True) moves "
            "its work root there; its conversation and memory stay here."
            + ("\nThe site purges this directory: each new best of an optimisation run here "
               "is pushed to the original's branch as it is found." if purged else "")),
    })


def adopt(path: str) -> dict:
    """Have the calling session work in *path*: a work copy, or the original of the copy
    it works in now. The client does the move (``WORK_ROOT_SWITCH``)."""
    if not path:
        return err("path is required: the copy to work in, or the original to come back to.")
    target = os.path.realpath(os.path.expanduser(path))
    if not os.path.isdir(target):
        return err(f"{target} is not a directory.")
    back = os.path.realpath((work_copy.marker(_work_root()) or {}).get("origin") or "") == target
    if not back and not work_copy.marker(target):
        return err(f"{target} is not a work copy (no {work_copy.MARKER}).",
                   hint="cluster_workspace(op='copy') makes one.")
    return ok({
        WORK_ROOT_SWITCH: {"path": target},
        "note": (f"This session now works in {target}: the files, the shell, the proxy store "
                 "and the jobs are there. Its conversation and memory stay where they were, "
                 "and no other session follows it."),
    })
