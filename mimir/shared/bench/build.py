"""Building the code before a trial measures it: ``[build]``'s command run as argv, never
a shell line, from its directory as spelled, its output appended to the trial's
``build.log``. Incrementality is the project's own build system's.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time

from . import proc_run

# A build is incremental, so a generous bound costs a wedged build noticed later, not
# work redone; past this, a wedged build would hold the whole measurement.
MAX_TIMEOUT_S = 6 * 3600.0

# Tokens that only mean anything to a shell: given to execvp(), ``make`` would get a
# literal "&&" and fail later on a missing target, so they are refused up front.
_SHELL_METACHARS = ("&&", "||", ";", "|", "<", ">", "`", "$(", "&")

SHELL_HINT = "build.cmd runs as argv, not through a shell: name a wrapper script for a sequence."

# The variables that decide whether a build is incremental, recorded in the log whatever
# their origin: a ccache miss and a swapped compiler both read as "it rebuilt everything".
_ENV_OF_INTEREST = ("CC", "CXX", "FC", "F77", "CCACHE_DIR", "CMAKE_PREFIX_PATH", "HOME")


def log_path(trial_dir: str) -> str:
    return os.path.join(trial_dir, "build.log")


def check_cmd(cmd: str) -> str | None:
    """Why *cmd* cannot be run as argv, or None when it can."""
    for meta in _SHELL_METACHARS:
        if meta in cmd:
            return f"holds the shell operator {meta!r}. {SHELL_HINT}"
    try:
        argv = shlex.split(cmd)
    except ValueError as exc:
        return f"cannot be parsed ({exc}). {SHELL_HINT}"
    return None if argv else "is empty"


def resolve_cwd(raw: str, root: str) -> tuple[str, str | None]:
    """``(cwd, error)``: the build directory against *root* as spelled, symlinks intact:
    CMake compares against the logical path it was configured with."""
    if not raw or raw == ".":
        return root, None
    path = os.path.normpath(os.path.abspath(raw if os.path.isabs(raw) else os.path.join(root, raw)))
    if not os.path.isdir(path):
        return root, f"build.cwd is not a directory: {raw}"
    return path, None


def _toolchain_facts(env) -> dict:
    """The effective toolchain variables and whether ``ccache`` resolves on the build's PATH."""
    facts = {k: env[k] for k in _ENV_OF_INTEREST if env.get(k)}
    facts["ccache"] = shutil.which("ccache", path=env.get("PATH"))
    return facts


def _env_log_lines(declared: dict, toolchain: dict) -> str:
    """The environment header of a build log entry; empty when there is nothing to say."""
    lines = []
    if declared:
        lines.append("    env (pinned by [build] env): "
                     + " ".join(f"{k}={v}" for k, v in sorted(declared.items())))
    named = " ".join(f"{k}={v}" for k, v in sorted(toolchain.items())
                     if k != "ccache" and v)
    if named:
        lines.append(f"    toolchain: {named}")
    lines.append("    ccache: " + (toolchain.get("ccache")
                                   or "not on PATH (every build recompiles in full)"))
    return "\n".join(lines) + "\n"


def run(root: str, cmd: str, trial_dir: str, *, cwd: str = "", env: dict[str, str] | None = None,
        timeout_s: float = MAX_TIMEOUT_S, name: str = "") -> dict:
    """Run the build from *root*, appending its output to ``build.log`` in *trial_dir*. Never
    raises: ``status`` is ok, failed, timeout, invalid or launch_error, with ``duration_s``."""
    declared = dict(env or {})
    bad = check_cmd(cmd)
    where, cwd_err = resolve_cwd(cwd, root)
    if bad or cwd_err:
        return {"status": "invalid", "cmd": cmd, "error": cwd_err or f"build.cmd {bad}", "duration_s": 0.0}
    argv = shlex.split(cmd)
    log = log_path(trial_dir)
    started = time.monotonic()
    # PWD carries the declared spelling (the child's getcwd() comes back resolved).
    full = {**os.environ, "PWD": where, **declared}
    toolchain = _toolchain_facts(full)
    rec: dict = {"status": "ok", "cmd": cmd, "argv": argv, "cwd": where, "log": log,
                 "env_declared": declared, "toolchain": toolchain}
    try:
        with open(log, "a") as fh:
            fh.write(f"\n=== build {name or '?'}: {cmd} (cwd={where}) ===\n")
            fh.write(_env_log_lines(declared, toolchain))
            fh.flush()
            proc = proc_run.run(argv, cwd=where, stdout=fh, stderr=subprocess.STDOUT,
                                timeout=min(timeout_s, MAX_TIMEOUT_S), env=full)
    except subprocess.TimeoutExpired:
        rec.update(status="timeout", returncode=None, error=f"build timed out after {min(timeout_s, MAX_TIMEOUT_S):.0f}s")
    except OSError as exc:
        rec.update(status="launch_error", returncode=None, error=f"could not launch build: {exc}")
    else:
        rec["returncode"] = proc.returncode
        if proc.returncode != 0:
            rec.update(status="failed", error=f"build exited {proc.returncode}")
    rec["duration_s"] = round(time.monotonic() - started, 2)
    return rec
