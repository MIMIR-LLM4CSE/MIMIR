"""Where on a cluster work could live so the compute nodes see it, and what a probe saw
of each place from a node.

A job reads its inputs and writes its log on the node, so a workspace the nodes do not
mount is one no job can run from. This gathers the facts and leaves the choice to the
agent and the user; what the nodes see comes from a probe job (``hpc.node_profiles``).
"""
from __future__ import annotations

import os
import re
import time

from ..atomic import read_json, write_json
from ..paths.state import global_state_dir

# The user's choice first, then the site's variables: the durable kind, then the scratch
# kind (purged by the site, so a result made there has to be brought back).
SHARED_DIR_ENV = "MIMIR_CLUSTER_SHARED_DIR"
_DURABLE_VARS = ("WORK", "WORKDIR", "CCCWORKDIR", "ALL_CCFRWORK", "STORE", "CCCSTOREDIR",
                 "PROJECT")
_PURGED_VARS = ("SCRATCH", "CCCSCRATCHDIR", "ALL_CCFRSCRATCH", "SCRATCHDIR")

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


def under_autofs(path: str, table: list[dict] | None = None) -> str:
    """The autofs mount point *path* lies under, or "": a map the nodes may not have."""
    real = os.path.realpath(path)
    for row in table if table is not None else mounts():
        if row["fstype"] == "autofs" and _within(real, row["point"]):
            return row["point"]
    return ""


# ── what the nodes see ────────────────────────────────────────────────────────

def paths_to_probe() -> list[str]:
    """What a job may need to reach from the node: the workspace, its bench store, MIMIR
    itself, the state directory, the scratchpad, and every candidate root."""
    from ..launcher import PACKAGE_PARENT
    from ..paths.state import bench_dir, scratch_home, state_dir
    from ..paths.work_root import workspace_root
    workspace = workspace_root()
    store = bench_dir()
    out: list[str] = []
    for p in [workspace, store, PACKAGE_PARENT, state_dir(), scratch_home(),
              *(c["path"] for c in candidates())]:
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


def mount_point(path: str, table: list[dict] | None = None) -> str:
    """The deepest mount point *path* lies under on this host ("" when none is known)."""
    real = os.path.realpath(path)
    best = ""
    for row in table if table is not None else mounts():
        if _within(real, row["point"]) and len(row["point"]) > len(best):
            best = row["point"]
    return best


def record_unwritable(host_name: str, partition: str, log: str, also: list[str] | None = None,
                      table: list[dict] | None = None) -> list[str]:
    """File that the nodes of *partition* could not write *log*: a job that ran to its
    end left none there. Said of the log's directory and of the filesystem it is on here
    (a node that cannot write one directory of a mount mostly does not mount it), not of
    ``/``; and of *also*, the directories whose part it is. The directories filed, for the
    answer to name."""
    where = os.path.dirname(os.path.abspath(log))
    marked = [where, *(os.path.abspath(p) for p in also or [] if p)]
    if os.path.isdir(where):
        mount = mount_point(where, table)
        if mount and mount != "/" and mount != where:
            marked.append(mount)
    record_view(host_name, partition or "*", "", {p: ABSENT for p in marked})
    return marked


def clear_refusals(path: str) -> None:
    """A job wrote *path*: drop the ``no``/``ro`` verdicts on the directories it lies in,
    which said the nodes could not; what probes saw there otherwise stays."""
    data = read_json(_visibility_path()) or {}
    real = os.path.realpath(path)
    dropped = False
    for parts in data.values():
        for seen in parts.values():
            for p in [p for p, v in seen.items()
                      if v.get("state") in (ABSENT, READ_ONLY) and _within(real, os.path.realpath(p))]:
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


_REMEDY = ("The work is still possible: put what the job writes where the nodes see it. "
           "A bench: bench_setup(name=..., store_dir='<a directory the nodes write to>') "
           "moves it there. A batch job: cluster_submit(work_dir=...) puts its log and work "
           "there; cluster_probe_node(log_dir=...) the probe's. A workspace the nodes do not "
           "see: copy the project where they do ($WORK, $SCRATCH or the site's names for "
           "them) and work in the copy; a bench set up there runs there from this session. "
           "load_skill('run-on-cluster') says how, under \"When the compute nodes do not "
           "see the workspace\".")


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
                        f"(cluster_probe_node(partition='{partition}') does). A job that ends "
                        "with no log at all is the sign they lack it.")
                if note not in notes:
                    notes.append(note)
    return "", "", " ".join(notes)


# An absolute path in a command line, after what may come before one: a blank, a quote,
# an operator, or a flag's letter (``-I/opt/inc``).
_ABSOLUTE = re.compile(r"""(?:^|[\s'"=:;,|&<>(]|(?<=\s)-[A-Za-z])(/[^\s'"`;:,|&<>(){}$*?]+)""")


def paths_named(command: str) -> list[str]:
    """The absolute paths *command* names that exist on this host, ``~`` and ``$VAR`` expanded.

    One that exists is taken for something the job reads; one it would create is not here.
    """
    text = re.sub(r"(^|[\s=:'\"])~(?=/)", lambda m: m.group(1) + os.path.expanduser("~"),
                  os.path.expandvars(command))
    found = (m.group(1).rstrip("/") for m in _ABSOLUTE.finditer(text))
    return [p for p in dict.fromkeys(found) if p and os.path.exists(p)]


def command_check(host_name: str, partition: str, command: str) -> tuple[str, str, str]:
    """Whether the nodes of *partition* have what *command* names: ``(refusal, hint, notice)``.

    Refused only where a probe saw it missing; a path on this host's own temporary disk
    nobody checked from a node is let through with a notice.
    """
    own_disk = {os.path.realpath(p) for p in ("/tmp", "/var/tmp", "/dev/shm",
                                              os.environ.get("TMPDIR") or "/tmp")}
    doubtful = []
    for path in paths_named(command):
        view = node_view(host_name, partition, path)
        if view == ABSENT:
            return (f"The command names {path}, which a probe found missing on the compute "
                    f"nodes of '{partition}': the job would not find it.",
                    "Put what it reads where the nodes see it, in work_dir or a directory of "
                    f"the workspace, and name it there. cluster_probe_node(partition="
                    f"'{partition}') looks again if the site has changed.", "")
        if view is None and any(_within(os.path.realpath(path), d) for d in own_disk):
            doubtful.append(path)
    if not doubtful:
        return "", "", ""
    return "", "", (f"The command names {', '.join(doubtful[:3])}, on this host's temporary "
                    "disk: each compute node has its own, so the job may not find it there.")


# ── whether the nodes can build ───────────────────────────────────────────────

def parse_build_probe(text: str) -> dict:
    """The probe's ``cc`` section: ``{"status": ok|failed|none, "compiler", "error"}``, {}
    when it has none. ``headers_missing`` when the failure is the system's own headers,
    which no module brings back: nothing compiles C or C++ (nvcc included) there."""
    lines = [ln.rstrip() for ln in (text or "").strip().splitlines()]
    if not lines:
        return {}
    word, _, compiler = lines[0].partition(" ")
    if word not in ("ok", "failed", "none"):
        return {}
    out: dict = {"status": word}
    if compiler:
        out["compiler"] = compiler
    if word == "failed":
        out["error"] = "\n".join(lines[1:])[-400:]
        out["headers_missing"] = bool(re.search(r"(stdio|features|stdlib)\.h: No such file", out["error"]))
    return out


def parse_profilers(text: str) -> dict[str, dict]:
    """The probe's ``profilers`` section: ``{tool: {"path"}}`` for one that works there, else
    ``{tool: {"lacks": why}}``."""
    out: dict[str, dict] = {}
    for line in (text or "").splitlines():
        word, _, rest = line.strip().partition(" ")
        tool, _, said = rest.partition(" ")
        if tool and word in ("ok", "no"):
            out[tool] = {"path" if word == "ok" else "lacks": said}
    return out


def _partition_path(what: str) -> str:
    return os.path.join(os.path.dirname(_visibility_path()), f"{what}.json")


def _record_partition(what: str, host_name: str, partition: str, node: str, found: dict) -> None:
    """File *found*, what a probe on *node* of *partition* says of *what*."""
    data = read_json(_partition_path(what)) or {}
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    data.setdefault(host_name, {})[partition or "*"] = {**found, "node": node, "checked_at": stamp}
    write_json(_partition_path(what), data, indent=2)


def _partition_record(what: str, host_name: str, partition: str) -> dict:
    return ((read_json(_partition_path(what)) or {}).get(host_name) or {}).get(partition or "*") or {}


def record_profilers(host_name: str, partition: str, node: str, found: dict) -> None:
    """File the profilers a probe on *node* of *partition* tried there."""
    _record_partition("profilers", host_name, partition, node, {"tools": found})


def profilers_of(host_name: str, partition: str) -> dict:
    """The profilers a probe tried on *partition*'s nodes, {} when none looked."""
    return _partition_record("profilers", host_name, partition).get("tools") or {}


def record_build(host_name: str, partition: str, node: str, found: dict) -> None:
    """File what a probe on *node* of *partition* found of compiling there."""
    _record_partition("build", host_name, partition, node, found)


def build_check(host_name: str, partition: str) -> dict:
    """What a probe found of compiling on *partition*'s nodes, {} when none looked."""
    return _partition_record("build", host_name, partition)
