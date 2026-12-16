"""Building blocks of the batch scripts MIMIR submits.

Shared because the hpc tools (commands and node probes) and the bench's trials on a
scheduler request resources, and the request must not drift between them: a flag one
learns (a node constraint, ``--exclusive`` for a clean timing) is a flag both need.
"""

import os
import re
import shlex
import sys

from ..launcher import PACKAGE_PARENT
from .module_env import MODULE_INIT

# A Slurm feature expression (`skylake&ib`, `[a100|h100]`, `gpu*2`), an LSF select
# (`ncpus>=144&&ngpus>0`) and a hostlist (`n[01-04],gpu7`). Both land in a header line,
# so anything outside these sets — whitespace, quotes, `$` — is refused rather than escaped.
_CONSTRAINT_RE = re.compile(r"[A-Za-z0-9_.&|,!*()\[\]:=<>-]+")
_NODELIST_RE = re.compile(r"[A-Za-z0-9_.,\[\]-]+")


# Slurm's time forms, which the LSF header converts: MM, MM:SS, HH:MM:SS, D-HH, D-HH:MM,
# D-HH:MM:SS. A memory size carries its unit.
_WALL_TIME_RE = re.compile(r"\d+(-\d{1,2}(:\d{2}(:\d{2})?)?|(:\d{2}){0,2})")
_MEM_RE = re.compile(r"\d+[KMGTP]")


def validate_time(value: str) -> bool:
    return isinstance(value, str) and bool(_WALL_TIME_RE.fullmatch(value))


def validate_mem(value: str) -> bool:
    return isinstance(value, str) and bool(_MEM_RE.fullmatch(value.upper()))


def validate_target(constraint: str = "", nodelist: str = "",
                    nodes: int | None = None, ntasks: int | None = None) -> str | None:
    """An error message for a bad node-targeting argument, or None."""
    if constraint and not _CONSTRAINT_RE.fullmatch(constraint):
        return ("Invalid constraint. Write it without spaces or quotes: a Slurm feature expression "
                "such as 'skylake' or 'a100|h100', or for LSF what goes inside select[], such as "
                "'ncpus>=144&&ngpus>0'.")
    if nodelist and not _NODELIST_RE.fullmatch(nodelist):
        return "Invalid nodelist. Use a Slurm hostlist such as 'n012' or 'n[01-04]'."
    for name, value in (("nodes", nodes), ("ntasks", ntasks)):
        if value is not None and (not isinstance(value, int) or value < 1):
            return f"{name} must be a positive integer."
    return None


def sbatch_header(
    *,
    job_name: str,
    partition: str,
    cpus_per_task: int,
    wall_time: str,
    log_file: str,
    work_dir: str = "",
    mem: str = "",
    gpus: int = 0,
    account: str = "",
    nodes: int | None = None,
    ntasks: int | None = None,
    constraint: str = "",
    nodelist: str = "",
    exclusive: bool = False,
    comment: str = "",
    dependency: str = "",
    kill_on_invalid_dep: bool = False,
) -> list[str]:
    """The ``#!/bin/bash`` and ``#SBATCH`` lines of a job script; empty options are omitted.

    The log goes to *work_dir*, the one directory mounted on the node for sure.
    ``kill_on_invalid_dep`` keeps a job behind an impossible dependency from pending for
    ever. A line break in a value (it would start the script's commands) raises ValueError.
    """
    for name, value in (("job_name", job_name), ("partition", partition),
                        ("wall_time", wall_time), ("mem", mem), ("account", account),
                        ("dependency", dependency), ("comment", comment),
                        ("work_dir", work_dir), ("log_file", log_file)):
        if isinstance(value, str) and ("\n" in value or "\r" in value):
            raise ValueError(f"{name} cannot hold a line break.")
    lines = [
        "#!/bin/bash",
        f"#SBATCH --job-name={job_name}",
        f"#SBATCH --partition={partition}",
    ]
    if nodes is not None:
        lines.append(f"#SBATCH --nodes={nodes}")
    if ntasks is not None:
        lines.append(f"#SBATCH --ntasks={ntasks}")
    lines += [
        f"#SBATCH --cpus-per-task={cpus_per_task}",
        f"#SBATCH --time={wall_time}",
    ]
    if mem:
        lines.append(f"#SBATCH --mem={mem}")
    if work_dir:
        lines.append(f"#SBATCH --chdir={shlex.quote(work_dir)}")
    lines += [
        f"#SBATCH --output={shlex.quote(log_file)}",
        f"#SBATCH --error={shlex.quote(log_file)}",
    ]
    if gpus > 0:
        lines.append(f"#SBATCH --gres=gpu:{gpus}")
    if account:
        lines.append(f"#SBATCH --account={account}")
    if constraint:
        lines.append(f"#SBATCH --constraint={constraint}")
    if nodelist:
        lines.append(f"#SBATCH --nodelist={nodelist}")
    if exclusive:
        lines.append("#SBATCH --exclusive")
    if comment:
        lines.append(f"#SBATCH --comment={shlex.quote(comment)}")
    if dependency:
        lines.append(f"#SBATCH --dependency={dependency}")
        if kill_on_invalid_dep:
            lines.append("#SBATCH --kill-on-invalid-dep=yes")
    return lines


# The environment modules that provide a Python, by the names sites give them.
_PYTHON_MODULES = "python|anaconda|miniconda|miniforge|mambaforge|conda|intelpython"
# How many of them a job tries before it reports: each costs a module load.
_MODULES_TRIED = 12

# Run by every candidate: says its version, exits 0 when it fits.
# Python 2 must read it too, to say that it is too old.
_PROBE = """import sys
v = sys.version_info
old = v < (3, 10)
sys.stdout.write("%d.%d%s" % (v[0], v[1], " (needs >= 3.10)" if old else ""))
sys.exit(1 if old else 0)
"""

_FUNCTIONS = r"""_MIMIR_PY=""; _MIMIR_PY_TRIED=""; _mimir_mods=""; _mimir_seen=""
_mimir_note() { _MIMIR_PY_TRIED="$_MIMIR_PY_TRIED
  $1"; }
_mimir_fits() {
  local _p _o
  _p=$(command -v "$2" 2>/dev/null) || { [ -z "$3" ] || _mimir_note "$1: not found"; return 1; }
  case "$_mimir_seen" in *"|$_p|"*) return 1 ;; esac
  _mimir_seen="$_mimir_seen|$_p|"
  _o=$("$_p" -c "$_mimir_probe" 2>/dev/null) && { _MIMIR_PY=$_p; return 0; }
  if [ "$1" = "$_p" ]; then _mimir_note "$_p: ${_o:-does not start}"
  else _mimir_note "$1 ($_p): ${_o:-does not start}"; fi
  return 1
}
_mimir_module() {
  local _o
  _o=$( module load $1 >/dev/null 2>&1 || { echo "does not load"; exit 1; }
        for _n in python3 python; do
          _p=$(command -v $_n 2>/dev/null) || continue
          _v=$("$_p" -c "$_mimir_probe" 2>/dev/null) && { echo "=$_p"; exit 0; }
          echo "$_p: ${_v:-does not start}"; exit 1
        done
        echo "no python in it"; exit 1 )
  case "$_o" in
    =*) module load $1 >/dev/null 2>&1 && _MIMIR_PY=${_o#=} && _mimir_mods=$1 && return 0 ;;
  esac
  _mimir_note "module $1: $_o"; return 1
}
"""


def node_python_lines() -> list[str]:
    """Shell lines setting ``$_MIMIR_PY`` to a Python >= 3.10 on the node: MIMIR's launcher,
    its portable venv, this interpreter, the versioned names on PATH, then the site's
    modules that provide one. ``$_MIMIR_PY_TRIED`` keeps why the others did not fit."""
    launcher = '"${MIMIR_STATE_HOME:-$HOME/.mimir}/bin/python"'
    portable = (shlex.quote(os.path.join(PACKAGE_PARENT, ".venv-")) +
                "\"$(uname -s | tr '[:upper:]' '[:lower:]')-$(uname -m)\"/bin/python")
    return [
        f"_mimir_probe={shlex.quote(_PROBE)}", *_FUNCTIONS.splitlines(),
        f'for _c in {launcher} {portable} {shlex.quote(sys.executable)} '
        "python3.14 python3.13 python3.12 python3.11 python3.10 python3; do",
        '  _mimir_fits "$_c" "$_c" && break',
        "done",
        'if [ -z "$_MIMIR_PY" ]; then',
        *MODULE_INIT.splitlines(),
        "fi",
        'if [ -z "$_MIMIR_PY" ] && type module >/dev/null 2>&1; then',
        "  for _m in $(module -t avail 2>&1 | sed -e 's/([^)]*)//g' -e 's/[[:space:]]*$//' "
        f"| grep -iE '^({_PYTHON_MODULES})[0-9]*(/[^/]+)?$' "
        f"| {{ sort -rV 2>/dev/null || sort -r; }} | head -n {_MODULES_TRIED}); do",
        '    _mimir_module "$_m" && break',
        "  done",
        "fi",
        '[ -z "$_MIMIR_PY" ] || echo "[mimir] Python on this node: $_MIMIR_PY'
        '${_mimir_mods:+ (module load $_mimir_mods)}" >&2',
    ]
