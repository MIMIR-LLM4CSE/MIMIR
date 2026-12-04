"""Where on a cluster work could live so the compute nodes see it, and what is known of
each place: its room, and what a probe saw of it from a node.

A job reads its inputs and writes its log on the node, so a workspace the nodes do not
mount is one no job can run from. This gathers the facts and leaves the choice to the
agent and the user; what the nodes see comes from a probe job (``hpc.node_profiles``).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

from ..atomic import read_json, write_json
from ..paths.state import global_state_dir

# The user's choice first, then the site's variables: the durable kind, then the scratch
# kind (purged by the site, so a result made there has to be brought back).
SHARED_DIR_ENV = "MIMIR_CLUSTER_SHARED_DIR"
_DURABLE_VARS = ("WORK", "WORKDIR", "CCCWORKDIR", "ALL_CCFRWORK", "STORE", "CCCSTOREDIR",
                 "PROJECT")
_PURGED_VARS = ("SCRATCH", "CCCSCRATCHDIR", "ALL_CCFRSCRATCH", "SCRATCHDIR")

_DU_TIMEOUT = 60
_QUOTA_TIMEOUT = 15

VISIBLE, READ_ONLY, ABSENT = "rw", "ro", "no"


# ── candidates ────────────────────────────────────────────────────────────────

def candidates() -> list[dict]:
    """The directories work could be copied to: ``{path, source, purged, home}`` each.

    ``$TMPDIR`` and ``/tmp`` are never candidates: on a node they are its own disk.
    """
    out: list[dict] = []
    seen: set[str] = set()

    def add(path: str, source: str, purged: bool, home: bool = False) -> None:
        path = os.path.abspath(os.path.expanduser(path.strip()))
        real = os.path.realpath(path)
        if not path.strip() or real in seen or real in ("/", "/tmp", "/var/tmp"):
            return
        seen.add(real)
        out.append({"path": path, "source": source, "purged": purged, "home": home})

    chosen = os.environ.get(SHARED_DIR_ENV, "").strip()
    if chosen:
        add(chosen, "mimir.hpc.sharedDir", False)
    for var in _DURABLE_VARS:
        if os.environ.get(var, "").strip():
            add(os.environ[var], f"${var}", False)
    for var in _PURGED_VARS:
        if os.environ.get(var, "").strip():
            add(os.environ[var], f"${var}", True)
    if os.environ.get("HOME", "").strip():
        add(os.environ["HOME"], "$HOME", False, home=True)
    tmp = {os.path.realpath(p) for p in (os.environ.get("TMPDIR") or "/tmp", "/tmp")}
    return [c for c in out if os.path.realpath(c["path"]) not in tmp]


# ── mounts ────────────────────────────────────────────────────────────────────

def _unescape(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def mounts(text: str | None = None) -> list[dict]:
    """``{point, fstype, source}`` per line of ``/proc/self/mountinfo`` (or *text*)."""
    if text is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return []
    rows = []
    for line in text.splitlines():
        head, sep, tail = line.partition(" - ")
        fields, rest = head.split(), tail.split()
        if not sep or len(fields) < 5 or len(rest) < 2:
            continue
        rows.append({"point": _unescape(fields[4]), "fstype": rest[0], "source": rest[1]})
    return rows


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def mount_of(path: str, table: list[dict] | None = None) -> dict:
    """The mount *path* is on: the longest mount point above it."""
    real = os.path.realpath(path)
    best: dict = {}
    for row in table if table is not None else mounts():
        if _within(real, row["point"]) and len(row["point"]) >= len(best.get("point", "")):
            best = row
    return best


def under_autofs(path: str, table: list[dict] | None = None) -> str:
    """The autofs mount point *path* lies under, or "": a map the nodes may not have."""
    real = os.path.realpath(path)
    for row in table if table is not None else mounts():
        if row["fstype"] == "autofs" and _within(real, row["point"]):
            return row["point"]
    return ""


# ── room ──────────────────────────────────────────────────────────────────────

def _run(argv: list[str], timeout: float) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def tree_size(root: str) -> dict:
    """How big *root* is: ``{bytes, files}``, each None when ``du`` could not say in time."""
    size = _run(["du", "-sk", root], _DU_TIMEOUT)
    files = _run(["du", "-s", "--inodes", root], _DU_TIMEOUT)

    def first_int(text: str | None) -> int | None:
        try:
            return int(text.split()[0]) if text else None
        except (ValueError, IndexError):
            return None

    kib = first_int(size)
    return {"bytes": kib * 1024 if kib is not None else None, "files": first_int(files)}


def quota_reports(path: str, mount: dict) -> list[dict]:
    """What the site's quota tools print for *path*'s filesystem, as they print it:
    ``[{tool, output}]``. Their formats are the site's; reading them is the reader's."""
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or str(os.getuid())
    tools = []
    if mount.get("fstype") == "lustre":
        tools.append(["lfs", "quota", "-h", "-u", user, mount.get("point") or path])
    tools += [["quota", "-s", "-w"], ["ccc_quota"], ["idrquota", "-w"], ["idrquota", "-s"]]
    out = []
    for argv in tools:
        if shutil.which(argv[0]):
            text = _run(argv, _QUOTA_TIMEOUT)
            if text and text.strip():
                out.append({"tool": " ".join(argv), "output": text.strip()[:1500]})
    return out


def room(path: str, table: list[dict] | None = None) -> dict:
    """What *path* offers: whether it is there and writable, its free space and inodes,
    its filesystem, and the quota tools' reports."""
    if not os.path.isdir(path):
        return {"usable": False, "why": "does not exist here"}
    if not os.access(path, os.W_OK):
        return {"usable": False, "why": "not writable"}
    mount = mount_of(path, table)
    out: dict = {"usable": True, "free_bytes": shutil.disk_usage(path).free,
                 "fstype": mount.get("fstype", "")}
    try:
        st = os.statvfs(path)
        if st.f_files:
            out["free_inodes"] = st.f_favail
    except OSError:
        pass
    reports = quota_reports(path, mount)
    if reports:
        out["quota"] = reports
    return out


# ── what the nodes see ────────────────────────────────────────────────────────

def paths_to_probe() -> list[str]:
    """What a job may need to reach from the node: the workspace, its proxy store, MIMIR
    itself, the state directory, and every candidate root."""
    from ..launcher import PACKAGE_PARENT
    from ..paths.protected import PROXY_STORE_DIRNAME
    from ..paths.state import state_dir
    workspace = os.path.abspath(os.environ.get("MCP_FILES_ROOT") or os.getcwd())
    store = os.environ.get("MIMIR_PROXY_BENCH_DIR") or os.path.join(workspace, PROXY_STORE_DIRNAME)
    out: list[str] = []
    for p in [workspace, store, PACKAGE_PARENT, state_dir(), *(c["path"] for c in candidates())]:
        p = os.path.abspath(p)
        if p not in out:
            out.append(p)
    return out


def parse_probe_paths(text: str) -> dict[str, str]:
    """The probe's ``paths`` file: one ``rw|ro|no <path>`` per line."""
    seen = {}
    for line in text.splitlines():
        state, _, path = line.strip().partition(" ")
        if state in (VISIBLE, READ_ONLY, ABSENT) and path.startswith("/"):
            seen[path] = state
    return seen


def probe_path_lines(paths: list[str], out_file: str = "paths") -> list[str]:
    """Shell lines writing, on the node, whether each of *paths* is there and writable."""
    import shlex
    lines = [f": > {out_file}"]
    for p in paths:
        q = shlex.quote(p)
        lines.append(f'if [ -d {q} ] && [ -w {q} ]; then echo "{VISIBLE} "{q}; '
                     f'elif [ -d {q} ]; then echo "{READ_ONLY} "{q}; '
                     f'else echo "{ABSENT} "{q}; fi >> {out_file}')
    return lines


def _visibility_path() -> str:
    return os.path.join(global_state_dir(), "cluster", "visibility.json")


def record_view(host_name: str, partition: str, node: str, seen: dict[str, str]) -> None:
    """File what a probe on *node* of *partition* saw: ``{path: rw|ro|no}``."""
    data = read_json(_visibility_path()) or {}
    part = data.setdefault(host_name, {}).setdefault(partition or "*", {})
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for path, state in seen.items():
        part[path] = {"state": state, "node": node, "checked_at": stamp}
    write_json(_visibility_path(), data, indent=2)


def forget_view(path: str) -> None:
    """Drop every verdict that answers for *path*: a job showed it may be wrong."""
    data = read_json(_visibility_path()) or {}
    real = os.path.realpath(path)
    dropped = False
    for parts in data.values():
        for seen in parts.values():
            # The verdicts on the directories it lies in, which are what said it was seen.
            for p in [p for p in seen if _within(real, os.path.realpath(p))]:
                del seen[p]
                dropped = True
    if dropped:
        write_json(_visibility_path(), data, indent=2)


def node_view(host_name: str, partition: str, path: str) -> str | None:
    """What the nodes of *partition* see of *path*: rw, ro, no, or None when never probed.

    The nearest probed directory at or above *path* answers for it. The partition's own
    probe answers first, then any other partition of the same scheduler's.
    """
    data = (read_json(_visibility_path()) or {}).get(host_name) or {}
    real = os.path.realpath(path)
    for key in [partition] + [k for k in data if k != partition]:
        seen = data.get(key) or {}
        best = ""
        for probed in seen:
            p = os.path.realpath(probed)
            if _within(real, p) and len(p) > len(best):
                best = p
                state = seen[probed]["state"]
        if best:
            return state
    return None


def paths_seen(host_name: str, partition: str = "") -> dict[str, dict[str, str]]:
    """What the probes on *host_name*'s nodes found, ``{partition: {path: rw|ro|no}}``:
    of *partition* alone when named."""
    data = (read_json(_visibility_path()) or {}).get(host_name) or {}
    return {part: {path: v["state"] for path, v in seen.items()}
            for part, seen in data.items()
            if seen and (not partition or part in (partition, "*"))}


_REMEDY = ("The work is still possible: cluster_workspace(op='copy') copies the project "
           "where the nodes see it ($WORK, $SCRATCH or the site's names for them); a proxy "
           "defined there (root=<the copy> on every proxy tool) lives and runs there, "
           "from this session.")


def submission_check(host_name: str, partitions: list[str], paths: list[str],
                     table: list[dict] | None = None) -> tuple[str, str, str]:
    """Whether a job on *partitions* can reach *paths*: ``(refusal, hint, notice)``.

    Refused only on evidence: a probe saw a path missing or read-only on the node, where
    the job would die before writing its log. A path under an automount nobody checked
    from a node is let through with a notice saying so.
    """
    notes: list[str] = []
    for partition in [p for p in partitions if p]:
        for path in paths:
            view = node_view(host_name, partition, path)
            if view in (ABSENT, READ_ONLY):
                what = "do not see" if view == ABSENT else "cannot write to"
                return (f"A probe found that the compute nodes of '{partition}' {what} "
                        f"{path}, so a job there would die before writing its log.",
                        _REMEDY, "")
            mount = under_autofs(path, table) if view is None else ""
            if mount:
                note = (f"{path} is under {mount}, an automount the compute nodes of "
                        f"'{partition}' may lack, and no probe has checked it "
                        f"(slurm_probe_node(partition='{partition}') does). A job that ends "
                        "with no log at all is the sign they lack it.")
                if note not in notes:
                    notes.append(note)
    return "", "", " ".join(notes)
