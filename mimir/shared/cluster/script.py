"""Building blocks of the batch scripts MIMIR submits.

Shared because two servers write batch scripts — ``hpc/server_hpc`` for arbitrary
commands and node probes, ``proxy`` for benchmark and optimisation runs — and the
resource request is the part that must not drift between them: a flag one of them
learns (a node constraint, ``--exclusive`` for a clean timing) is a flag both need.
"""

import os
import re
import shlex
import sys


# The repository root: this file is mimir/shared/cluster/script.py.
MIMIR_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                          "..", ".."))

# A Slurm feature expression (`skylake&ib`, `[a100|h100]`, `gpu*2`) and a hostlist
# (`n[01-04],gpu7`). Both land in a `#SBATCH` line, so anything outside these sets —
# whitespace, quotes, `$` — is refused rather than escaped.
_CONSTRAINT_RE = re.compile(r"[A-Za-z0-9_.&|,!*()\[\]:=-]+")
_NODELIST_RE = re.compile(r"[A-Za-z0-9_.,\[\]-]+")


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


def node_python_lines(var: str = "_MIMIR_PY", explicit: str = "") -> list[str]:
    """Shell lines setting ``$var`` to a Python >= 3.10 that starts on the compute node.

    Tried in order: ``~/.mimir/bin/python``, ``.venv-<os>-<arch>``, the server's own,
    then the ``python3.X`` and ``python3`` on the job's PATH (what runs on the node
    needs the standard library alone); or *explicit* as given.
    """
    if explicit:
        return [f"{var}={shlex.quote(explicit)}"]
    launcher = '"${MIMIR_STATE_HOME:-$HOME/.mimir}/bin/python"'
    portable = (shlex.quote(os.path.join(MIMIR_ROOT, ".venv-")) +
                "\"$(uname -s | tr '[:upper:]' '[:lower:]')-$(uname -m)\"/bin/python")
    on_path = ("$(command -v python3.14 python3.13 python3.12 python3.11 python3.10 "
               "python3 2>/dev/null)")
    recent = shlex.quote("import sys; sys.exit(sys.version_info < (3, 10))")
    return [
        f'{var}=""',
        f"for _c in {launcher} {portable} {shlex.quote(sys.executable)} {on_path}; do",
        f'  if [ -x "$_c" ] && "$_c" -c {recent} >/dev/null 2>&1; then {var}="$_c"; break; fi',
        "done",
    ]
