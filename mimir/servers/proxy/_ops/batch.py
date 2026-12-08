"""Batch submission ops (Slurm or LSF, by the scheduler named): single run, per-case
suite jobs, eval-session runs, and proxy_exec's jobs (a reference, a benchmark) on a node."""

from __future__ import annotations

import os
import shlex
from datetime import datetime, timezone

from ....shared.launcher import launch_argv
from ....shared.cluster import node_runtime, shared_roots
from . import with_next, err, ok
from .._lib import build as build_mod
from .._lib import placement
from .._lib.command import batch_header_lines, build_batch_script
from ....shared.cluster.script import node_python_lines
from .._lib.procs import (
    run_log_path,
    cancel_batch_job,
    background_descriptor,
    new_run_dir,
    write_run_config,
    update_run_config,
    submit_batch,
    update_active_link,
    update_opt_active_link,
)
from . import exec_jobs
from .eval_common import eval_background_descriptor
from .eval_runs import prepare_run
from ....shared.cluster.site import name_of, resolve_host as _slurm_resolve_host, scheduler_for
from .suites import prevalidate_suite
from .._lib.store import Store

_OPT_RUNNER = "mimir.servers.proxy._proxy_runner"


def _resolve_scheduler(scheduler: str) -> tuple[str, dict | None]:
    """``(host, None)`` for a submission, or ``("", refusal)`` (``cluster_site.resolve_host``)."""
    host, refusal = _slurm_resolve_host(scheduler)
    return host, (err(refusal) if refusal else None)


def _node_side(st: Store, host: str, partitions: list[str]) -> tuple[dict | None, str, str]:
    """``(refusal, notice, mimir_parent)``: whether the nodes of *partitions* reach what
    the job reads there, the workspace and the proxy store (``shared_roots``; only for
    this machine's scheduler, one reached over ssh has filesystems of its own), and the
    copy of MIMIR's node-side code staged in the store for the job to run.
    """
    if not host:
        refusal, hint, notice = shared_roots.submission_check(
            name_of(host), partitions, [st.real_root(), st.dir])
        if refusal:
            return err(refusal, hint=hint), "", ""
    else:
        notice = ""
    parent, why_not = node_runtime.stage(st.dir)
    if why_not:
        return err(why_not, hint="The job runs this copy on the node; free room in "
                   "the proxy store, or define the proxy with root= on a directory that has it."), "", ""
    return None, notice, parent


def _run_background_descriptor(run_dir: str) -> dict:
    """The watcher handle of a plain submitted run (always attached: a submission returns at once)."""
    return background_descriptor(
        run_dir, kind="proxy-batch-run",
        status_op={"tool": "proxy_runs", "args": {"op": "status", "run_id": run_dir}},
        summary_op={"tool": "proxy_runs",
                    "args": {"op": "logs", "run_id": run_dir, "tail": 40}},
        cancel_op={"tool": "proxy_exec", "args": {"op": "cancel", "run_id": run_dir}})


def submit_run(
    st: Store,
    proxy_name: str,
    partition: str,
    extra_params: str = "",
    param_overrides: dict | None = None,
    compare_to_reference: str = "",
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    job_name: str = "",
    target: dict | None = None,
    comment: str = "",
    scheduler: str = "",
) -> dict:
    """Submit a single proxy run as a batch job (non-blocking)."""
    entry, error = st.entry_or_err(proxy_name)
    if error:
        return error
    host, refusal = _resolve_scheduler(scheduler)
    if refusal:
        return refusal
    refusal, notice, mimir_parent = _node_side(st, host, [partition])
    if refusal:
        return refusal

    if compare_to_reference and compare_to_reference not in (
        os.listdir(st.refs_dir()) if os.path.isdir(st.refs_dir()) else []
    ):
        return err(f"Reference '{compare_to_reference}' not found.",
                   hint="Call proxy_get(op='references') to see available references.")

    run_dir = new_run_dir(st.proxy_runs_dir(proxy_name))
    write_run_config(run_dir, {
        "proxy_name":           proxy_name,
        "extra_params":         extra_params,
        "param_overrides":      param_overrides or {},
        "output_format":        entry.get("output_format", "npz"),
        "compare_to_reference": compare_to_reference,
        "partition":            partition,
        "slurm_target":         target or {},
        "comment":              comment,
        "started_at":           datetime.now(timezone.utc).isoformat(),
    })

    sched = scheduler_for(host)
    script = build_batch_script(st,
        entry, run_dir, extra_params,
        partition=partition, gpus=gpus, cpus_per_task=cpus_per_task,
        mem=mem, wall_time=wall_time, account=account,
        job_name=job_name or f"proxy_{proxy_name}",
        compare_to_reference=compare_to_reference,
        param_overrides=param_overrides,
        target=target, comment=comment, scheduler=sched, mimir_parent=mimir_parent,
    )
    job_id, error = submit_batch(
        run_dir, script,
        local_alternative="proxy_exec(op='run', confirm=True)",
        host=host,
    )
    if error:
        return error
    update_active_link(st, proxy_name, run_dir)

    return ok(with_next({
        "run_dir":              run_dir,
        "slurm_job_id":         job_id,
        "batch_script":         os.path.join(run_dir, "batch_script.sh"),
        "log":                  run_log_path(run_dir),
        "compare_to_reference": compare_to_reference or None,
        "comment":              comment or None,
        "background_job":       _run_background_descriptor(run_dir),
        "note": f"{sched.label} job {job_id} submitted to '{partition}'; "
                "this call returns while it is still queued.",
        **({"node_view": notice} if notice else {}),
    }, "end your turn — you are resumed when the job finishes"))


def submit_job(
    st: Store,
    op: str,
    args: dict,
    partition: str,
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    job_name: str = "",
    target: dict | None = None,
    comment: str = "",
    scheduler: str = "",
) -> dict:
    """Submit one of proxy_exec's jobs (a reference sealed, a benchmark created) to run on a
    compute node: the reference then holds the node's numbers, built for the node.

    The job directory is the one a local worker uses, so status, cancel and the watcher
    read it alike.
    """
    entry, error = st.entry_or_err(args.get("proxy_name", ""))
    if error:
        return error
    host, refusal = _resolve_scheduler(scheduler)
    if refusal:
        return refusal
    refusal, notice, mimir_parent = _node_side(st, host, [partition])
    if refusal:
        return refusal
    job_dir = exec_jobs.new_job(st, op, args)
    place = placement.run_placement(partition=partition, gpus=gpus, cpus_per_task=cpus_per_task,
                                    mem=mem, wall_time=wall_time, account=account,
                                    comment=comment, **(target or {}))
    argv = launch_argv(exec_jobs.JOB_WORKER, "--job-dir", job_dir, *st.argv(), parent=mimir_parent)
    script = _node_script(st, place, argv, job_name=job_name or f"proxy_{op}"[:60],
                          log_file=run_log_path(job_dir), host=host,
                          python_executable=entry.get("python_executable", ""))
    job_id, error = submit_batch(job_dir, script,
                                 local_alternative=f"proxy_exec(op='{op}', confirm=True)", host=host)
    if error:
        return error
    return ok(with_next({
        "op":             op,
        "job_dir":        job_dir,
        "slurm_job_id":   job_id,
        "batch_script":   os.path.join(job_dir, "batch_script.sh"),
        "log":            run_log_path(job_dir),
        "background_job": exec_jobs.descriptor(job_dir, op),
        "note": f"{scheduler_for(host).label} job {job_id} submitted to '{partition}': it builds "
                f"the proxy and runs proxy_exec(op='{op}') on the node; this call returns while "
                "it is still queued.",
        **({"node_view": notice} if notice else {}),
    }, "end your turn — you are resumed when the job finishes"))


def submit_suite(
    st: Store,
    suite_name: str,
    partition: str,
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    target: dict | None = None,
    comment: str = "",
    scheduler: str = "",
) -> dict:
    """Submit one batch job per (case × sweep point) in a suite (non-blocking)."""
    host, refusal = _resolve_scheduler(scheduler)
    if refusal:
        return refusal
    refusal, notice, mimir_parent = _node_side(st, host, [partition])
    if refusal:
        return refusal
    sched = scheduler_for(host)
    suite = st.load_suite(suite_name)
    if suite is None:
        return err(f"Suite '{suite_name}' not found.",
                   hint="Call proxy_get(op='suites') to see defined suites.")

    reg, _reg_err = st.load_registry_or_err()
    if _reg_err:
        return err(_reg_err)

    invalid = prevalidate_suite(st, suite, reg)
    if invalid:
        return invalid

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results_dir = os.path.join(st.suite_results_dir(suite_name), ts)
    os.makedirs(results_dir, exist_ok=True)

    submissions: list[dict] = []
    errors: list[dict] = []

    for case in suite.get("cases", []):
        case_id        = case["case_id"]
        proxy_name     = case["proxy_name"]
        reference_name = case.get("reference_name", "")
        param_sweeps   = case.get("param_sweeps") or [{}]
        extra_params   = case.get("extra_params", "")
        entry = reg[proxy_name]

        for idx, sweep_overrides in enumerate(param_sweeps):
            job_name = f"suite_{suite_name}_{case_id}_{idx}"[:60]
            run_dir = new_run_dir(st.proxy_runs_dir(proxy_name),
                                   tag_suffix=f"s{case_id}_{idx}")
            write_run_config(run_dir, {
                "proxy_name":           proxy_name,
                "extra_params":         extra_params,
                "param_overrides":      sweep_overrides,
                "output_format":        entry.get("output_format", "npz"),
                "compare_to_reference": reference_name,
                "suite_name":           suite_name,
                "case_id":              case_id,
                "partition":            partition,
                "slurm_target":         target or {},
                "comment":              comment,
                "started_at":           datetime.now(timezone.utc).isoformat(),
            })

            script = build_batch_script(st,
                entry, run_dir, extra_params,
                partition=partition, gpus=gpus, cpus_per_task=cpus_per_task,
                mem=mem, wall_time=wall_time, account=account, job_name=job_name,
                compare_to_reference=reference_name,
                param_overrides=sweep_overrides,
                target=target, comment=comment, scheduler=sched,
                mimir_parent=mimir_parent,
            )

            # Record pointer before submission
            ptr_dir = os.path.join(results_dir, case_id, str(idx))
            os.makedirs(ptr_dir, exist_ok=True)
            with open(os.path.join(ptr_dir, "run_dir"), "w") as fh:
                fh.write(run_dir)

            job_id, error = submit_batch(run_dir, script, host=host)
            if error:
                errors.append({"case_id": case_id, "sweep": sweep_overrides,
                               "error": error.get("error", "submission failed")})
                continue
            update_active_link(st, proxy_name, run_dir)

            submissions.append({
                "case_id": case_id,
                "proxy":   proxy_name,
                "sweep":   sweep_overrides,
                "job_id":  job_id,
                "run_dir": run_dir,
                "log":     run_log_path(run_dir),
            })

    return ok(with_next({
        "suite":         suite_name,
        "run_timestamp": ts,
        "partition":     partition,
        "comment":       comment or None,
        "submissions":   submissions,
        "errors":        errors,
        "note": f"{len(submissions)} jobs submitted.",
        **({"node_view": notice} if notice else {}),
    }, f"after completion, proxy_get(op='report', name='{suite_name}', "
       f"run_timestamp='{ts}') to aggregate results"))


def _build_log_stdout_path(run_dir: str) -> str:
    """The build job's own stdout, kept apart from the run job's.

    Two jobs writing one stdout.log interleave into something neither of them said,
    and the run's log is what proxy_eval_status shows the model.
    """
    return os.path.join(run_dir, "build_stdout.log")


def _runner_script(
    st: Store, place: dict, *, job_name: str, log_file: str, run_dir: str,
    python_executable: str, phase: str, host: str, mimir_parent: str, after_ok: str = "",
) -> str:
    """One batch script that runs _proxy_runner.py over *run_dir* for one phase, on
    *host*'s scheduler, from the ``mimir`` package under *mimir_parent*; *after_ok* is
    the job it waits for."""
    argv = launch_argv(_OPT_RUNNER, "--run-dir", run_dir, *st.argv(), parent=mimir_parent)
    if phase != "all":
        argv += ["--phase", phase]
    return _node_script(st, place, argv, job_name=job_name, log_file=log_file, host=host,
                        python_executable=python_executable, after_ok=after_ok)


def _node_script(
    st: Store, place: dict, argv: list[str], *, job_name: str, log_file: str, host: str,
    python_executable: str, after_ok: str = "",
) -> str:
    """One batch script for *host*'s scheduler that runs MIMIR's *argv* on the node, in the
    proxy's root, under the node's own Python; *after_ok* is the job it waits for."""
    lines = batch_header_lines(
        scheduler=scheduler_for(host),
        job_name=job_name,
        partition=place["partition"],
        cpus_per_task=place["cpus_per_task"],
        wall_time=place["wall_time"],
        mem=place["mem"],
        log_file=log_file,
        gpus=place.get("gpus", 0),
        account=place.get("account", ""),
        ntasks=place.get("ntasks", 1),
        constraint=place.get("constraint", ""),
        nodelist=place.get("nodelist", ""),
        exclusive=place.get("exclusive", False),
        comment=place.get("comment", ""),
        after_ok=after_ok,
    )
    # MIMIR starts on the node, so the interpreter is chosen there: the server's own may
    # be a venv the node's OS cannot run.
    return "\n".join(
        lines + ["", *st.script_lines()]
        + node_python_lines(explicit=python_executable)
        + ['[ -n "$_MIMIR_PY" ] || { echo "[proxy] no Python >= 3.10 runs on this node: '
           'load one in the job environment (module load ...) or register the proxy with '
           'python_executable" >&2; exit 127; }',
           '"$_MIMIR_PY" ' + shlex.join(argv), ""]) + "\n"


def submit_eval(
    st: Store,
    partition: str,
    proxy_name: str = "",
    background: bool = False,
    gpus: int = 0,
    cpus_per_task: int = 8,
    mem: str = "32G",
    wall_time: str = "04:00:00",
    account: str = "",
    job_name: str = "proxy_opt",
    target: dict | None = None,
    comment: str = "",
    axis: str = "",
    build_partition: str = "",
    build_constraint: str = "",
    build_cpus_per_task: int = 0,
    build_mem: str = "",
    build_wall_time: str = "",
    build_gpus: int = 0,
    scheduler: str = "",
    beyond_ceiling: str = "",
) -> dict:
    """Submit an optimization run as one batch job, or two (build, then run) with a build partition.

    *background* is accepted and ignored: a submission is always detached.
    """
    host, refusal = _resolve_scheduler(scheduler)
    if refusal:
        return refusal
    # Before the run is prepared, so a refusal leaves no run behind: the build's own
    # partition is the call's or the registration's.
    named = proxy_name
    registered_build = ((st.load_registry() or {}).get(named) or {}).get("build_partition", "")
    refusal, notice, mimir_parent = _node_side(st,
        host, [partition, build_partition or registered_build])
    if refusal:
        return refusal
    cfg, error, run_dir = prepare_run(st, proxy_name, axis, beyond_ceiling=beyond_ceiling)
    if error:
        return error
    name       = cfg["proxy_name"]
    log_file   = run_log_path(run_dir)
    run_place = placement.run_placement(
        partition=partition, gpus=gpus, cpus_per_task=cpus_per_task, mem=mem,
        wall_time=wall_time, account=account, comment=comment, **(target or {}),
    )

    # Resolving the build's placement needs the registry entry (its standing
    # build_* metadata) and the suite (whether there is anything to build at all).
    # Neither is fatal if missing — prepare_run has already established the session
    # is sound — so a lookup that comes up empty simply means one job.
    reg, _reg_err = st.load_registry_or_err()
    entry = (reg or {}).get(name, {}) if not _reg_err else {}
    suite = st.load_suite(cfg.get("benchmark_name", "")) or {}
    has_build = bool(build_mod.builds_for(reg or {}, suite, name, entry)) if entry else False
    build_place = placement.resolve_build(
        entry, run_place,
        build_partition=build_partition, build_constraint=build_constraint,
        build_cpus_per_task=build_cpus_per_task, build_mem=build_mem,
        build_wall_time=build_wall_time, build_gpus=build_gpus,
    ) if has_build else None

    # prepare_run already wrote the full config (convergence included); only the
    # placement is the batch job's own, so merge it in rather than rewriting the file.
    update_run_config(run_dir, {
        "partition": partition,
        "placement": {"run": run_place, "build": build_place},
    })

    payload: dict = {
        "run_dir":        run_dir,
        "batch_script":   os.path.join(run_dir, "batch_script.sh"),
        "log":            log_file,
        "proxy_name":     name,
        "benchmark_name": cfg["benchmark_name"],
    }

    build_job_id = None
    if build_place is not None:
        build_log = _build_log_stdout_path(run_dir)
        build_script = _runner_script(
            st, build_place, job_name=f"{job_name}_build"[:60], log_file=build_log,
            run_dir=run_dir, phase="build", host=host, mimir_parent=mimir_parent,
            python_executable=cfg.get("python_executable", ""),
        )
        build_job_id, error = submit_batch(
            run_dir, build_script,
            local_alternative="proxy_eval(op='run', confirm=True)",
            script_name="build_batch_script.sh", id_file="build_slurm_job_id",
            host=host,
        )
        if error:
            return error
        payload.update({
            "build_job_id":     build_job_id,
            "build_partition":  build_place["partition"],
            "build_batch_script": os.path.join(run_dir, "build_batch_script.sh"),
            "build_log":        build_log,
        })

    script = _runner_script(
        st, run_place, job_name=job_name, log_file=log_file, run_dir=run_dir,
        python_executable=cfg.get("python_executable", ""),
        phase="run" if build_place is not None else "all", host=host,
        mimir_parent=mimir_parent,
        after_ok=str(build_job_id) if build_job_id is not None else "",
    )
    job_id, error = submit_batch(
        run_dir, script,
        local_alternative="proxy_eval(op='run', confirm=True)",
        host=host,
    )
    if error:
        # The build is already queued and would compile for a run that will never
        # exist. Cancelling it is the only thing between this failure and a node
        # spending an hour on work nobody will read.
        if build_job_id is not None:
            cancel_err = cancel_batch_job(build_job_id, host=host)
            error["hint"] = (
                (error.get("hint", "") + " ") if error.get("hint") else ""
            ) + (f"The build job {build_job_id} could not be cancelled "
                 f"({cancel_err}) — cancel it by hand." if cancel_err
                 else f"The already-submitted build job {build_job_id} was cancelled.")
        return error
    update_opt_active_link(st, name, run_dir)

    payload["slurm_job_id"] = job_id
    if build_job_id is not None and build_place is not None:
        payload["note"] = (
            f"Build job {build_job_id} submitted to '{build_place['partition']}'; "
            f"run job {job_id} submitted to '{partition}' and held until the build "
            f"succeeds. A failed build kills the run job instead of leaving it queued."
        )
    else:
        payload["note"] = f"{scheduler_for(host).label} job {job_id} submitted to '{partition}'."
    if notice:
        payload["node_view"] = notice
    # Attached whatever *background* said. It distinguishes "wait for it here" from
    # "detach it" for the local run, and a submission has no first option: the call returns
    # with the job still queued either way. Honouring the flag here only decided
    # whether anything was left watching the job — and on the False side, nothing was.
    payload["background_job"] = eval_background_descriptor(st, name, run_dir)
    return ok(with_next(payload,
                         "end your turn — you are resumed when the job finishes"))
