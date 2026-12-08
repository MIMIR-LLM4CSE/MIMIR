"""Where submitted work runs, as data (``mimir.cluster/1``).

Deliberately not the host MIMIR runs on — that is usually a login node, the one machine
nothing will be measured on. What the state says is where the work goes: the queue the
user waits in, the room on the partitions they may submit to, and the hardware of the
nodes their code will be built for. Every read is served from a cache: a reader
refreshes on a timer.
"""

import concurrent.futures
import contextlib
import hashlib
import json
import os
import threading
import time
from typing import Any, Callable

from ...shared.cluster.site import hosts as scheduler_hosts, name_of as host_name
from .node_profiles import hardware_of, profile_host_dir, read_node_profile
from .cluster_reads import (
    cached_cluster_digest as cluster_digest,
    cluster_load,
    forget_cluster_digest,
    usable_set,
)
from .node_records import HARDWARE_FIELDS, gpu_label, gpus_of, hardware_key, sum_room

# A reader refreshes on a timer while a turn runs, so every read below is served from
# a cache. Two clocks, because the facts age at different speeds: the user's queue moves
# between two refreshes; what is free on a cluster is a node listing and a queue read away.
# The hardware itself is the digest's, kept for the life of the process.
_QUEUE_TTL_SECS = 15
# A running job, in Slurm's word or LSF's.
_RUNNING = ("RUNNING", "RUN")
_LOAD_TTL_SECS = 30
_CACHE: dict = {}


def _cached(key: str, ttl: int, produce):
    """*produce()* at most once every *ttl* seconds, per server process.

    A failure serves the last good answer rather than a blank: a transient listing is a
    reason to show what was true a minute ago, not to empty the section.
    """
    entry = _CACHE.get(key)
    now = time.time()
    if entry and now - entry["at"] <= ttl:
        return entry["value"]
    try:
        value = produce()
    except Exception:
        return entry["value"] if entry else None
    _CACHE[key] = {"at": now, "value": value}
    return value


def _jobs(read_queue: Callable[[], dict]) -> dict | None:
    """The user's own jobs, counted by state. None when the queue cannot be read."""
    payload = _cached("queue", _QUEUE_TTL_SECS, read_queue)
    if not payload or payload.get("status") != "ok":
        return None
    counts: dict[str, int] = {}
    for job in payload.get("jobs") or []:
        state = str(job.get("state") or "?")
        counts[state] = counts.get(state, 0) + 1
    return {"by_state": counts, "running": sum(counts.get(word, 0) for word in _RUNNING)}


def _kind_words(kind: dict) -> str:
    """A node kind as the model would name it in a request: GPUs, CPUs, memory."""
    parts = [gpu_label(str(kind.get("gres") or ""))]
    if kind.get("cpus"):
        parts.append(f"{kind['cpus']} CPUs")
    mem_mb = kind.get("mem_mb")
    if isinstance(mem_mb, (int, float)) and mem_mb:
        parts.append(f"{round(mem_mb / 1024)} GB")
    return " · ".join(p for p in parts if p) or str(kind.get("arch") or "node")


def _kind_id(host: str, kind: dict) -> str:
    """A stable id for one node kind of one scheduler, from its hardware (a reader keys on it)."""
    payload = json.dumps([kind.get(f) for f in HARDWARE_FIELDS], sort_keys=True,
                         default=str)
    digest = hashlib.sha1(payload.encode()).hexdigest()[:8]
    return f"host:{host_name(host)}/kind:{digest}"


def _profile(kind: dict, host: str) -> dict | None:
    """What a probe found on a node of this kind (CPU, ISA, ``-march=native``), or None."""
    for node in kind.get("example_nodes") or []:
        record = read_node_profile(node, host)
        if not record or not record.get("profile"):
            continue
        profile = record["profile"]
        cpu = profile.get("cpu") or {}
        node_os = profile.get("os") or {}
        device = ((profile.get("gpu") or {}).get("devices") or [{}])[0]
        return {
            "node": record.get("node", node),
            "probed_at": record.get("probed_at") or "",
            "partial": bool(record.get("partial")),
            "partial_reason": str(record.get("partial_reason") or ""),
            "cpu_model": cpu.get("model") or "",
            "simd": sorted(k for k, v in (cpu.get("simd") or {}).items() if v),
            "march": (profile.get("march") or {}).get("native") or "",
            "os": ({"id": node_os["id"], "version": node_os.get("version") or "",
                    "glibc": node_os.get("glibc") or ""} if node_os.get("id") else None),
            # As nvidia-smi says it (``81920 MiB``): the scheduler never names it.
            "gpu_memory": str(device.get("memory") or ""),
            "compute_cap": str(device.get("compute_cap") or ""),
        }
    return None


def _kind(host: str, name: str, kind: dict, room: dict | None,
          partitions: list[str]) -> dict:
    """One kind of machine: its hardware, where it is, its room, what a probe found."""
    profile = _profile(kind, host)
    entry: dict[str, Any] = {
        "id": _kind_id(host, kind),
        **{f: kind.get(f) for f in HARDWARE_FIELDS},
        "gpus": [{"model": model, "count": n}
                 for model, n in gpus_of(str(kind.get("gres") or ""))],
        "partitions": list(kind.get("partitions") or []),
        "nodes": list(kind.get("example_nodes") or []),
        "nodes_total": kind.get("nodes_total") or len(kind.get("example_nodes") or []),
        "room": room,
        "profile": profile,
        "actions": [],
    }
    if profile is None:
        # The request that would profile it, worded by the end that knows the scheduler
        # and the partition: text for the model, not for the reader.
        part = next((p for p in partitions if p in entry["partitions"]),
                    partitions[0] if partitions else "")
        entry["actions"].append({"id": "probe", "ask": (
            f"Probe one node of the '{_kind_words(kind)}' kind on scheduler '{name}', "
            f"partition '{part}', so its CPU model, vector ISA and -march are known "
            f"before anything is built for it.")})
    return entry


def _partitions(digest: dict, load: dict) -> list[dict]:
    """Each usable partition with a node in service: its room, and the jobs waiting for it.

    In the site's own order (sinfo's or bqueues'). ``waiting`` is None when the queue did
    not answer: unknown, not zero.
    """
    queue = load.get("queue")
    out = []
    for name in dict.fromkeys(str(p.get("partition") or "") for p in digest["partitions"]):
        members = [n for n in load["nodes"] if name in n["partitions"]]
        if not members:
            continue
        out.append({"name": name, "room": sum_room(members),
                    "waiting": None if queue is None
                    else int((queue.get(name) or {}).get("waiting", 0))})
    return out


def _read_host(host: str) -> tuple[dict, dict | None]:
    """*host*'s digest (memoised) and its load (cached for ``_LOAD_TTL_SECS``)."""
    digest = cluster_digest(host)
    if not digest["source"]:
        return digest, None
    load = _cached(f"load:{host}", _LOAD_TTL_SECS,
                   lambda: cluster_load(host, usable=usable_set(digest)))
    return digest, load


def _schedulers() -> list[dict]:
    """Every scheduler that answered: its room, its partitions and its node kinds.

    A host whose digest could not be read is left out: a name that never answered may
    not be a cluster at all. ``load`` is None when the node listing did not answer.
    """
    hosts = scheduler_hosts()
    # Every host at once. Each miss is an ssh away and waits on a scheduler rather than
    # on this process, so one after another a read cost the sum of the clusters it
    # reaches; together it costs the slowest of them.
    reads: dict[str, tuple[dict, dict | None]] = {}
    if len(hosts) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(hosts)) as pool:
            futures = {h: pool.submit(_read_host, h) for h in hosts}
            for h, done in futures.items():
                with contextlib.suppress(Exception):
                    reads[h] = done.result()
    out = []
    for host in hosts:
        digest, load = reads.get(host) or _read_host(host)
        if digest["source"]:
            out.append(_scheduler(host, digest, load))
    return out


def _scheduler(host: str, digest: dict, load: dict | None) -> dict:
    name = host_name(host)
    members: dict[tuple, list[dict]] = {}
    for node in (load or {}).get("nodes") or []:
        members.setdefault(hardware_key(node), []).append(node)
    partitions = [str(p.get("partition") or "") for p in digest["partitions"]]
    left_out = digest.get("left_out") or {}
    entry: dict[str, Any] = {
        "name": name,
        # The ssh target, None for this host: it answers sbatch or bsub itself.
        "ssh": host or None,
        "local": not host,
        "private_jobs": bool(digest.get("private_jobs")),
        "degraded": digest["degraded"] or None,
        # What no reader is shown, and why: outside the user's partitions.
        "left_out": {"nodes": int(left_out.get("nodes") or 0),
                     "partitions": dict(left_out.get("partitions") or {})},
        "load": None,
        "kinds": [_kind(host, name, kind,
                        sum_room(members.get(hardware_key(kind), [])) if load else None,
                        partitions)
                  for kind in digest["node_types"]],
        # The local scheduler has no record to drop: it is this host answering.
        "actions": [{"id": "forget", "tool": "cluster_schedulers",
                     "args": {"forget": name}}] if host else [],
    }
    if load:
        entry["load"] = {"read_at": load["read_at"],
                         "queue_read": load.get("queue") is not None,
                         "room": sum_room(load["nodes"]),
                         "partitions": _partitions(digest, load)}
    else:
        entry["hardware"] = hardware_of(host).get("hardware", "")
    return entry


def _schedulers_cached() -> list[dict]:
    """The schedulers, read again when the registry or a profile directory changes."""
    hosts = scheduler_hosts()
    stamps = []
    for host in hosts:
        try:
            stamps.append(os.stat(profile_host_dir(host)).st_mtime_ns)
        except OSError:
            stamps.append(0)
    key = (tuple(hosts), tuple(stamps))
    entry = _CACHE.get("hosts")
    now = time.time()
    if entry and entry.get("key") == key:
        if now - entry["at"] <= _LOAD_TTL_SECS:
            return entry["value"]
    try:
        value = _schedulers()
    except Exception:
        return entry["value"] if entry else []
    _CACHE["hosts"] = {"at": now, "key": key, "value": value}
    return value


_LOCK = threading.Lock()


def report(refresh: bool, read_queue: Callable[[], dict]) -> dict:
    """The cluster as data: *read_queue* is the server's own read of the user's jobs.

    *refresh* drops every cache first, the per-host digest included.
    """
    with _LOCK:
        if refresh:
            _CACHE.clear()
            forget_cluster_digest()
        return {"jobs": _jobs(read_queue), "schedulers": _schedulers_cached()}


def forget(host: str | None = None) -> None:
    """Drop what is held about *host*, or everything, so the next report reads it again."""
    with _LOCK:
        if host is None:
            _CACHE.clear()
            return
        _CACHE.pop(f"load:{host}", None)
        _CACHE.pop("hosts", None)
