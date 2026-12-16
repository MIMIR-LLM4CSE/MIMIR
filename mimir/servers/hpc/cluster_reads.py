"""What a scheduler says of its cluster, read the same way for Slurm and LSF: the nodes,
the partitions (LSF's queues), who may use them, what waits, and the jobs.

Each read goes to the reader of *host*'s kind (``_SlurmReads``, ``_LsfReads``), whose
pure parsing is ``slurm_nodes``' or ``lsf_hosts``'; both answer in ``node_records``'
shapes. The digest built from them is occupancy-free (``node_records.stable_types``),
so it is kept per process and host; ``cluster_schedulers(add=…)`` re-probes.
"""

from __future__ import annotations

import shlex

from . import lsf_hosts
from .node_records import (
    aggregate_node_types,
    parse_pipe_table,
    stable_signature,
    stable_types,
    usable_nodes,
    usable_partitions,
)
from .slurm_nodes import (
    SCONTROL_NODES_ARGV,
    SCONTROL_PARTITIONS_ARGV,
    SINFO_NODES_FORMAT,
    SQUEUE_LOAD_FORMAT,
    parse_private_data,
    parse_scontrol_nodes,
    parse_scontrol_partitions,
    parse_sinfo_nodes,
    parse_squeue_load,
)
from ...shared.cluster import commands
from ...shared.cluster.schedulers import LSF, SLURM, lsf_quiet
from ...shared.cluster.site import LOCAL, kind_of, name_of, scheduler_is_local
from ...shared.clock import utc_stamp

# Long enough for ``scontrol show node`` on a cluster of a few thousand nodes, short
# enough that a host which has stopped answering does not hold up a listing built from
# several of them.
_TIMEOUT = 20

DEGRADED = "scontrol unavailable: architecture, node features and live CPU occupancy are unknown."

# What each node listing leaves unknown, by the tool that gave it.
_DEGRADED_BY_SOURCE = {"sinfo": DEGRADED}

# The columns cluster_queue lists, whichever scheduler.
JOB_COLUMNS = ["job_id", "user", "state", "elapsed", "time_limit", "nodes", "reason_or_node", "name"]

# One digest per host, for the life of the process. Failures are not entered: a cluster
# that was down for one call must not be silent until the server restarts.
_MEMO: dict[str, dict] = {}

_SECTION = lsf_hosts.SECTION


def degraded_of(source: str) -> str:
    """What a node listing from *source* cannot say, or "" when it says it all."""
    return _DEGRADED_BY_SOURCE.get(source, "")


def _empty(host: str) -> dict:
    return {"scheduler": name_of(host), "built_at": utc_stamp(), "node_types": [],
            "partitions": [], "signature": "", "source": "", "degraded": "",
            "left_out": {"nodes": 0, "partitions": {}}, "private_jobs": None}


# ── Slurm ─────────────────────────────────────────────────────────────────────

# The partition columns, in the order the format string asks for them, the live state's
# beside its letter. One fact in two halves, kept adjacent for the same reason
# ``slurm_nodes`` keeps its own pair that way.
_PARTITION_FIELDS = [("%P", "partition"), ("%a", "availability"), ("%l", "time_limit"),
                     ("%D", "nodes"), ("%t", "state"), ("%c", "cpus_per_node"),
                     ("%m", "mem_mb_per_node")]

# One login shell for the facts access is decided from. The separator stands between
# sections, so a command that printed nothing leaves its section empty.
_SLURM_ACCESS = (f"{shlex.join(SCONTROL_PARTITIONS_ARGV)} 2>/dev/null; echo {_SECTION}; "
                 "sacctmgr -nP show assoc where user=\"$USER\" format=account "
                 f"2>/dev/null; echo {_SECTION}; id -un; echo {_SECTION}; "
                 "scontrol show config 2>/dev/null | grep -i '^PrivateData'")


class _SlurmReads:
    label = "Slurm"
    nodes_tools = "Neither scontrol nor sinfo"
    partitions_tool = "sinfo"
    queue_tool = "squeue"

    @staticmethod
    def nodes(host: str, timeout: int) -> tuple[list[dict] | None, str]:
        stdout = commands.capture(shlex.join(SCONTROL_NODES_ARGV), timeout, host=host)
        if stdout is not None:
            return parse_scontrol_nodes(stdout), "scontrol"
        stdout = commands.capture(f"sinfo -N -h -o '{SINFO_NODES_FORMAT}'", timeout, host=host)
        if stdout is None:
            return None, ""
        return parse_sinfo_nodes(stdout), "sinfo"

    @staticmethod
    def partitions(host: str, timeout: int, states: bool) -> list[dict] | None:
        fields = [(f, c) for f, c in _PARTITION_FIELDS if states or c != "state"]
        stdout = commands.capture("sinfo -h -o '" + "|".join(f for f, _ in fields) + "'",
                                  timeout, host=host)
        if stdout is None:
            return None
        rows = parse_pipe_table(stdout, [c for _, c in fields])
        for row in rows:
            row["partition"] = row["partition"].rstrip("*")
        return rows

    @staticmethod
    def queue_load(host: str, timeout: int) -> dict[str, dict] | None:
        stdout = commands.capture(f"squeue -h -t PENDING,RUNNING -o '{SQUEUE_LOAD_FORMAT}'",
                                  timeout, host=host)
        return parse_squeue_load(stdout) if stdout is not None else None

    @staticmethod
    def access(host: str, timeout: int) -> dict:
        parts = lsf_hosts.sections(commands.capture(_SLURM_ACCESS, timeout, host=host) or "", 4)
        if parts is None:
            return {"restrictions": {}, "accounts": None, "user": "", "private_jobs": None}
        # No association at all is a site without accounting rather than a user with no
        # right anywhere, so it is read as "not known".
        accounts = {a.strip() for a in parts[1].splitlines() if a.strip()} or None
        return {"restrictions": parse_scontrol_partitions(parts[0]), "accounts": accounts,
                "user": parts[2].strip(), "private_jobs": parse_private_data(parts[3])}

    @staticmethod
    def jobs(host: str, user_only: bool, states: str, timeout: int) -> tuple[list[dict] | None, dict]:
        user_flag = " -u $USER" if user_only else ""
        state_flag = f" -t {shlex.quote(states)}" if states else ""
        result = commands.run_bash(f"squeue -h{user_flag}{state_flag} -o '%i|%u|%T|%M|%l|%D|%R|%j'",
                                   timeout, host=host)
        if result["status"] != "ok":
            return None, result
        return parse_pipe_table(result.get("stdout", ""), JOB_COLUMNS), result


# ── LSF ───────────────────────────────────────────────────────────────────────

# Hosts, their load, their GPUs, the queues and the host groups the queues name: one
# login shell. lshosts and bhosts must answer; the rest may print nothing.
_LSF_CLUSTER = (f"lshosts -w; echo {_SECTION}; bhosts -w; echo {_SECTION}; "
                f"lshosts -gpu -w 2>/dev/null; echo {_SECTION}; bqueues -l 2>/dev/null; "
                f"echo {_SECTION}; bmgroup -w 2>/dev/null; true")
_LSF_ACCESS = (f"bqueues -l 2>/dev/null; echo {_SECTION}; bugroup -w 2>/dev/null; "
               f"echo {_SECTION}; id -un")


def _lsf_cluster(host: str, timeout: int) -> tuple[list[dict], dict[str, dict]] | None:
    """*host*'s batch hosts as node records and its queues; None when lshosts or bhosts did not answer."""
    parts = lsf_hosts.sections(commands.capture(_LSF_CLUSTER, timeout, host=host) or "", 5)
    if parts is None:
        return None
    hosts, load = lsf_hosts.parse_lshosts(parts[0]), lsf_hosts.parse_bhosts(parts[1])
    if not hosts or not load:
        return None
    queues = lsf_hosts.parse_bqueues_long(parts[3])
    node_list = lsf_hosts.nodes(hosts, load, lsf_hosts.parse_lshosts_gpu(parts[2]),
                                queues, lsf_hosts.parse_groups(parts[4]))
    return node_list, queues


class _LsfReads:
    label = "LSF"
    nodes_tools = "Neither lshosts nor bhosts"
    partitions_tool = "bqueues"
    queue_tool = "bjobs"

    @staticmethod
    def nodes(host: str, timeout: int) -> tuple[list[dict] | None, str]:
        read = _lsf_cluster(host, timeout)
        return (read[0], "lshosts") if read else (None, "")

    @staticmethod
    def partitions(host: str, timeout: int, states: bool) -> list[dict] | None:
        read = _lsf_cluster(host, timeout)
        if not read or not read[1]:
            return None
        return lsf_hosts.partition_rows(read[1], read[0])

    @staticmethod
    def queue_load(host: str, timeout: int) -> dict[str, dict] | None:
        stdout = commands.capture(lsf_quiet(
            f"bjobs -u all -noheader -o \"{lsf_hosts.LOAD_FIELDS} delimiter='|'\""),
            timeout, host=host)
        return lsf_hosts.parse_bjobs_load(stdout) if stdout is not None else None

    @staticmethod
    def access(host: str, timeout: int) -> dict:
        parts = lsf_hosts.sections(commands.capture(_LSF_ACCESS, timeout, host=host) or "", 3)
        if parts is None:
            return {"restrictions": {}, "accounts": None, "user": "", "private_jobs": None}
        user = parts[2].strip()
        groups = lsf_hosts.parse_groups(parts[1]) if parts[1].strip() else None
        restrictions = {name: {"open_to_user": lsf_hosts.open_to(info["users"], user, groups)}
                        for name, info in lsf_hosts.parse_bqueues_long(parts[0]).items()}
        # An LSF project (-P) is a charge code, not a right: there is no account rule.
        return {"restrictions": restrictions, "accounts": None, "user": user,
                "private_jobs": None}

    @staticmethod
    def jobs(host: str, user_only: bool, states: str, timeout: int) -> tuple[list[dict] | None, dict]:
        wanted = lsf_hosts.state_filter(states)
        finished = bool(wanted and wanted & {"DONE", "EXIT"})
        who = "$USER" if user_only else "all"
        result = commands.run_bash(lsf_quiet(
            f"bjobs{' -a' if finished else ''} -noheader -u {who} "
            f"-o \"{lsf_hosts.JOB_FIELDS} delimiter='|'\""), timeout, host=host)
        if result["status"] != "ok":
            return None, result
        return lsf_hosts.parse_bjobs_rows(result.get("stdout", ""), wanted), result


_READS = {SLURM.kind: _SlurmReads, LSF.kind: _LsfReads}


def reads_for(host: str):
    """The reader of *host*'s scheduler kind."""
    return _READS[kind_of(host)]


def read_nodes(host: str, timeout: int = _TIMEOUT) -> tuple[list[dict] | None, str]:
    """*host*'s nodes and the tool that gave them (``scontrol``, ``sinfo`` — see
    :func:`degraded_of` — or ``lshosts``); ``(None, "")`` if none answered."""
    return reads_for(host).nodes(host, timeout)


def read_partitions(host: str, timeout: int = _TIMEOUT, *, states: bool = False) -> list[dict] | None:
    """*host*'s partitions (an LSF host's queues), the default one's ``*`` dropped; with
    *states*, Slurm's one row per partition and node state. None when nothing answered."""
    return reads_for(host).partitions(host, timeout, states)


def read_queue_load(host: str, timeout: int = _TIMEOUT) -> dict[str, dict] | None:
    """What waits and runs on *host*, per partition, every user
    (``{partition: {running, waiting, waiting_cpus, waiting_gpus, held}}``); None when
    the queue did not answer."""
    return reads_for(host).queue_load(host, timeout)


def read_jobs(host: str, user_only: bool, states: str = "",
              timeout: int = _TIMEOUT) -> tuple[list[dict] | None, dict]:
    """*host*'s queued jobs as :data:`JOB_COLUMNS` rows, and the command's result (None
    rows when it failed). *states* takes Slurm's words or LSF's."""
    return reads_for(host).jobs(host, user_only, states, timeout)


def cluster_digest(host: str = LOCAL, *, timeout: int = _TIMEOUT) -> dict:
    """*host*'s node kinds and partitions, probed; ``source`` names the tool that answered ("" none).

    Only the nodes and partitions this user can submit to are kept; ``left_out`` counts
    the rest. ``private_jobs`` is True where the queue shows this user only their own jobs.
    """
    if host == LOCAL and not scheduler_is_local():
        return _empty(host)
    reads = reads_for(host)
    digest = _empty(host)
    nodes, digest["source"] = reads.nodes(host, timeout)
    if nodes is None:
        return digest
    digest["degraded"] = degraded_of(digest["source"])

    rows = reads.partitions(host, timeout, False) or []
    access = reads.access(host, timeout)
    digest["private_jobs"] = access["private_jobs"]
    usable: set[str] | None = None
    if rows:
        usable_names, left_out = usable_partitions(
            rows, access["restrictions"], access["accounts"], access["user"])
        usable = set(usable_names)
        rows = [row for row in rows if row["partition"] in usable]
        digest["left_out"]["partitions"] = left_out
    digest["partitions"] = rows

    kept = usable_nodes(nodes, usable)
    digest["left_out"]["nodes"] = len(nodes) - len(kept)
    types = aggregate_node_types(kept) if kept else []
    # Names and counts are not occupancy; the signature below is computed without them.
    digest["node_types"] = [
        {**stable, "example_nodes": t["example_nodes"], "nodes_total": t["nodes_total"]}
        for stable, t in zip(stable_types(types), types)
    ]
    digest["signature"] = stable_signature(kept) if kept else ""
    return digest


def usable_set(digest: dict) -> set[str] | None:
    """The partitions *digest* found usable; None when none were listed."""
    return {p["partition"] for p in digest["partitions"]} if digest["partitions"] else None


def cluster_load(host: str = LOCAL, *, usable: set[str] | None = None,
                 timeout: int = _TIMEOUT) -> dict | None:
    """What is free on *host* now and what its queue wants: never kept. None if no answer.

    ``nodes`` are the usable ones (:func:`usable_nodes` over *usable*); ``queue`` is
    :func:`read_queue_load`'s, None when the queue did not answer.
    """
    nodes, source = read_nodes(host, timeout)
    if nodes is None:
        return None
    return {"source": source, "read_at": utc_stamp(),
            "nodes": usable_nodes(nodes, usable), "queue": read_queue_load(host, timeout)}


def cached_cluster_digest(host: str = LOCAL, *, timeout: int = _TIMEOUT) -> dict:
    """:func:`cluster_digest`, kept for the process once *host* has answered."""
    held = _MEMO.get(host)
    if held is not None:
        return held
    digest = cluster_digest(host, timeout=timeout)
    if digest["source"]:
        _MEMO[host] = digest
    return digest


def forget_cluster_digest(host: str | None = None) -> None:
    """Drop the digest held for *host*, or all of them (this process only)."""
    if host is None:
        _MEMO.clear()
    else:
        _MEMO.pop(host, None)
