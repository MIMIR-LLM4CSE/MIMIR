"""Whose GPU a run uses, by the runtimes it loads, and the GPU memory in use now, in MB:
per process for NVIDIA (``nvidia-smi``), for the whole device for AMD (``rocm-smi``)."""
from __future__ import annotations

import json
import re
import subprocess
from collections import defaultdict
from functools import lru_cache

_NVIDIA = {"cuda", "cudart", "nvrtc", "cudadevice", "acccuda"}
_AMD = {"amdhip64", "hiprtc", "hsa-runtime64"}
# The runtimes of OpenACC and OpenMP offload: the code may run on a GPU, and the devices of
# the machine say whose.
_OFFLOAD = re.compile(r"accdevice|omptarget|gomp-plugin-(nvptx|gcn)")


def vendor_of(runtimes: set[str] | list[str]) -> str:
    """"nvidia" or "amd" for a run that mapped these runtimes (``proc_run``), else ""."""
    found = set(runtimes)
    if found & _NVIDIA:
        return "nvidia"
    if found & _AMD:
        return "amd"
    return device_vendor() if any(_OFFLOAD.match(r) for r in found) else ""


@lru_cache(maxsize=1)
def device_vendor() -> str:
    """The vendor of the GPUs this machine shows, "" without one."""
    for vendor, cmd, sign in (("nvidia", ["nvidia-smi", "-L"], "GPU "), ("amd", ["rocm-smi", "--showid"], "GPU[")):
        try:
            if sign in subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout:
                return vendor
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def number(text: str) -> float:
    """A number as a tool's CSV writes it: thousands separated by commas, empty for none."""
    return float((text or "0").replace(",", "").strip() or 0)


def sample_device(vendor: str) -> dict[str, float] | None:
    """GPU memory in use now, in MB: per process for NVIDIA, per device for AMD."""
    try:
        if vendor == "nvidia":
            out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                                  "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout
            used: defaultdict[str, float] = defaultdict(float)
            for line in out.splitlines():
                pid, _, mb = line.partition(",")
                if mb.strip().replace(".", "", 1).isdigit():
                    used[pid.strip()] += float(mb)
            return dict(used)
        out = subprocess.run(["rocm-smi", "--showmeminfo", "vram", "--json"],
                             capture_output=True, text=True, timeout=5).stdout
        cards = json.loads(out or "{}")
        return {"device": sum(number(c.get("VRAM Total Used Memory (B)", "0")) for c in cards.values()
                              if isinstance(c, dict)) / 2**20}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
