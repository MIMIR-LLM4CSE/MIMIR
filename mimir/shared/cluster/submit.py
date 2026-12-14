"""Submitting a batch job, the one way MIMIR does it: the script on the submitter's stdin
(``sbatch`` or ``bsub``, here or over ``ssh``), the paths checked against what the nodes
were seen to reach, and a directory of the session's recording the script, the id, the
scheduler, the log and, for a run its own server watches, that watcher."""
from __future__ import annotations

import json
import os

from ..jobs import SLURM_JOB_ID, WATCHER_FILE, batch_descriptor
from ..responses import err, ok
from . import commands, shared_roots
from .site import HOST_FILE, name_of, new_job_dir, record_host, scheduler_for

# What a job's own output is called, beside the work it did, whatever the scheduler:
# ``%j`` is Slurm's spelling of the id (an LSF header writes ``%J``), and the id is not
# knowable until the submission answers.
LOG_NAME = "job-%j.log"
# Where that resolved path is written down, so a later status answer names the file
# instead of re-deriving a rule that may have changed since the job was submitted.
LOG_FILE = "log"
# The partition (LSF queue) it was sent to: once a job has ended the scheduler no longer
# says, and what its end proves about the nodes is said of that partition's.
PARTITION_FILE = "partition"
# A shell's word for a command it could not find.
_NOT_FOUND = 127


def recorded_log(job_dir: str) -> str:
    """Where this submission told its job to write, as the submission wrote it down
    (``slurm.log`` in its own directory when it recorded none)."""
    try:
        with open(os.path.join(job_dir, LOG_FILE)) as fh:
            recorded = fh.read().strip()
    except OSError:
        recorded = ""
    if recorded:
        return recorded
    in_dir = os.path.join(job_dir, "slurm.log")
    return in_dir if os.path.exists(in_dir) else ""


def record_job_id(job_dir: str, job_id: str, log_file: str = "") -> None:
    """File *job_id* (and its log) in *job_dir*: the id is what makes the directory a
    record of the job, the one every reader of a workspace's jobs looks for. Best-effort."""
    try:
        with open(os.path.join(job_dir, SLURM_JOB_ID), "w") as fh:
            fh.write(job_id)
        if log_file:
            with open(os.path.join(job_dir, LOG_FILE), "w") as fh:
                fh.write(log_file)
    except OSError:
        pass


def record_job_partition(job_dir: str, partition: str) -> None:
    """File the partition a job was sent to; best-effort."""
    if not job_dir or not partition:
        return
    try:
        with open(os.path.join(job_dir, PARTITION_FILE), "w") as fh:
            fh.write(partition)
    except OSError:
        pass


def recorded_partition(job_dir: str) -> str:
    """The partition the submission filed, "" when it filed none."""
    try:
        with open(os.path.join(job_dir, PARTITION_FILE)) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def record_job_host(job_dir: str, host: str) -> None:
    """Cache which scheduler a job is on, so the next poll asks only it; best-effort."""
    if not job_dir:
        return
    try:
        with open(os.path.join(job_dir, HOST_FILE), "w") as fh:
            fh.write(host)
    except OSError:
        pass


def send(host: str, script: str, hint: str) -> tuple[str, dict | None]:
    """Submit *script* to the scheduler on *host*: its job id, or the error answer.

    On stdin, not by path: ``sbatch`` and ``bsub`` read their script there when given no
    file, so nothing of ours has to exist on the host running the scheduler."""
    sched = scheduler_for(host)
    submit = sched.submit_command
    res = commands.run_bash(submit, commands.TIMEOUT_SUBMIT, stdin=script, host=host)
    if res.get("status") != "ok":
        if res.get("returncode") == _NOT_FOUND:
            return "", err(f"{submit} not found on {name_of(host)}.", hint=hint)
        return "", err(f"{submit} failed: " + (res.get("stderr") or res.get("error") or "").strip(), hint=hint)
    job_id = sched.submitted_id(res.get("stdout", ""))
    if not job_id:
        return "", err(f"Could not parse a job id from {submit} output.",
                       hint=f"{submit} said: {res.get('stdout', '').strip()[:200]}")
    return job_id, None


def submit(host: str, work_dir: str, command: str, header: list[str], *, partition: str,
           comment: str = "", hint: str = "", reached: list[str] | None = None,
           watcher: dict | None = None) -> dict:
    """Submit *command* under *header* on *host*, and file what came back.

    *reached* are the paths the job needs, checked against what the partition's nodes were
    seen to reach (a local scheduler: with *command*'s paths too). *watcher* is the descriptor of a run its
    own server watches, recorded beside the id and answered as ``background_job`` in place
    of the stock poll."""
    notice = ""
    if reached:
        refused, why, notice = shared_roots.submission_check(name_of(host), [partition], reached)
        if host:
            # This host's mount table and its paths say nothing of a host over ssh: only
            # a verdict filed against that host's nodes stops the job.
            notice = ""
        elif not refused:
            refused, why, named = shared_roots.command_check(name_of(host), partition, command)
            notice = " ".join(n for n in (notice, named) if n)
        if refused:
            return err(refused, hint=why)
    job_dir = new_job_dir()
    script_path = os.path.join(job_dir, "batch_script.sh")
    script = "\n".join(header + ["", command, ""]) + "\n"
    # Kept for a reader asking what was submitted; the scheduler is handed the text.
    try:
        with open(script_path, "w") as fh:
            fh.write(script)
    except OSError as exc:
        return err(f"Could not write batch script: {exc}")
    job_id, refusal = send(host, script, hint or "Check partition, account/qos, and requested resources.")
    if refusal:
        return refusal
    log_file = os.path.join(work_dir, LOG_NAME.replace("%j", job_id))
    record_job_id(job_dir, job_id, log_file)
    # Beside the id, so the first poll goes straight to the right scheduler; and a
    # submission that succeeded is proof this host reaches it.
    record_job_host(job_dir, host)
    record_job_partition(job_dir, partition)
    if host:
        record_host(host, scheduler_for(host).kind)
    if watcher:
        try:
            with open(os.path.join(job_dir, WATCHER_FILE), "w") as fh:
                json.dump(watcher, fh)
        except OSError:
            pass
    payload = {
        "job_id": job_id,
        "job_dir": job_dir,
        "batch_script": script_path,
        "work_dir": work_dir,
        "log": log_file,
        "partition": partition,
        "scheduler": name_of(host),
        "comment": comment or None,
        "note": f"{scheduler_for(host).label} job {job_id} submitted to '{partition}' on {name_of(host)}.",
        "background_job": watcher or batch_descriptor(job_id),
    }
    if notice:
        payload["node_view"] = notice
    return ok(payload)


def gpu_preflight_lines(gpus: int, *, exit_code: int = 79) -> list[str]:
    """Shell lines that stop a job at once when it holds fewer than *gpus* GPUs, before any
    work, said in the log. The rule is ``cpu_facts.gpus_allocated``'s; where nothing states
    the allocation, the job goes on if the node shows enough GPUs, and the log says it is
    not verified."""
    if gpus <= 0:
        return []
    count = "tr ',' '\\n' | grep -vxcE '[[:space:]]*|-1|NoDevFiles'"
    return [
        "_mimir_gpus=''",
        'for _mimir_v in "${CUDA_VISIBLE_DEVICES-unset}" "${ROCR_VISIBLE_DEVICES-unset}"; do',
        '  [ "$_mimir_v" = unset ] && continue',
        f"  _mimir_n=$(printf '%s' \"$_mimir_v\" | {count})",
        '  if [ "$_mimir_n" -gt "${_mimir_gpus:--1}" ]; then _mimir_gpus=$_mimir_n; fi',
        "done",
        "_mimir_n=${SLURM_GPUS_ON_NODE:-}; _mimir_n=${_mimir_n##*[!0-9]}",
        'if [ -z "$_mimir_gpus" ] && [ -n "$_mimir_n" ]; then _mimir_gpus=$_mimir_n; fi',
        'if [ -z "$_mimir_gpus" ] && [ -n "${SLURM_JOB_GPUS+x}" ]; then',
        f"  _mimir_gpus=$(printf '%s' \"$SLURM_JOB_GPUS\" | {count})",
        "fi",
        'if [ -z "$_mimir_gpus" ] && [ -n "${SLURM_JOB_ID:-}" ]; then _mimir_gpus=0; fi',
        'if [ -z "$_mimir_gpus" ]; then',
        "  _mimir_gpus=$(nvidia-smi -L 2>/dev/null | grep -c '^GPU ')",
        f'  if [ "$_mimir_gpus" -ge {int(gpus)} ]; then',
        f'    echo "[mimir] gpu allocation not verified: {int(gpus)} GPU(s) asked, the node $(hostname) shows '
        '$_mimir_gpus, and the scheduler states none for this job" >&2',
        "  fi",
        "fi",
        f'if [ "$_mimir_gpus" -lt {int(gpus)} ]; then',
        f'  echo "[mimir] gpu preflight: {int(gpus)} GPU(s) asked, $_mimir_gpus allocated on $(hostname)" >&2',
        f"  exit {int(exit_code)}",
        "fi",
    ]
