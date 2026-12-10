"""A batch job's record on disk and its state in the scheduler.

Every submission or adoption leaves a directory under the session's state: the id, the
scheduler that runs it, the log, and the terminal state once a poll settles it.
``normalized_job_state`` asks the job's scheduler (``shared/schedulers``: squeue then sacct,
or bjobs then bhist) and answers in one of three words."""
from __future__ import annotations

import os
import re
import shlex
from ...shared.responses import err, ok
from ...shared import shell_activity
from ...shared.paths.state import sessions_root
from typing import Any

from ...shared import build_progress
from ...shared.cluster import site as cluster_site
from ...shared.jobs import (SLURM_JOB_ID, is_terminal, record_terminal_state, recorded_terminal_state,
                            batch_descriptor)
from ...shared.cluster.schedulers import UNKNOWN_JOB, JobState
from ...shared.cluster.site import (
    job_state,
    scheduler_for,
    HOST_FILE as _HOST_FILE,
    LOCAL as _LOCAL_HOST,
    hosts as scheduler_hosts,
    job_host as _job_host,
    jobs_dir as _hpc_jobs_dir,
    name_of as _host_name,
    new_job_dir,
    record_host,
    submitted_here_by_host,
    unwatched_by_host,
    unwatched_hint,
)
from . import cli
from .cli import (
    TIMEOUT_READ,
    TIMEOUT_SUBMIT,
    no_scheduler_hint,
    lines_of,
    validate_comment,
)
from ...shared.cluster.script import validate_mem, validate_time

def add_unwatched(payload: dict) -> None:
    """Attach the jobs this session submitted that no descriptor covers, on every reachable
    scheduler.

    Only on submission and adoption, where the model holds ids; never on the watcher's
    poll. Best-effort.
    """
    by_host = unwatched_by_host(submitted_here_by_host(TIMEOUT_READ))
    if not by_host:
        return
    # Flat, and in inventory order: the client's nudge reads a list of ids, and the
    # hint is what says which scheduler to name when there is more than one.
    payload["unwatched"] = [job_id for ids in by_host.values() for job_id in ids]
    payload["unwatched_hint"] = unwatched_hint(by_host)


def find_job_dir(job_id: str) -> tuple[str, str]:
    """``(job_dir, session)`` where *job_id* was recorded: this session ("") first, then siblings read-only."""
    def _match(base: str) -> str:
        try:
            names = os.listdir(base)
        except OSError:
            return ""
        for name in names:
            try:
                with open(os.path.join(base, name, SLURM_JOB_ID)) as fh:
                    if fh.read().strip() == job_id:
                        return os.path.join(base, name)
            except OSError:
                continue
        return ""

    found = _match(_hpc_jobs_dir())
    if found:
        return found, ""
    sessions = sessions_root()
    try:
        others = sorted(os.listdir(sessions))
    except OSError:
        return "", ""
    for sid in others:
        found = _match(os.path.join(sessions, sid, "hpc_jobs"))
        if found:
            return found, sid
    return "", ""


# What a job's own output is called, beside the work it did, whatever the scheduler:
# ``%j`` is Slurm's spelling of the id (an LSF header writes ``%J``), and the id is not
# knowable until the submission answers.
LOG_NAME = "job-%j.log"


# Where that resolved path is written down, so a later status answer can name the file
# instead of re-deriving a rule that may have changed since the job was submitted.
LOG_FILE = "log"


def recorded_log(job_dir: str) -> str:
    """Where this submission told its job to write, as the submission wrote it down.

    A submission with no recorded path wrote ``slurm.log`` in its own directory.
    """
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


def record_job_host(job_dir: str, host: str) -> None:
    """Cache which scheduler a job is on, so the next poll asks only it; best-effort."""
    if not job_dir:
        return
    try:
        with open(os.path.join(job_dir, _HOST_FILE), "w") as fh:
            fh.write(host)
    except OSError:
        pass


def locate_job(job_id: str, requested: str = "",
                job_dir: str = "") -> tuple[str, JobState]:
    """``(host, state)`` of *job_id*: its recorded host first, then every scheduler.

    *requested* skips the search; *job_dir* avoids a second walk. ``("", UNKNOWN_JOB)``
    when nothing knows it.
    """
    if requested:
        return requested, normalized_job_state(job_id, host=requested)
    if not job_dir:
        job_dir, _ = find_job_dir(job_id)
    hint = _job_host(job_dir) if job_dir else None
    order = [hint] if hint is not None else []
    order += [host for host in scheduler_hosts() if host != hint]
    for host in order:
        found = normalized_job_state(job_id, host=host)
        if found.state != "unknown":
            # Found, so the next poll of this job is one call rather than a sweep. A
            # recorded host is never replaced: it is what cluster_cancel trusts.
            if job_dir and hint is None:
                record_job_host(job_dir, host)
            return host, found
    return "", UNKNOWN_JOB


def normalized_job_state(job_id: str, *, host: str = _LOCAL_HOST) -> JobState:
    """A job's state on *host*: running, pending, done, crashed or unknown, with where it
    is (``shared.cluster_site.job_state``)."""
    return job_state(job_id, lambda script: lines_of(cli.run_bash(script, TIMEOUT_READ,
                                                                  host=host)), host)


# A job, or one task of a job array. Anything wider — a user, a partition, a name — is
# what `scancel` or `bkill` would also take, and is not something to approve from one card.
# An array task is Slurm's ``1234_5`` or LSF's ``1234[5]``.
JOB_ID_RE = re.compile(r"\d+(_\d+|\[\d+\])?")


def interactive_argv(host: str, partition: str, account: str, qos: str, nodes: int,
                     ntasks: int, cpus_per_task: int, mem: str, time: str, gres: str,
                     constraint: str, job_name: str, extra_args: str,
                     comment: str = "") -> tuple[list[str], dict | None]:
    """The validated argv of an interactive allocation on *host*'s scheduler (``salloc``,
    or ``bsub -I``), or the rejection."""
    if not partition.strip():
        return [], err("partition is required.", hint="Use cluster_partitions() to list them.")
    if nodes < 1 or ntasks < 1 or cpus_per_task < 1:
        return [], err("nodes, ntasks, and cpus_per_task must be >= 1")
    if time and not validate_time(time):
        return [], err("Invalid time format", hint="Use HH:MM:SS or D-HH:MM:SS")
    if mem and not validate_mem(mem):
        return [], err("Invalid mem format", hint="Use values like 8G, 32000M, 1T")
    comment_err = validate_comment(comment)
    if comment_err:
        return [], err(comment_err)
    extra: list[str] = []
    if extra_args:
        # argv never reaches a shell, so metacharacters cannot inject; requiring a
        # leading dash is what stops extra_args smuggling in a *command* to allocate for.
        try:
            extra = shlex.split(extra_args)
        except ValueError as exc:
            return [], err(f"Could not parse extra_args: {exc}")
        if any(not tok.startswith("-") for tok in extra):
            return [], err("extra_args accepts the allocation command's flags only.",
                           hint="Every token must start with '-'; pass resources via the named arguments.")
    try:
        argv = scheduler_for(host).interactive_argv(
            partition=partition, job_name=job_name, nodes=nodes, ntasks=ntasks,
            cpus_per_task=cpus_per_task, time=time, account=account, qos=qos, mem=mem,
            gres=gres, constraint=constraint, comment=comment, extra=extra)
    except ValueError as exc:
        return [], err(str(exc))
    return argv, None


def sbatch_on(host: str, script: str, hint: str) -> tuple[str, dict | None]:
    """Submit *script* to the scheduler on *host*: its job id, or the error answer.

    On stdin, not by path: ``sbatch`` and ``bsub`` read their script from standard input
    when given no file, so nothing of ours has to exist on the host running it — the one
    thing a scheduler behind ``ssh`` cannot promise.
    """
    sched = scheduler_for(host)
    submit = sched.submit_command
    res = cli.run_bash(submit, TIMEOUT_SUBMIT, stdin=script, host=host)
    if res.get("status") != "ok":
        return "", err(res.get("stderr") or res.get("error", f"{submit} failed"), hint=hint)
    job_id = sched.submitted_id(res.get("stdout", ""))
    if not job_id:
        return "", err(f"Could not parse a job id from {submit} output.",
                       hint=f"{submit} said: {res.get('stdout', '').strip()[:200]}")
    return job_id, None


def submit_batch(host: str, work_dir: str, command: str, header: list[str], *,
                 partition: str, comment: str) -> dict:
    """Submit *command* under *header* on *host*, and file what came back.

    A directory of its own records the script, the id, the log and the scheduler; the
    answer carries the ``background_job`` the client polls.
    """
    job_dir = new_job_dir()
    script_path = os.path.join(job_dir, "batch_script.sh")
    script = "\n".join(header + ["", command, ""]) + "\n"
    # Kept for a reader — a model or a person asking what was actually submitted —
    # and not for the scheduler, which is handed the text itself below.
    try:
        with open(script_path, "w") as fh:
            fh.write(script)
    except OSError as exc:
        return err(f"Could not write batch script: {exc}")

    job_id, refusal = sbatch_on(host, script, "Check partition, account/qos, and requested "
                                              "resources. " + no_scheduler_hint(host))
    if refusal:
        return refusal
    log_file = os.path.join(work_dir, LOG_NAME.replace("%j", job_id))
    record_job_id(job_dir, job_id, log_file)
    # Beside the id, so the watcher's first poll goes straight to the right scheduler
    # instead of sweeping. And into the session's inventory: a submission that
    # succeeded is proof this host reaches that scheduler, which is the same evidence
    # a queue read gives, from the call that mattered more.
    record_job_host(job_dir, host)
    if host:
        record_host(host)

    payload = {
        "job_id":       job_id,
        "job_dir":      job_dir,
        "batch_script": script_path,
        "work_dir":     work_dir,
        "log":          log_file,
        "partition":    partition,
        "scheduler":    _host_name(host),
        "comment":      comment or None,
        "note":         f"{scheduler_for(host).label} job {job_id} submitted to '{partition}' on "
                        f"{_host_name(host)}.",
        "background_job": batch_descriptor(job_id),
    }
    # The submission is the other moment the model holds job ids: what else of the
    # user's is running unaccounted for can be acted on here, in the same turn.
    add_unwatched(payload)
    return ok(payload)


def launched_from_this_session(job_id: str, requested: str = "") -> str | None:
    """The scheduler of *job_id* when it was submitted while a command of this session ran
    and no other session's did, else None: whose a job submitted by a launcher or a script
    is. The submit time is read on the scheduler's host and in its own time zone.
    """
    # Read on disk first: a session that ran no command submitted nothing this way, and
    # the scheduler is not asked about a job that cannot be its own.
    if not shell_activity.ran_commands():
        return None
    host, found = locate_job(job_id, requested)
    if found.state == "unknown":
        return None
    queued = cli.run_argv(shlex.split(scheduler_for(host).submit_time_command(job_id)),
                          TIMEOUT_READ, host=host)
    stamp = (queued.get("stdout") or "").strip().splitlines()
    if queued.get("status") != "ok" or not stamp:
        return None
    epoch = cli.run_argv(["date", "-d", stamp[0].strip(), "+%s"], TIMEOUT_READ, host=host)
    try:
        moment = float((epoch.get("stdout") or "").strip())
    except ValueError:
        return None
    return host if shell_activity.submitted_by_this_session(moment) else None


# ── the job tools' bodies: status, adoption, cancellation ──────────────────────


def _add_placement(payload: dict, found: JobState) -> None:
    """Where the job is, for a watcher to keep and a badge to say: its partitions while it
    is queued or running, its nodes once it runs (a pending one has none yet, and Slurm's
    own column there is the reason it is waiting)."""
    if found.partitions:
        payload["partitions"] = list(found.partitions)
    if found.nodes:
        payload["nodes"] = list(found.nodes)


def status(job_id: str, scheduler: str = "") -> dict:
    """The normalized status of *job_id*, settling its directory when it has ended (``cluster_job_status``)."""
    if not str(job_id).strip():
        return err("job_id is required.")
    job_id = str(job_id).strip()
    # Where the submission was recorded, so the script and the log stay reachable. A
    # Slurm job outlives its conversation, so the sibling sessions are searched too and the
    # answer says when the job came from another one.
    job_dir, from_session = find_job_dir(job_id)
    host, found = locate_job(job_id, scheduler, job_dir)
    state = found.state
    payload: dict[str, Any] = {"job_id": job_id, "state": state, "raw_state": found.raw}
    if host or state != "unknown":
        payload["scheduler"] = cluster_site.name_of(host)
    _add_placement(payload, found)
    if job_dir:
        payload["job_dir"] = job_dir
        # Read, not re-derived: the submission wrote down where it told the job to
        # write, and that answer has to survive a change of rule between versions —
        # a job submitted by an older build still has its log where that build put it.
        log = recorded_log(job_dir)
        if log:
            payload["log"] = log
            if state == "running":
                tail = build_progress.last_lines(log)
                if tail:
                    payload["log_tail"] = tail
        if from_session:
            payload["submitted_by_another_session"] = from_session
        # And if Slurm has let go, say so in the directory. See record_terminal_state:
        # this poll is the only thing that will ever know, and the readers that decide
        # whether a workspace still has work running cannot ask the scheduler.
        if is_terminal(state):
            record_terminal_state(job_dir, state)
            # A finished job whose log never appeared says something specific, and it
            # is not about the job: the directory it was told to write to is not one
            # the node that ran it could write. Named here because this is where it
            # becomes knowable, and because the alternative is reading an empty
            # ``tail`` as a job that printed nothing.
            if log and not os.path.exists(log):
                payload["log_missing"] = (
                    f"The job wrote no log at {log}. A job writes its output from the "
                    "node it ran on, so that directory was not one that node could "
                    "write — pass work_dir to cluster_submit and the log lands beside "
                    "the work, where it is certain to be reachable.")
    # A handle for a job of this conversation still in flight, so asking re-arms its watcher;
    # never for another session's job (its wake would land here).
    if state in ("running", "pending") and not from_session:
        payload["background_jobs"] = [batch_descriptor(job_id)]
    return ok(payload)


def adopt(job_id: str, note: str = "", scheduler: str = "") -> dict:
    """Record *job_id*, submitted outside MIMIR, as this conversation's, for its watcher (``cluster_watch``)."""
    job_id = str(job_id or "").strip()
    if not job_id:
        return err("job_id is required.",
                   hint="Use the id the submission printed, or cluster_queue() to list "
                        "what is running.")
    if not JOB_ID_RE.fullmatch(job_id):
        return err(f"{job_id!r} is not a job id.",
                   hint="One job, or one array task: 15306620, 15306621_3 (Slurm) "
                        "or 15306621[3] (LSF).")

    # The disk first, and the scheduler only on the path that writes something. An id
    # already recorded is the common answer when a model adopts an array task by task,
    # and polling Slurm to tell it "nothing to adopt" buys nothing — over ssh it is two
    # round trips, per scheduler swept, for an answer the directory already has.
    existing, from_session = find_job_dir(job_id)
    if existing:
        settled = recorded_terminal_state(existing)
        payload: dict[str, Any] = {
            "job_id": job_id,
            "job_dir": existing,
            "recorded_by": from_session or "this conversation",
            "note": (f"Job {job_id} is already recorded ({settled}); nothing to adopt."
                     if settled else
                     f"Job {job_id} is already recorded; nothing to adopt. "
                     "cluster_job_status(job_id) for where it is at."),
        }
        if settled:
            payload["state"] = settled
        # Recorded is not watched: hand the descriptor over so a lost watcher is put back (the
        # client dedups). Withheld for a sibling's job, as in cluster_job_status.
        if not settled and not from_session:
            payload["background_jobs"] = [batch_descriptor(job_id)]
        return ok(payload)

    # Asked before anything is written, because a descriptor for a job no scheduler has
    # heard of is worse than no descriptor: it holds this process open until the
    # staleness horizon for a run that does not exist. And asked of each of them, which
    # is what makes an id enough — the caller holding a number from a launcher's output
    # has no reason to know which cluster printed it.
    host, found = locate_job(job_id, scheduler)
    state = found.state
    if state == "unknown":
        known = ", ".join(cluster_site.name_of(h) for h in cluster_site.hosts()) or "none reachable"
        return err(f"No scheduler this workspace reaches knows job {job_id} ({known}).",
                   hint="Check the id with cluster_queue(). A job its scheduler has "
                        "already forgotten cannot be watched, and one on a "
                        "scheduler not listed above needs it added — "
                        "cluster_schedulers(add=\"<host>\").")

    try:
        # The host beside the id, so the watcher's polls go straight to it. A cache,
        # not a binding: a poll that finds it wrong sweeps again and rewrites it.
        job_dir = cluster_site.record_job_dir(job_id, **{
            cluster_site.ADOPTED_FILE: f"{note}\n" if note else "\n",
            cluster_site.HOST_FILE: host,
        })
    except OSError as exc:
        return err(f"Could not record the job: {exc}")

    payload = {
        "job_id": job_id,
        "state": state,
        "raw_state": found.raw,
        "job_dir": job_dir,
        "scheduler": cluster_site.name_of(host),
        "note": note or None,
    }
    _add_placement(payload, found)
    if is_terminal(state):
        # Already over. Settled rather than watched: a watcher put on a finished job
        # reports it at its first poll, which is a wake for news the caller is holding.
        record_terminal_state(job_dir, state)
        payload["headline"] = (f"Job {job_id} has already finished ({state}); "
                               "recorded, with nothing left to watch.")
        return ok(payload)
    # What was adopted, not what will happen next: whether anything watches this job is
    # the client's to know, and it says so itself when it registers a watcher. A server
    # that promises a resume it does not perform produces a model that ends its turn on
    # a guarantee nobody is holding — which is what the front-ends without a watcher
    # hook were handing out here.
    payload["headline"] = (f"{scheduler_for(host).label} job {job_id} ({state}) is recorded as this "
                           "conversation's, and handed over to be watched.")
    # The plural key, like a status answer and unlike a submission: this call launched
    # nothing, it hands over a run already going. Singular says "this call started it",
    # which is what gates it behind BACKGROUNDABLE — a capability an adopter has no
    # business claiming, and whose absence here is why nothing ever read the descriptor.
    payload["background_jobs"] = [batch_descriptor(job_id)]
    # What is still unaccounted for, named here because this is the moment the model is
    # holding the ids: a launcher prints a server job and a client array, and adopting
    # the first is the usual place to stop.
    add_unwatched(payload)
    return ok(payload)


def cancel(job_id: str, scheduler: str = "") -> dict:
    """Cancel *job_id* when this conversation or its sub-agents submitted it (``cluster_cancel``)."""
    # Same Unix user is not ownership: other conversations and workspaces share it.
    owned = cluster_site.owned_job_hosts(job_id)
    if scheduler:
        scheduler = scheduler.strip()
        owned &= {cluster_site.LOCAL if scheduler == cluster_site.LOCAL_NAME else scheduler}
    if not owned:
        # Submitted outside the cluster tools — by a launcher or a script — yet while a
        # command of this conversation ran, and no other conversation's did.
        named = scheduler.strip() if scheduler else ""
        launched = launched_from_this_session(
            job_id, "" if named in ("", cluster_site.LOCAL_NAME) else named)
        if launched is not None:
            owned = {launched}
    if not owned:
        return err(f"Job {job_id} was not submitted by this conversation or its "
                   "sub-agents — neither through the cluster tools nor while one of "
                   "its own commands ran — so it is not this conversation's to cancel.",
                   hint="Jobs of other conversations or workspaces are left alone; "
                        "ask the user to cancel them where they were started.")
    if len(owned) > 1:
        return err(f"Job {job_id} was submitted here on several schedulers: "
                   + ", ".join(cluster_site.name_of(h) for h in sorted(owned)) + ".",
                   hint="Name the one to cancel on with scheduler=.")
    # Only the scheduler it was submitted to: the same id elsewhere is another job.
    host = next(iter(owned))
    located = normalized_job_state(job_id, host=host)
    if located.state == "unknown":
        return err(f"{cluster_site.name_of(host)} no longer knows job {job_id}, "
                   "so there is nothing to cancel.",
                   hint="List what is running with cluster_queue(scheduler=...).")

    sched = scheduler_for(host)
    q = cli.run_argv(shlex.split(sched.owner_command(job_id)), TIMEOUT_READ, host=host)
    line = (q.get("stdout") or "").strip().splitlines()
    if q.get("status") != "ok" or not line:
        return err(f"Job {job_id} is not in {cluster_site.name_of(host)}'s queue, so there is "
                   "nothing to cancel.",
                   hint=f"Its last known state: {located.raw or located.state}.")
    owner, _, queued_state = line[0].partition("|")
    user = cli.current_user()
    if user and owner.strip() != user:
        return err(f"Job {job_id} belongs to '{owner.strip()}', not to you ('{user}').",
                   hint="Only your own jobs can be cancelled from here.")

    res = cli.run_argv([sched.cancel_command, job_id], TIMEOUT_SUBMIT, host=host)
    if res.get("status") != "ok":
        return err(res.get("stderr") or res.get("error", f"{sched.cancel_command} failed"))
    return ok({
        "job_id": job_id,
        "was": queued_state.strip(),
        "scheduler": cluster_site.name_of(host),
        "note": f"{sched.label} job {job_id} cancelled on {cluster_site.name_of(host)} "
                f"(it was {queued_state.strip().lower()}).",
    })
