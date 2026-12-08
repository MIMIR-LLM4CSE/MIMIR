"""What a session measures with, beside the code it measures: the harness, the suite's cases,
how each proxy is built and run, the references it is compared to. The baseline pins it, and
a run with another one is refused before it is spent (``changed``): a gain must come from the
code, never from a measurement that moved under it.
"""

from __future__ import annotations

import hashlib
import json
import os

from .store import Store

# The registration's fields that decide what a run executes and how its output is read.
RUN_FIELDS = ("executable_path", "run_cmd_template", "param_file_format", "param_file_path",
              "param_file_template", "output_format", "conserved_metric",
              "build_cmd", "build_cwd", "build_env")

# What each part of the fingerprint is, in the words a refusal uses.
PARTS = {
    "harness": "the harness",
    "suite": "the suite's cases",
    "proxies": "how the proxy is built or run (its registration)",
    "references": "the sealed references",
}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _file(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:16]
    except OSError:
        return ""


def fingerprint(st: Store, cfg: dict) -> dict[str, str]:
    """The session's measurement as it stands, one digest per part of ``PARTS``."""
    cases = (st.load_suite(cfg.get("benchmark_name", "")) or {}).get("cases") or []
    reg = st.load_registry() or {}
    proxies = sorted({c.get("proxy_name") or cfg.get("proxy_name", "") for c in cases}
                     | {cfg.get("proxy_name", "")})
    runs = {}
    for name in proxies:
        entry = reg.get(name) or {}
        runs[name] = {k: entry.get(k) for k in RUN_FIELDS}
        runs[name]["param_file"] = _file(entry.get("param_file_path") or "")
    references = sorted({c["reference_name"] for c in cases if c.get("reference_name")})
    return {
        "harness": _file(os.path.abspath(cfg.get("proxy_source_path") or "")),
        "suite": _digest(cases),
        "proxies": _digest({"registry": runs, "python": cfg.get("python_executable") or ""}),
        "references": _digest({r: [st.load_ref_config(r), st.load_ref_metrics(r)] for r in references}),
    }


def changed(pinned: dict, now: dict) -> list[str]:
    """The parts of the measurement that differ from the pinned one, in ``PARTS``' words."""
    return [said for part, said in PARTS.items() if pinned.get(part) != now.get(part)]
