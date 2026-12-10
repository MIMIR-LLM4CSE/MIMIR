"""Building blocks of the batch scripts MIMIR submits.

Shared because two servers write batch scripts — ``hpc/server_hpc`` for arbitrary
commands and node probes, ``proxy`` for benchmark and optimisation runs — and the
resource request is the part that must not drift between them: a flag one of them
learns (a node constraint, ``--exclusive`` for a clean timing) is a flag both need.
"""

import hashlib
import os
import re
import shlex
import sys

from ..launcher import PACKAGE_PARENT
from .module_env import MODULE_INIT

# A Slurm feature expression (`skylake&ib`, `[a100|h100]`, `gpu*2`) and a hostlist
# (`n[01-04],gpu7`). Both land in a `#SBATCH` line, so anything outside these sets —
# whitespace, quotes, `$` — is refused rather than escaped.
_CONSTRAINT_RE = re.compile(r"[A-Za-z0-9_.&|,!*()\[\]:=-]+")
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
        return "Invalid constraint. Use a Slurm feature expression such as 'skylake' or 'a100|h100'."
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


# A Python module name, dotted or not: what a job may require its interpreter to import.
_MODULE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")

# The line a job prints when no interpreter on its node fits, read back by the status of
# the run (``node_python_report``); the candidates tried follow it, indented.
NODE_PYTHON_MISSING = "[mimir] no Python on this node fits the job"
# EX_CONFIG: the node's configuration, not the work, stopped the job.
NODE_PYTHON_EXIT = 78

# The environment modules that provide a Python, by the names sites give them.
_PYTHON_MODULES = "python|anaconda|miniconda|miniforge|mambaforge|conda|intelpython"
# How many of them a job tries before it reports: each costs a module load.
_MODULES_TRIED = 12

# Run by every candidate: says its version and what it lacks, exits 0 when it fits.
# Python 2 must read it too, to say that it is too old.
_PROBE = """import sys
m = []
for n in {requires!r}:
    try:
        __import__(n)
    except Exception:
        m.append(n)
v = sys.version_info
old = v < (3, 10)
sys.stdout.write("%d.%d%s%s" % (v[0], v[1], " (needs >= 3.10)" if old else "",
                 (" lacks " + ", ".join(m)) if m else ""))
sys.exit(1 if old or m else 0)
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


def check_module_names(names, field: str = "python_requires") -> str | None:
    """Why *names* cannot be what a job imports, or None: a list of module names."""
    if not isinstance(names, list):
        return f"{field} is a list of module names, such as ['numpy', 'scipy.sparse']."
    for name in names:
        if not isinstance(name, str) or not _MODULE_NAME_RE.fullmatch(name):
            return f"{field}: {name!r} is not a module name."
    return None


def check_setup_lines(lines, field: str = "node_setup") -> str | None:
    """Why *lines* cannot run before a job's work, or None: shell lines, one command each,
    none of them a comment (a ``#SBATCH``/``#BSUB`` line would place the job)."""
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        return f"{field} is a list of shell lines, such as ['module load <a python>']."
    for line in lines:
        if any(c in line for c in "\n\r\0"):
            return f"{field}: one command per line, without a line break: {line!r}."
        if line.lstrip().startswith("#"):
            return f"{field}: {line!r} is a comment; a scheduler would read it as a directive."
    return None


def node_python_lines(var: str = "_MIMIR_PY", explicit: str | list[str] = "", *,
                      requires: tuple[str, ...] | list[str] = (),
                      setup: tuple[str, ...] | list[str] = (), cache_dir: str = "") -> list[str]:
    """Shell lines setting ``$var`` to an interpreter on the node that runs what the job
    runs: Python >= 3.10 importing *requires*. ``$_MIMIR_PY_TRIED`` keeps why the others
    did not; ``node_python_refusal`` ends a job left without one. The order and the cache
    are in ``docs/SERVERS_DETAILED.md`` ("Which Python a job runs on the node")."""
    requires = sorted(set(requires))
    probe = _PROBE.format(requires=requires)
    key = hashlib.sha256(" ".join(requires).encode()).hexdigest()[:12]
    launcher = '"${MIMIR_STATE_HOME:-$HOME/.mimir}/bin/python"'
    portable = (shlex.quote(os.path.join(PACKAGE_PARENT, ".venv-")) +
                "\"$(uname -s | tr '[:upper:]' '[:lower:]')-$(uname -m)\"/bin/python")
    lines = [*setup, f"_mimir_probe={shlex.quote(probe)}", *_FUNCTIONS.splitlines()]
    for given in ([explicit] if isinstance(explicit, str) else explicit):
        if given:
            lines.append('[ -n "$_MIMIR_PY" ] || _mimir_fits '
                         f'{shlex.quote("python_executable " + given)} {shlex.quote(given)} report')
    if cache_dir:
        cache = (shlex.quote(cache_dir) + '/"$(uname -s)-$(uname -m)-' + key + '.env"')
        lines += [
            f"_mimir_cache={cache}",
            'if [ -z "$_MIMIR_PY" ] && [ -r "$_mimir_cache" ]; then',
            "  _mimir_cmods=$(sed -n 's/^modules=//p' \"$_mimir_cache\")",
            "  _mimir_cpy=$(sed -n 's/^python=//p' \"$_mimir_cache\")",
            '  if [ -n "$_mimir_cmods" ]; then _mimir_module "$_mimir_cmods"; '
            'else _mimir_fits cached "$_mimir_cpy" report; fi',
            "fi",
        ]
    lines += [
        f'[ -n "$_MIMIR_PY" ] || for _c in {launcher} {portable} {shlex.quote(sys.executable)} '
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
    ]
    if cache_dir:
        lines += [
            'if [ -n "$_MIMIR_PY" ] && mkdir -p "${_mimir_cache%/*}" 2>/dev/null; then',
            "  printf 'modules=%s\\npython=%s\\n' \"$_mimir_mods\" \"$_MIMIR_PY\" "
            '> "$_mimir_cache.$$" && mv -f "$_mimir_cache.$$" "$_mimir_cache"',
            "fi",
        ]
    lines.append('[ -z "$_MIMIR_PY" ] || echo "[mimir] Python on this node: $_MIMIR_PY'
                 '${_mimir_mods:+ (module load $_mimir_mods)}" >&2')
    if var != "_MIMIR_PY":
        lines.append(f'{var}="$_MIMIR_PY"')
    return lines


def node_python_refusal(requires, hint: str, var: str = "_MIMIR_PY") -> list[str]:
    """Shell lines ending the job when ``$var`` is empty: what it needed, every candidate
    tried and why it did not fit, then *hint*, in the log; exit ``NODE_PYTHON_EXIT``."""
    needs = ", ".join(["Python >= 3.10", *sorted(set(requires))])
    return [
        f'[ -n "${var}" ] || {{ {{ echo {shlex.quote(f"{NODE_PYTHON_MISSING} ({needs}). Tried:")}; '
        '{ [ -n "$_MIMIR_PY_TRIED" ] && printf \'%s\\n\' "${_MIMIR_PY_TRIED#?}"; } '
        '|| echo "  no candidate found"; '
        f'echo {shlex.quote("[mimir] " + hint)}; }} >&2; exit {NODE_PYTHON_EXIT}; }}',
    ]


def node_python_report(log_text: str) -> dict | None:
    """``{"needs", "tried"}`` from a job log that says no interpreter fitted, else None."""
    lines = log_text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(NODE_PYTHON_MISSING):
            needs = line[len(NODE_PYTHON_MISSING):].strip(" .:").removeprefix("(")
            tried = []
            for after in lines[i + 1:]:
                if not after.startswith("  "):
                    break
                tried.append(after.strip())
            return {"needs": needs.split("). Tried")[0], "tried": tried}
    return None
