"""What MIMIR knows of a cluster's compute nodes, whichever scheduler described them. Pure.

A node is one record (``node``, ``arch``, ``state``, ``partitions``, ``cpus``, ``gres``…)
that ``slurm_nodes`` and ``lsf_hosts`` both fill: its ``state`` speaks Slurm's words
(``IDLE``, ``MIXED``, ``ALLOCATED``, ``DOWN``, ``DRAIN``), its GPUs a gres string
(``gpu:a100:4``), and its partitions are an LSF host's queues. Everything here reads
that record: the kinds of machine, who may use a partition, what is free.
"""

import hashlib
import json
import re
from typing import Any


def as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def gpus_of(gres: str) -> list[tuple[str, int]]:
    """The GPUs a gres string names, as (model, count): ``gpu:a100:4,gpu:2`` ->
    ``[("a100", 4), ("", 2)]``; the socket bindings and other resources are dropped."""
    out = []
    for item in re.sub(r"\([^)]*\)", "", gres or "").split(","):
        bits = item.strip().split(":")
        if bits[0] != "gpu":
            continue
        count = int(bits[-1]) if len(bits) > 1 and bits[-1].isdigit() else 1
        out.append((bits[1] if len(bits) > 2 else "", count))
    return out


def gpu_count(gres: str) -> int:
    """The GPUs a gres string names: ``gpu:a100:4,gpu:v100:2`` -> 6, ``gpu:2`` -> 2."""
    return sum(n for _, n in gpus_of(gres))


def gpu_label(gres: str) -> str:
    """The GPUs a gres string names, as a label: ``4× a100``, ``4× a100 + 2× v100``; empty
    when it names none."""
    return " + ".join(f"{n}× {model}".strip() for model, n in gpus_of(gres))


def gpu_request_note(types: list[dict], partition: str, gpus: int) -> str:
    """What the scheduler's description of *partition* (the digest's node *types*) says
    against a job asking *gpus* GPUs, else "". A fact for the caller, never a refusal."""
    wanted = {p.strip() for p in partition.split(",")}
    found = [t for t in types if wanted.intersection(t.get("partitions") or ())]
    if not found:
        return ""
    labels = sorted({label for t in found if (label := gpu_label(t.get("gres") or ""))})
    if labels and not gpus:
        return (f"'{partition}' has nodes with GPUs ({', '.join(labels)}) and this job asks for none: code that "
                "needs one finds none, whatever nvidia-smi lists there. Pass gpus= if it does.")
    if gpus and not labels:
        return (f"The scheduler describes no GPU on '{partition}', and this job asks for {gpus}: it may never "
                "start, or stop at once holding none. cluster_nodes lists the partitions that have some.")
    return ""


# What makes two nodes "the same kind of machine". Deliberately blind to the CPU
# model, which Slurm does not report: two generations with the same core count and
# memory share a key, which is why a probed node profile is per node.
HARDWARE_FIELDS = ("arch", "cpus", "mem_mb", "gres", "sockets",
                   "cores_per_socket", "threads_per_core", "features")


def hardware_key(node: dict) -> tuple:
    return tuple(node.get(k) for k in HARDWARE_FIELDS)


def aggregate_node_types(nodes: list[dict]) -> list[dict]:
    """Collapse nodes onto their hardware signature.

    A 124-node cluster listed one row per node buries the answer in noise; what the
    caller is choosing between is the handful of *kinds* of machine, and how much of
    each is free right now.
    """
    groups: dict[tuple, dict] = {}
    for n in nodes:
        g = groups.setdefault(hardware_key(n), {
            "arch": n["arch"], "cpus": n["cpus"], "mem_mb": n["mem_mb"],
            "mem_gb": round(n["mem_mb"] / 1024, 1) if n["mem_mb"] else None,
            "gres": n["gres"], "sockets": n["sockets"],
            "cores_per_socket": n["cores_per_socket"], "threads_per_core": n["threads_per_core"],
            "features": n["features"], "partitions": set(), "nodes_total": 0,
            "by_state": {}, "cpus_free_total": 0, "example_nodes": [],
        })
        g["partitions"].update(n["partitions"])
        g["nodes_total"] += 1
        state = (n["state"] or "UNKNOWN").split("+")[0].lower()
        g["by_state"][state] = g["by_state"].get(state, 0) + 1
        if n["cpus_free"]:
            g["cpus_free_total"] += n["cpus_free"]
        if len(g["example_nodes"]) < 3:
            g["example_nodes"].append(n["node"])

    out = []
    for g in groups.values():
        g["partitions"] = sorted(g["partitions"])
        out.append(g)
    # Most immediately usable first: idle nodes, then raw size.
    out.sort(key=lambda g: (-g["by_state"].get("idle", 0), -(g["cpus"] or 0)))
    return out


# Fields of an aggregated node type that describe the *machine*, not its current
# occupancy. The digest's freshness signal is computed over these alone: including
# by_state or cpus_free_total would make the signal change every few seconds as jobs
# start and end, which would turn a deterministic fingerprint into a busy-loop.
_STABLE_TYPE_FIELDS = HARDWARE_FIELDS + ("partitions",)


def stable_types(types: list[dict]) -> list[dict]:
    """The occupancy-free projection of :func:`aggregate_node_types` output."""
    return [{k: t.get(k) for k in _STABLE_TYPE_FIELDS} for t in types]


def stable_signature(nodes: list[dict]) -> str:
    """A SHA-1 over the cluster's hardware makeup, blind to what is running on it.

    Two calls a second apart return the same digest on a busy cluster; adding a node
    of a new kind, or changing a partition's membership, changes it.
    """
    types = stable_types(aggregate_node_types(nodes))
    payload = json.dumps(sorted(types, key=lambda t: json.dumps(t, sort_keys=True)),
                         sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def parse_pipe_table(stdout: str, columns: list[str]) -> list[dict]:
    """A ``|``-separated listing as dicts, one per line (Slurm's ``-o '%a|%b'``, LSF's
    ``delimiter='|'``). A row whose cell count disagrees with *columns* is dropped, not
    padded: a short line is a wrapped or truncated one, and padding it would invent
    values a caller cannot tell from real ones.
    """
    rows = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != len(columns):
            continue
        rows.append({columns[i]: parts[i] for i in range(len(columns))})
    return rows


# ── Who may use a partition ───────────────────────────────────────────────────


def usable_partitions(visible: list[dict], restrictions: dict[str, dict],
                      accounts: set[str] | None, user: str) -> tuple[list[str], dict[str, str]]:
    """``(usable names, {left-out name: why})`` from the listed partitions and their
    restrictions: ``root_only``, ``allow_accounts``/``deny_accounts`` (Slurm's),
    ``open_to_user`` (an LSF queue's USERS). *accounts* None is "not known": the account
    rules are then not applied, since a partition wrongly hidden is worse than one
    wrongly shown.
    """
    usable: list[str] = []
    left_out: dict[str, str] = {}
    for row in visible:
        name = str(row.get("partition") or "").rstrip("*")
        if not name or name in usable or name in left_out:
            continue
        rules = restrictions.get(name, {})
        availability = str(row.get("availability") or "up").lower()
        if availability != "up":
            left_out[name] = availability
        elif rules.get("root_only") and user != "root":
            left_out[name] = "root only"
        elif rules.get("open_to_user") is False:
            left_out[name] = "not open to you"
        elif accounts is not None and (
                (rules.get("allow_accounts") is not None
                 and not accounts & rules["allow_accounts"])
                or (accounts and accounts <= rules.get("deny_accounts", set()))):
            left_out[name] = "not open to your accounts"
        else:
            usable.append(name)
    return usable, left_out


def usable_nodes(nodes: list[dict], usable: set[str] | None) -> list[dict]:
    """The nodes a job of this user can land on, each narrowed to its usable partitions.

    *usable* None is "not known": only the nodes in no partition at all are left out.
    """
    out = []
    for n in nodes:
        parts = [p for p in n["partitions"] if usable is None or p in usable]
        if parts:
            out.append({**n, "partitions": parts})
    return out


# ── What is free right now ────────────────────────────────────────────────────
#
# A node can be in a partition and still take nothing: down, drained or draining,
# reserved, in maintenance, not responding. Those are counted, never offered as room.

_OUT_OF_SERVICE = frozenset({
    "DOWN", "DRAIN", "DRAINED", "DRAINING", "DRNG", "FAIL", "FAILING", "FUTURE", "FUTR",
    "MAINT", "MAINTENANCE", "NOT_RESPONDING", "INVAL", "UNKNOWN", "UNK", "RESERVED",
    "RESV", "REBOOT_ISSUED", "REBOOT_REQUESTED", "POWERING_DOWN", "POWER_DOWN",
})


def out_of_service(state: str) -> bool:
    """Whether a node in *state* (scontrol's ``IDLE+DRAIN``, sinfo's ``down*``, or an LSF
    host's status read as one of those) takes no job."""
    if "*" in (state or ""):            # sinfo's mark for a node that does not respond
        return True
    words = {w.strip("~#!%$@^-*").upper() for w in (state or "UNKNOWN").split("+")}
    return bool(words & _OUT_OF_SERVICE)


# Below this much unallocated memory a node's free cores cannot hold a job.
_MIN_FREE_MEM_MB = 1024


def node_room(node: dict) -> dict | None:
    """What *node* could give a job now (None when it is out of service).

    ``cpus_free`` and ``gpus_free`` are None where the scheduler did not say (sinfo on a mixed
    node). Free cores on a node whose memory is all allocated are not room.
    """
    if out_of_service(node.get("state", "")):
        return None
    base = (node.get("state") or "").split("+")[0].strip("~#!%$@^-*").upper()
    cpus = node.get("cpus") or 0
    alloc = node.get("cpus_allocated")
    if alloc is not None:
        cpus_free = max(cpus - alloc, 0)
    else:
        cpus_free = cpus if base == "IDLE" else 0 if base in ("ALLOC", "ALLOCATED") else None
    mem, mem_alloc = node.get("mem_mb"), node.get("mem_alloc_mb")
    if mem and mem_alloc is not None and mem - mem_alloc < _MIN_FREE_MEM_MB:
        cpus_free = 0
    gpus = node.get("gpus") or 0
    gpus_alloc = node.get("gpus_allocated")
    gpus_free: int | None
    if not gpus:
        gpus_free = 0
    elif gpus_alloc is not None:
        gpus_free = max(gpus - gpus_alloc, 0)
    else:
        gpus_free = gpus if base == "IDLE" else None
    return {"idle": (alloc == 0) if alloc is not None else base == "IDLE",
            "cpus": cpus, "cpus_free": cpus_free, "gpus": gpus, "gpus_free": gpus_free}


def sum_room(nodes: list[dict]) -> dict:
    """The room of *nodes* together; a free count is None when any node's was unknown."""
    total: dict[str, int | None] = {"nodes": 0, "out": 0, "idle": 0, "cpus": 0, "cpus_free": 0,
                                    "gpus": 0, "gpus_free": 0}
    counted = out = idle = 0
    for n in nodes:
        room = node_room(n)
        if room is None:
            out += 1
            continue
        counted += 1
        idle += int(room["idle"])
        for key in ("cpus", "cpus_free", "gpus", "gpus_free"):
            have = total[key]
            total[key] = None if have is None or room[key] is None else have + room[key]
    total.update(nodes=counted, out=out, idle=idle)
    return total
