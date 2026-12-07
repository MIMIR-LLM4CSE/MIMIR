"""Parsing of LSF's host, queue and job listings (``lshosts``, ``bhosts``, ``bqueues -l``,
``bmgroup``, ``bugroup``, ``bjobs -o``) into ``node_records``' shapes. Pure.

An LSF queue stands where a Slurm partition does: a host's ``partitions`` are the queues
whose HOSTS take it, and a queue is usable when it is open and its USERS name this user.
"""

from __future__ import annotations

import re

from .node_records import as_int, gpu_count, parse_pipe_table

# Every read below is one login shell; sections are split on this line.
SECTION = "@@mimir@@"


def sections(stdout: str, count: int) -> list[str] | None:
    """*stdout* cut at :data:`SECTION` lines into *count* parts; None when it is not so."""
    parts = (stdout or "").split(SECTION + "\n")
    return parts if len(parts) == count else None


def _table(stdout: str, last_rest: bool = False) -> list[dict]:
    """A whitespace-aligned listing as dicts keyed by its header's words.

    *last_rest* gives the last column the rest of the line (lshosts' ``(a b c)``
    RESOURCES). A row with fewer words than the header is dropped.
    """
    lines = [line for line in (stdout or "").splitlines() if line.strip()]
    if not lines:
        return []
    header = lines[0].split()
    rows = []
    for line in lines[1:]:
        words = line.split()
        if last_rest and len(words) > len(header):
            words = words[:len(header) - 1] + [" ".join(words[len(header) - 1:])]
        if len(words) != len(header):
            continue
        rows.append(dict(zip(header, words)))
    return rows


# ── Hosts ─────────────────────────────────────────────────────────────────────

# lshosts' type, in the spelling uname -m gives.
_ARCH = {"X86_64": "x86_64", "LINUX64": "x86_64", "LINUXAMD64": "x86_64",
         "LINUXPPC64": "ppc64le", "LINUXPPC64LE": "ppc64le", "PPC64LE": "ppc64le",
         "ARM64": "aarch64", "AARCH64": "aarch64", "LINUXARM64": "aarch64"}


def arch_of(lsf_type: str) -> str:
    """``X86_64`` as ``x86_64``; a type with no known spelling lowercased, ``-`` as ""."""
    word = (lsf_type or "").strip().upper()
    if not word or word in ("-", "UNKNOWN"):
        return ""
    return _ARCH.get(word, word.lower())


def mem_mb(value: str) -> int | None:
    """lshosts' ``251.5G`` (or ``128000M``, ``1T``, ``512K``) in megabytes; None for ``-``."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([KMGTP]?)B?\s*", (value or "").upper())
    if not m:
        return None
    scale = {"K": 1 / 1024, "": 1, "M": 1, "G": 1024, "T": 1024 ** 2, "P": 1024 ** 3}
    return int(round(float(m.group(1)) * scale[m.group(2)]))


def parse_lshosts(stdout: str) -> dict[str, dict]:
    """``lshosts -w`` as ``{host: facts}``, server hosts only. ``nprocs``, ``ncores`` and
    ``nthreads`` are read where the site's lshosts prints them."""
    out: dict[str, dict] = {}
    for row in _table(stdout, last_rest=True):
        if row.get("server", "Yes").lower() == "no":
            continue
        resources = row.get("RESOURCES", "").strip("()")
        out[row["HOST_NAME"]] = {
            "arch": arch_of(row.get("type", "")),
            "model": "" if row.get("model") in (None, "-") else row["model"],
            "cpus": as_int(row.get("ncpus", "")),
            "sockets": as_int(row.get("nprocs", "")),
            "cores_per_socket": as_int(row.get("ncores", "")),
            "threads_per_core": as_int(row.get("nthreads", "")),
            "mem_mb": mem_mb(row.get("maxmem", "")),
            "features": ",".join(resources.split()),
        }
    return out


def parse_lshosts_gpu(stdout: str) -> dict[str, str]:
    """``lshosts -gpu -w`` as ``{host: gres}`` (``gpu:<model>:<n>`` per model).

    One row per GPU, the host named on its first only.
    """
    lines = [line for line in (stdout or "").splitlines() if line.strip()]
    if not lines or not lines[0].split() or lines[0].split()[0] != "HOST_NAME":
        return {}
    header = lines[0].split()
    model_at = header.index("gpu_model") if "gpu_model" in header else None
    counts: dict[str, dict[str, int]] = {}
    host = ""
    for line in lines[1:]:
        words = line.split()
        if len(words) == len(header):
            host = words[0]
        elif len(words) == len(header) - 1 and host:
            words = [host] + words
        else:
            continue
        model = words[model_at].lower() if model_at is not None else ""
        models = counts.setdefault(host, {})
        models[model] = models.get(model, 0) + 1
    return {h: ",".join(f"gpu:{m}:{n}" if m else f"gpu:{n}" for m, n in sorted(models.items()))
            for h, models in counts.items()}


# bhosts' status, as node_records' state words. A host that takes no new job because it
# is full, exclusive or past its load threshold is ALLOCATED; one an administrator, a
# lock, a run window or a dead daemon keeps out is out of service.
_BUSY = {"closed_full", "closed_excl", "closed_cu_excl", "closed_busy"}
_DOWN = {"unavail", "unreach", "closed_lim", "closed_ego", "closed_rc", "closed_inactive"}


def host_state(status: str, max_slots: int | None, njobs: int) -> str:
    """The node state of a bhosts row: IDLE, MIXED, ALLOCATED, DRAIN or DOWN."""
    word = (status or "").lower()
    if word == "ok":
        if not njobs:
            return "IDLE"
        return "ALLOCATED" if max_slots and njobs >= max_slots else "MIXED"
    if word in _BUSY:
        return "ALLOCATED"
    if word in _DOWN:
        return "DOWN"
    return "DRAIN"


def parse_bhosts(stdout: str) -> dict[str, dict]:
    """``bhosts -w`` as ``{host: {status, max, njobs}}``."""
    out = {}
    for row in _table(stdout):
        out[row["HOST_NAME"]] = {"status": row.get("STATUS", ""),
                                 "max": as_int(row.get("MAX", "")),
                                 "njobs": as_int(row.get("NJOBS", "")) or 0}
    return out


def nodes(lshosts: dict[str, dict], bhosts: dict[str, dict], gpus: dict[str, str],
          queues: dict[str, dict], groups: dict[str, list[str]]) -> list[dict]:
    """The batch hosts as node records, each with the queues that take it."""
    names = [h for h in bhosts if h in lshosts]
    by_queue = {q: set(queue_hosts(info.get("hosts"), names, groups))
                for q, info in queues.items()}
    out = []
    for name in names:
        facts, load = lshosts[name], bhosts[name]
        cpus = facts["cpus"] or load["max"]
        state = host_state(load["status"], load["max"], load["njobs"])
        allocated = cpus if state == "ALLOCATED" and cpus else min(load["njobs"], cpus or load["njobs"])
        gres = gpus.get(name, "")
        out.append({
            "node": name, "arch": facts["arch"], "state": state, "status": load["status"],
            "partitions": [q for q in queues if name in by_queue[q]],
            "cpus": cpus, "cpus_allocated": allocated,
            "cpus_free": (cpus - allocated) if cpus is not None else None,
            "cpu_load": "", "sockets": facts["sockets"],
            "cores_per_socket": facts["cores_per_socket"],
            "threads_per_core": facts["threads_per_core"],
            "mem_mb": facts["mem_mb"], "mem_free_mb": None, "mem_alloc_mb": None,
            "gres": gres, "gpus": gpu_count(gres), "gpus_allocated": None,
            "features": facts["features"], "model": facts["model"],
        })
    return out


# ── Groups ────────────────────────────────────────────────────────────────────

def parse_groups(stdout: str) -> dict[str, list[str]]:
    """``bmgroup -w`` or ``bugroup -w`` as ``{group: members}``; a member group keeps its ``/``."""
    out: dict[str, list[str]] = {}
    for line in (stdout or "").splitlines()[1:]:
        words = line.split()
        if words:
            out[words[0].rstrip("/")] = [w.strip("()") for w in words[1:] if w.strip("()")]
    return out


def _expand(tokens: list[str], groups: dict[str, list[str]], everyone: list[str],
            seen: frozenset = frozenset()) -> set[str] | None:
    """The names *tokens* stand for, groups expanded and ``~name`` taken out; None when
    a group is not known (so the set cannot be told)."""
    kept: set[str] = set()
    dropped: set[str] = set()
    unknown = False
    for token in tokens:
        out = token.startswith("~")
        word = re.sub(r"\+\d+$", "", token.lstrip("~"))
        name = word.rstrip("/")
        if name in ("all", "others", "allremote"):
            members: set[str] | None = set(everyone)
        elif name in groups and name not in seen:
            members = _expand(groups[name], groups, everyone, seen | {name})
        elif word.endswith("/"):
            members = None
        else:
            members = {name}
        if members is None:
            unknown = True
            continue
        (dropped if out else kept).update(members)
    if unknown and not kept:
        return None
    return kept - dropped


def queue_hosts(tokens: list[str] | None, hosts: list[str],
                groups: dict[str, list[str]]) -> list[str]:
    """The hosts a queue's HOSTS take, of *hosts*; every one when it names none or ``all``."""
    if not tokens or tokens == ["none"]:
        return list(hosts) if not tokens else []
    found = _expand(tokens, groups, hosts)
    return list(hosts) if found is None else [h for h in hosts if h in found]


def open_to(tokens: list[str] | None, user: str, groups: dict[str, list[str]] | None) -> bool | None:
    """Whether a queue's USERS take *user*: None when it cannot be told (a group unread)."""
    if not tokens or "all" in tokens:
        return True
    if user in tokens:
        return True
    if groups is None:
        return None if any(t.endswith("/") for t in tokens) else False
    found = _expand(tokens, groups, [user])
    return None if found is None else user in found


# ── Queues ────────────────────────────────────────────────────────────────────

def _limit_minutes(text: str) -> float | None:
    m = re.search(r"([\d.]+)\s*min", text or "")
    return float(m.group(1)) if m else None


def parse_bqueues_long(stdout: str) -> dict[str, dict]:
    """``bqueues -l`` as ``{queue: {status, priority, run_limit_min, users, hosts}}``,
    in the site's order. ``users`` and ``hosts`` are the words of those lines (None
    when absent: no restriction)."""
    out: dict[str, dict] = {}
    current: dict | None = None
    lines = (stdout or "").splitlines()
    for i, line in enumerate(lines):
        words = line.split()
        if line.startswith("QUEUE:"):
            current = out.setdefault(line.split(":", 1)[1].strip(), {
                "status": "", "priority": None, "run_limit_min": None,
                "users": None, "hosts": None})
            continue
        if current is None or not words:
            continue
        nxt = lines[i + 1].split() if i + 1 < len(lines) else []
        if "STATUS" in words and "PRIO" in words and len(nxt) == len(words):
            row = dict(zip(words, nxt))
            current["status"] = row.get("STATUS", "")
            current["priority"] = as_int(row.get("PRIO", ""))
        elif "RUNLIMIT" in words and all(w.isupper() or "/" in w for w in words):
            values = re.findall(r"[\d.]+\s*min", lines[i + 1] if i + 1 < len(lines) else "")
            index = words.index("RUNLIMIT")
            if index < len(values):
                current["run_limit_min"] = _limit_minutes(values[index])
        elif words[0] == "USERS:":
            current["users"] = words[1:]
        elif words[0] == "HOSTS:":
            current["hosts"] = words[1:]
    return out


def _clock(minutes: float | None) -> str:
    """Minutes as Slurm's ``D-HH:MM:SS``; None as ``UNLIMITED``."""
    if minutes is None:
        return "UNLIMITED"
    total = int(round(minutes * 60))
    days, rest = divmod(total, 86400)
    clock = f"{rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
    return f"{days}-{clock}" if days else clock


def _per_node(values: list[int]) -> str:
    """One value when every node has it, else the smallest with a ``+`` (sinfo's way)."""
    known = sorted(v for v in values if v)
    if not known:
        return ""
    return str(known[0]) if known[0] == known[-1] else f"{known[0]}+"


def partition_rows(queues: dict[str, dict], node_list: list[dict]) -> list[dict]:
    """The queues as partition rows (``partition``, ``availability``, ``time_limit``,
    ``nodes``, ``cpus_per_node``, ``mem_mb_per_node``), plus LSF's ``status`` and
    ``priority``. A closed queue is ``closed``: it takes no submission."""
    rows = []
    for name, info in queues.items():
        members = [n for n in node_list if name in n["partitions"]]
        status = info.get("status") or ""
        rows.append({
            "partition": name,
            "availability": "closed" if status.lower().startswith("closed") else "up",
            "time_limit": _clock(info.get("run_limit_min")),
            "nodes": str(len(members)),
            "cpus_per_node": _per_node([n["cpus"] for n in members]),
            "mem_mb_per_node": _per_node([n["mem_mb"] for n in members]),
            "status": status, "priority": info.get("priority"),
        })
    return rows


# ── Jobs ──────────────────────────────────────────────────────────────────────

# The waiting and running jobs of every user, per queue. A job behind a dependency, or
# suspended while pending, is held rather than in line.
LOAD_FIELDS = "queue stat nreq_slot dependency"
_LOAD_COLUMNS = ["queue", "state", "slots", "dependency"]


def parse_bjobs_load(stdout: str) -> dict[str, dict]:
    """``{queue: {running, waiting, waiting_cpus, waiting_gpus, held}}``, as
    ``slurm_nodes.parse_squeue_load``; the GPUs a pending job asks are not listed by
    bjobs in every version, so ``waiting_gpus`` stays 0."""
    out: dict[str, dict] = {}
    for r in parse_pipe_table(stdout, _LOAD_COLUMNS):
        q = out.setdefault(r["queue"], {"running": 0, "waiting": 0, "waiting_cpus": 0,
                                        "waiting_gpus": 0, "held": 0})
        state = r["state"].upper()
        if state in ("RUN", "USUSP", "SSUSP"):
            q["running"] += 1
        elif state == "PSUSP" or (state == "PEND" and r["dependency"] not in ("", "-")):
            q["held"] += 1
        elif state == "PEND":
            q["waiting"] += 1
            q["waiting_cpus"] += as_int(r["slots"]) or 1
    return out


# What cluster_queue lists, in bjobs' fields; the name last, since it is the one free text.
JOB_FIELDS = "jobid jobindex user stat run_time runtimelimit nexec_host exec_host pend_reason job_name"
_JOB_COLUMNS = ["jobid", "jobindex", "user", "state", "elapsed", "time_limit", "nodes",
                "exec_host", "pend_reason", "name"]

# The state words a caller may filter on, Slurm's or LSF's, as LSF's.
_STATE_WORDS = {
    "R": {"RUN"}, "RUNNING": {"RUN"}, "RUN": {"RUN"},
    "PD": {"PEND"}, "PENDING": {"PEND"}, "PEND": {"PEND"},
    "S": {"USUSP", "SSUSP", "PSUSP"}, "SUSPENDED": {"USUSP", "SSUSP", "PSUSP"},
    "USUSP": {"USUSP"}, "SSUSP": {"SSUSP"}, "PSUSP": {"PSUSP"},
    "CD": {"DONE"}, "COMPLETED": {"DONE"}, "DONE": {"DONE"},
    "F": {"EXIT"}, "FAILED": {"EXIT"}, "CA": {"EXIT"}, "CANCELLED": {"EXIT"},
    "EXIT": {"EXIT"}, "UNKWN": {"UNKWN"}, "ZOMBI": {"ZOMBI"},
}


def state_filter(states: str) -> set[str] | None:
    """The LSF words a ``states`` argument (``R,PD`` or ``RUN,PEND``) asks for; None for all."""
    words = [w.strip().upper() for w in (states or "").split(",") if w.strip()]
    if not words:
        return None
    return set().union(*(_STATE_WORDS.get(w, {w}) for w in words))


def parse_bjobs_rows(stdout: str, wanted: set[str] | None = None) -> list[dict]:
    """bjobs' :data:`JOB_FIELDS` as cluster_queue's rows (``job_id``, ``user``, ``state``,
    ``elapsed``, ``time_limit``, ``nodes``, ``reason_or_node``, ``name``); an array
    element's id is ``1234[5]``."""
    rows = []
    for r in parse_pipe_table(stdout, _JOB_COLUMNS):
        state = r["state"].upper()
        if wanted is not None and state not in wanted:
            continue
        index = r["jobindex"]
        job_id = f"{r['jobid']}[{index}]" if index not in ("", "-", "0") else r["jobid"]
        where = r["exec_host"] if state not in ("PEND", "PSUSP") else r["pend_reason"]
        rows.append({"job_id": job_id, "user": r["user"], "state": state,
                     "elapsed": r["elapsed"], "time_limit": r["time_limit"],
                     "nodes": r["nodes"], "reason_or_node": where, "name": r["name"]})
    return rows
