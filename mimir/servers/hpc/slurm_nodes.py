"""Parsing of Slurm's node, partition and queue listings (``scontrol``, ``sinfo``,
``squeue``) into ``node_records``' shapes. Pure."""

import re

from .node_records import as_int, gpu_count, parse_pipe_table


# The node facts read below are all single-token values: the fields that can contain
# spaces (OS, Reason) are deliberately left alone, which is what lets a simple
# `KEY=<non-space>` scan stand in for a real parser.


def clean_gres(value: str) -> str:
    """'gpu:a100:8(S:1,3,5,7)' -> 'gpu:a100:8'; '(null)' -> ''."""
    if not value or value == "(null)":
        return ""
    return re.sub(r"\(S:[^)]*\)", "", value)


def _allocated_gpus(line: str, raw: dict) -> int | None:
    """``gres/gpu=N`` of AllocTRES; 0 when the field is there and empty, None when absent."""
    if "AllocTRES=" not in line:
        return None
    m = re.search(r"gres/gpu=(\d+)", raw.get("AllocTRES", ""))
    return int(m.group(1)) if m else 0


def parse_scontrol_nodes(stdout: str) -> list[dict]:
    nodes = []
    for line in stdout.splitlines():
        if "NodeName=" not in line:
            continue
        raw = {k: v for k, v in re.findall(r"\b(\w+)=([^\s]+)", line)}
        gres = clean_gres(raw.get("Gres", ""))
        cpu_tot, cpu_alloc = as_int(raw.get("CPUTot", "")), as_int(raw.get("CPUAlloc", ""))
        features = raw.get("AvailableFeatures", "")
        nodes.append({
            "node":             raw.get("NodeName", ""),
            "arch":             raw.get("Arch", ""),
            "state":            raw.get("State", ""),
            "partitions":       [p for p in raw.get("Partitions", "").split(",") if p],
            "cpus":             cpu_tot,
            "cpus_allocated":   cpu_alloc,
            "cpus_free":        (cpu_tot - cpu_alloc) if cpu_tot is not None and cpu_alloc is not None else None,
            "cpu_load":         raw.get("CPULoad", ""),
            "sockets":          as_int(raw.get("Sockets", "")),
            "cores_per_socket": as_int(raw.get("CoresPerSocket", "")),
            "threads_per_core": as_int(raw.get("ThreadsPerCore", "")),
            "mem_mb":           as_int(raw.get("RealMemory", "")),
            "mem_free_mb":      as_int(raw.get("FreeMem", "")),
            "mem_alloc_mb":     as_int(raw.get("AllocMem", "")),
            "gres":             gres,
            "gpus":             gpu_count(gres),
            "gpus_allocated":   _allocated_gpus(line, raw),
            "features":         "" if features == "(null)" else features,
        })
    return nodes


# ── sinfo, the degraded spelling ──────────────────────────────────────────────
#
# ``scontrol show node`` is restricted on some sites. ``sinfo`` is readable everywhere
# and carries most of the same fields, so a cluster that refuses the first is still
# described — with the gaps named rather than defaulted, since a wrong architecture is
# worse than an unknown one.

# Asked for as one argv so the format string and the column list below cannot drift
# apart: they are one fact in two halves, and separated they break in silence.
SCONTROL_NODES_ARGV = ["scontrol", "show", "node", "-o"]

SINFO_NODES_FORMAT = "%N|%P|%t|%c|%m|%e|%G|%X|%Y|%Z"

_SINFO_NODES_COLUMNS = [
    "node", "partition", "state", "cpus", "mem_mb", "mem_free_mb", "gres",
    "sockets", "cores_per_socket", "threads_per_core",
]


def parse_sinfo_nodes(stdout: str) -> list[dict]:
    """``sinfo -N`` output in :func:`parse_scontrol_nodes`'s shape, unknown fields left empty.

    Rows are merged per node (one per partition otherwise).
    """
    nodes: list[dict] = []
    by_name: dict[str, dict] = {}
    for r in parse_pipe_table(stdout, _SINFO_NODES_COLUMNS):
        part = r["partition"].rstrip("*")
        if r["node"] in by_name:
            if part not in by_name[r["node"]]["partitions"]:
                by_name[r["node"]]["partitions"].append(part)
            continue
        by_name[r["node"]] = {
            "node": r["node"], "arch": "", "state": r["state"].upper(),
            "partitions": [part],
            "cpus": as_int(r["cpus"].rstrip("+")),
            "cpus_allocated": None, "cpus_free": None,
            "cpu_load": "", "sockets": as_int(r["sockets"]),
            "cores_per_socket": as_int(r["cores_per_socket"]),
            "threads_per_core": as_int(r["threads_per_core"]),
            "mem_mb": as_int(r["mem_mb"]), "mem_free_mb": as_int(r["mem_free_mb"]),
            "mem_alloc_mb": None,
            "gres": clean_gres(r["gres"]), "gpus": gpu_count(clean_gres(r["gres"])),
            "gpus_allocated": None, "features": "",
        }
        nodes.append(by_name[r["node"]])
    return nodes


# ── Who may use a partition ───────────────────────────────────────────────────
#
# ``sinfo`` without ``--all`` already leaves out hidden partitions and those closed to
# the user's groups; what it keeps can still be down, root-only or closed to the user's
# accounts, which only ``scontrol show partition`` says. A node in no partition left is
# not somewhere a job can go — a login or service node declared to Slurm, mostly.

SCONTROL_PARTITIONS_ARGV = ["scontrol", "show", "partition", "-o"]


def _names(value: str) -> set[str] | None:
    """``AllowAccounts=a,b`` as a set; None for ``ALL`` or an absent field (no restriction)."""
    if not value or value.upper() == "ALL":
        return None
    return {v for v in value.split(",") if v and v != "(null)"}


def parse_scontrol_partitions(stdout: str) -> dict[str, dict]:
    """``scontrol show partition -o`` as ``{name: restrictions}``."""
    out: dict[str, dict] = {}
    for line in stdout.splitlines():
        if "PartitionName=" not in line:
            continue
        raw = {k: v for k, v in re.findall(r"\b(\w+)=([^\s]+)", line)}
        out[raw["PartitionName"]] = {
            "allow_accounts": _names(raw.get("AllowAccounts", "")),
            "deny_accounts": _names(raw.get("DenyAccounts", "")) or set(),
            "root_only": raw.get("RootOnly", "NO").upper() == "YES",
        }
    return out


def parse_private_data(stdout: str) -> bool | None:
    """Whether ``scontrol show config``'s ``PrivateData`` hides other users' jobs; None if unsaid."""
    m = re.search(r"^\s*PrivateData\s*=\s*(\S*)", stdout or "", re.MULTILINE | re.IGNORECASE)
    if not m:
        return None
    return "jobs" in m.group(1).lower().split(",")


# ── What the queue already wants ──────────────────────────────────────────────
#
# Free cores are only room for a job that would be next. squeue says what is waiting in
# each partition, all users together; the jobs pending on Resources or Priority are the
# ones in line for that room, those held on a dependency, a limit or a begin time not.

SQUEUE_LOAD_FORMAT = "%P|%T|%C|%D|%b|%r"
_SQUEUE_LOAD_COLUMNS = ["partition", "state", "cpus", "nodes", "tres", "reason"]
_IN_LINE_REASONS = frozenset({"Resources", "Priority", "None", ""})


def _gpus_requested(tres: str) -> int:
    """GPUs per node of ``%b`` (``gres/gpu:a100:2``, ``gres:gpu:2``, ``N/A``)."""
    if "gpu" not in (tres or ""):
        return 0
    found = re.findall(r"gpu(?::[A-Za-z][^:,=]*)?[:=](\d+)", tres)
    return sum(int(n) for n in found) if found else 1


def parse_squeue_load(stdout: str) -> dict[str, dict]:
    """``{partition: {running, waiting, waiting_cpus, waiting_gpus, held}}`` from squeue.

    A job pending on ``p1,p2`` is waiting in both: either may be where it lands.
    """
    out: dict[str, dict] = {}
    for r in parse_pipe_table(stdout, _SQUEUE_LOAD_COLUMNS):
        for part in r["partition"].split(","):
            q = out.setdefault(part.rstrip("*"), {"running": 0, "waiting": 0,
                                                 "waiting_cpus": 0, "waiting_gpus": 0,
                                                 "held": 0})
            if r["state"] in ("RUNNING", "COMPLETING"):
                q["running"] += 1
            elif r["state"] == "PENDING":
                if r["reason"] not in _IN_LINE_REASONS:
                    q["held"] += 1
                    continue
                q["waiting"] += 1
                q["waiting_cpus"] += as_int(r["cpus"]) or 0
                q["waiting_gpus"] += _gpus_requested(r["tres"]) * (as_int(r["nodes"]) or 1)
    return out
