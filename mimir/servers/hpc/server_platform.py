"""MCP Platform Server: what this host is (CPU, memory, GPU, scheduler, modules, toolchains,
Python environments). Facts only, probed on demand.

The probes are ``host_probe``; the module tree's searchable index is ``module_catalogue``,
kept under ``<STATE_DIR>/platform/modules/``.
"""

import json
import os
import platform
import socket
import sys
import threading
import time

from mcp.server.fastmcp import FastMCP

from ...shared import state
from ...shared.capabilities import tool_caps, CACHEABLE, ENV_DISCOVERY
from ...shared.clock import utc_stamp
from ...shared.cluster.cpu_facts import execution_context, local_os, machine_signature
from ...shared.responses import ok
from . import host_probe, module_catalogue


mcp = FastMCP(
    "PlatformServer",
    debug=False,
    log_level="ERROR",
)


def _build_profile() -> dict:
    workspace_root = os.getcwd()
    cpu, gpu = host_probe.collect_cpu(), host_probe.collect_gpu()
    return {
        "timestamp": utc_stamp(),
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "execution_context": execution_context(has_slurm=host_probe.cmd_exists("sinfo"),
                                               has_lsf=host_probe.cmd_exists("bjobs")),
        "machine_signature": machine_signature(
            cpu.get("arch", ""), cpu, [d.get("name", "") for d in gpu.get("devices", [])]),
        "os": local_os(),
        "cpu": cpu,
        "march": host_probe.collect_march(),
        "digest": host_probe.build_digest(),
        "memory": host_probe.collect_memory(),
        "gpu": gpu,
        "scheduler": host_probe.collect_scheduler(),
        "modules": module_catalogue.collect_modules(),
        "toolchains": host_probe.collect_toolchains(),
        "conda_envs": host_probe.collect_conda_envs(),
        "virtualenvs": host_probe.collect_virtualenvs(workspace_root),
    }


@mcp.tool(**tool_caps(kind="modules", caps=[ENV_DISCOVERY]))
def platform_probe() -> dict:
    """Collect and return a fresh profile of THIS host — the machine MIMIR runs on.

    Every fact is probed on demand, so none of it can be stale. It reads the module
    catalogue's summary if one already exists but never builds it — use
    platform_search to search the modules themselves.

    `execution_context` says what this host is to the scheduler, Slurm or LSF
    (`scheduler`): `none` (no scheduler — this host is the only machine), `login` (a
    login node: the compute nodes are other machines, described by the HPC
    node-profile tool, not by this one), or `in_allocation` (this host is an allocated compute node, so this profile is that
    node's). `march` is the name `-march=native` resolves to here; pass that name, not
    `native`, when building on one machine for another.
    """
    started = time.perf_counter()
    profile = _build_profile()
    elapsed = time.perf_counter() - started
    return ok({"profile": profile, "elapsed_s": round(elapsed, 3)})


@mcp.tool(**tool_caps(kind="modules", caps=[ENV_DISCOVERY]))
def platform_get_profile() -> dict:
    """Return a fresh profile of THIS host, with its scheduler's partitions read live.

    On a login node this describes the login node, not the compute nodes jobs run on;
    see `execution_context` in the result.

    Built on demand for the current host, so it is always correct rather than
    remembered. Like platform_probe, it reports the module catalogue's summary
    without building it.
    """
    return ok({"profile": _build_profile(), "partitions": host_probe.collect_partitions()})


@mcp.tool(**tool_caps(kind="modules",
    caps=[ENV_DISCOVERY, CACHEABLE],
    label="Searching modules: {query}",
))
def platform_search(query: str, limit: int = 10, refresh: bool = False) -> dict:
    """Search this host's environment-module catalogue by name or by what a module does.

    A site's module tree is hundreds to thousands of entries — far more than fits in a
    context window — so it is indexed once and searched here instead of listed. Ask by
    name ("cuda", "openmpi") or by capability ("parallel hdf5", "fortran compiler with
    openmp"). Every hit carries `load`: the exact string to pass to `module load`.

    The index is built on first use. Only the name-level pass is built while you wait
    (a second or two); descriptions are filled in behind you, so a result carrying
    `catalogue.enriching: true` means an empty description is *not yet known* rather
    than absent. It is then reused until the module tree itself changes.

    Hosts with no module system return an empty result, not an error.

    Args:
        query: A module name, or a description of what you need it to do.
        limit: Maximum hits to return (1-50).
        refresh: Force a rebuild of the index. Only when the user explicitly asks —
            the index invalidates itself when the module tree changes.
    """
    if not isinstance(query, str) or not query.strip():
        return ok({"query": query, "modules": [], "count": 0,
                   "note": "Give a module name or a description of what you need."})
    limit = 10 if not isinstance(limit, int) or limit <= 0 else min(limit, 50)

    catalogue = module_catalogue.ensure_catalogue(refresh=bool(refresh))
    flavour = catalogue.get("flavour", "none")
    if flavour == "none":
        return ok({
            "query": query, "module_system": "none", "modules": [], "count": 0,
            "note": "No Lmod or Tcl Environment Modules on this host, so there is no "
                    "module catalogue to search. Software here is whatever is on PATH "
                    "or in a Python environment.",
        })

    modules = module_catalogue.rank_modules(catalogue.get("modules", []), query, limit)
    payload = {
        "query": query,
        "module_system": flavour,
        # Named "modules", not "results": a payload carrying "results" is read as the
        # end of workspace discovery by the client's workflow observer, and finding a
        # module says nothing about having explored the repository.
        "modules": modules,
        "count": len(modules),
        "total_indexed": catalogue.get("count", 0),
        "catalogue": {
            "tier": catalogue.get("tier", ""),
            "partial": catalogue.get("partial", False),
            "built_at": catalogue.get("built_at", ""),
            "enriching": not catalogue.get("enrich_done", False),
        },
    }
    if modules:
        # note, not hint: `hint` is reserved and responses.ok() strips it from a
        # success payload, so this line never reached the model.
        payload["note"] = "Load one with: module load <load>"
    return ok(payload)


@mcp.tool(**tool_caps(kind="modules", caps=[ENV_DISCOVERY, CACHEABLE]))
def platform_catalogue_status() -> dict:
    """Report the module catalogue's state without building or refreshing it.

    Says which host it describes, which module system, how many entries, how detailed
    they are, and whether enrichment is still running.
    """
    flavour = module_catalogue.module_flavour()
    catalogue = module_catalogue.load_catalogue()
    if catalogue is None:
        return ok({
            "module_system": flavour, "indexed": False,
            "path": module_catalogue.CATALOGUE_FILE,
            "digest": host_probe.build_digest(),
            "note": ("No module system on this host." if flavour == "none"
                     else "Not indexed yet; the first platform_search builds it."),
        })
    fresh = flavour != "none" and catalogue.get("signal") == module_catalogue.catalogue_signal(flavour)
    return ok({
        "module_system": flavour,
        "indexed": True,
        "path": module_catalogue.CATALOGUE_FILE,
        "hostname": catalogue.get("hostname", ""),
        "count": catalogue.get("count", 0),
        "tier": catalogue.get("tier", ""),
        "partial": catalogue.get("partial", False),
        "enriching": module_catalogue.enriching(),
        "built_at": catalogue.get("built_at", ""),
        "signal_fresh": fresh,
        "digest": host_probe.build_digest(),
    })


# A machine's facts do not change during a session, and the panel asks for them every
# time it refreshes. Probed at most this often, per server process.
_PANEL_PROFILE_TTL_SECS = 300
_PANEL_PROFILE: dict = {"at": 0.0, "profile": {}}
_PANEL_LOCK = threading.Lock()


def _build_panel_profile() -> dict:
    """The fields the panel shows. The full profile costs ~15 s (modules, digest, march)."""
    return {
        "timestamp": utc_stamp(),
        "hostname": socket.gethostname(),
        "cpu": host_probe.collect_cpu(),
        "gpu": host_probe.collect_gpu(),
        "memory": host_probe.collect_memory(),
        "scheduler": host_probe.collect_scheduler(),
    }


def _panel_profile(force: bool = False) -> dict:
    now = time.time()
    if (force or not _PANEL_PROFILE["profile"]
            or now - _PANEL_PROFILE["at"] > _PANEL_PROFILE_TTL_SECS):
        try:
            _PANEL_PROFILE["profile"] = _build_panel_profile()
            _PANEL_PROFILE["at"] = now
        except Exception:
            return dict(_PANEL_PROFILE["profile"])
    return dict(_PANEL_PROFILE["profile"])


@state.publish(mcp, "machine", "mimir.machine/1",
               "The host MIMIR runs on: CPU, memory, GPUs and whether a scheduler answers "
               "here. Probed at most every few minutes; refresh=1 probes again.")
def machine_state(args: dict) -> dict:
    """The host MIMIR runs on, as data (``mimir.machine/1``).

    On a cluster this is the login node, the one machine nothing is measured on: a
    landmark, not where work runs (``mimir://cluster`` says that). Probed at most once
    every few minutes (``_panel_profile``); ``refresh`` probes again.
    """
    with _PANEL_LOCK:
        profile = _panel_profile(force=state.flag(args, "refresh"))
    if not profile:
        return {"probed": False}
    cpu = profile.get("cpu") or {}
    gpu = profile.get("gpu") or {}
    scheduler = profile.get("scheduler") or {}

    def count(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return {
        "probed": True,
        "probed_at": profile.get("timestamp") or "",
        "host": profile.get("hostname") or "",
        "cpu": {"model": cpu.get("model") or "", "arch": cpu.get("arch") or "",
                "logical_cpus": count(cpu.get("logical_cpus")),
                "sockets": count(cpu.get("sockets")),
                "cores_per_socket": count(cpu.get("cores_per_socket")),
                "threads_per_core": count(cpu.get("threads_per_core")),
                "simd": sorted(k for k, v in (cpu.get("simd") or {}).items() if v)},
        "memory_gb": (profile.get("memory") or {}).get("total_gb"),
        "gpu": {"present": bool(gpu.get("available")), "vendors": list(gpu.get("vendors") or []),
                "devices": [{k: d.get(k) for k in ("name", "memory", "compute_cap") if d.get(k)}
                            for d in gpu.get("devices") or []]},
        "scheduler": {"here": bool(scheduler.get("available")), "kind": scheduler.get("kind") or ""},
    }


if __name__ == "__main__":
    # --profile-json: print this machine's profile and exit, without serving MCP. A
    # node probe job runs this on a compute node, so the node is described by the
    # very collectors that describe the login node — never by a second, thinner probe.
    if "--profile-json" in sys.argv[1:]:
        json.dump(_build_profile(), sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        mcp.run()
