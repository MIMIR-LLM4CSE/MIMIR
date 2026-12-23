"""A trial on a scheduler: the plan ``node/trial.sh`` follows on the node, the job (or two,
the build on its own partition), its state, and its results read back on this host from
the store the nodes share. Nothing but a shell runs on the node; the norms, the verdict
and everything numeric are this host's."""

from __future__ import annotations

import os
import re
import shlex
import shutil

from ..cluster import shared_roots, site, submit
from ..cluster.commands import TIMEOUT_READ, TIMEOUT_SUBMIT, run_argv
from ..cluster.cpu_facts import expand_hostlist, gpus_allocated, machine_signature
from ..jobs import TERMINAL, record_terminal_state
from .config import BenchConfig
from .errors import BenchError
from .measure import reduce
from .runner import build_values, case_values, cases_of, check_argv, check_row, draw_dir, draw_row, read_text, render
from .workspace import Workspace

NODE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "node", "trial.sh")
PREFLIGHT_EXIT = 79
PREFLIGHT_MARK = "[mimir] gpu preflight"
_LOCAL_SCHEDULERS = ("slurm", "lsf")


def host_of(cfg: BenchConfig) -> str:
    """The scheduler a bench submits to: this host's own for ``slurm`` or ``lsf``, else the
    host ``target.scheduler`` names, reached over ssh."""
    wanted = cfg.target.scheduler
    if wanted in _LOCAL_SCHEDULERS:
        # The kind is a promise about the submission: "lsf" read as this host's scheduler
        # whatever it is sent an LSF bench through sbatch, and the scheduler's refusal
        # named nothing of the real cause.
        here = site.local_kind()
        if here != wanted:
            elsewhere = [h for h in site.hosts() if h and site.kind_of(h) == wanted]
            have = f"this host's scheduler is {here}" if here else "no scheduler answers on this host"
            hint = (f"Name the host that runs it instead: target.scheduler = {elsewhere[0]!r}"
                    + (f" (known {wanted} hosts: {', '.join(elsewhere)})" if len(elsewhere) > 1 else "") + "."
                    if elsewhere else
                    f"Name the login host of the {wanted} cluster as target.scheduler; "
                    "cluster_schedulers(add=...) records it.")
            raise BenchError(f"target.scheduler {wanted!r} means this host's {wanted}, and {have}.", hint=hint)
        return site.LOCAL
    if not site.valid_host(wanted):
        raise BenchError(f"target.scheduler {wanted!r} is neither slurm, lsf nor a host name")
    return wanted


def _line(*fields: object) -> str:
    return "\t".join(str(f) for f in fields)


def plan(ws: Workspace, cfg: BenchConfig, trial_dir: str, reference_dir: str, draws: int, timeout: float,
         *, build: bool, run: bool, beside: Workspace | None = None) -> list[str]:
    """The lines of a plan: the build's environment and command when *build*; when *run*, every
    case's draws, each one's outputs set aside before the next, then a check on each. With
    *beside*, the best's copy, a run of it for each draw, first at every other one."""
    lines: list[str] = []
    if build and cfg.build is not None:
        lines += [_line("env", k, shlex.quote(v)) for k, v in cfg.build.env.items()]
        lines.append(_line("build", "-", 0, ws.path(cfg.build.cwd), int(cfg.build.timeout_s),
                           shlex.join(render(cfg.build.cmd, build_values(ws)))))
    if not run:
        return lines
    for case in cases_of(cfg):
        values = case_values(ws, case, trial_dir, reference_dir)
        os.makedirs(values["trial.outputs"], exist_ok=True)
        argv = shlex.join(render(cfg.run.cmd, values))
        for k in range(max(1, draws)):
            if k:
                lines.append(_line("aside", case.name, k - 1, ws.root, 0, ""))
            turn = [_line("run", case.name, k, ws.root, int(timeout), argv)]
            if beside is not None:
                best = render(cfg.run.cmd, case_values(beside, case, os.path.join(trial_dir, "beside")))
                turn.insert(0 if k % 2 else 1, _line("beside", case.name, k, beside.root, int(timeout), shlex.join(best)))
            lines += turn
    if cfg.check is not None and cfg.check.cmd:
        last = max(1, draws) - 1
        for case in cases_of(cfg):
            # A command that reads no draw's outputs in particular runs once.
            for k in range(last + 1) if "{trial.outputs}" in cfg.check.cmd else (last,):
                at = trial_dir if k == last else draw_dir(trial_dir, k)
                argv = shlex.join(check_argv(ws, cfg, case, trial_dir, reference_dir, at))
                lines.append(_line("check", case.name, k, ws.root, int(timeout), argv))
    return lines


def _header(cfg: BenchConfig, host: str, trial_dir: str, work_dir: str, *, partition: str, gpus: int,
            after: str = "", spread: bool = True) -> list[str]:
    """A job's header; the nodes and tasks [target] asks only when it is *spread* over them."""
    t = cfg.target
    try:
        return site.scheduler_for(host).header(
            job_name=f"bench-{cfg.name}", partition=partition, cpus_per_task=t.cpus_per_task or 1,
            wall_time=t.wall_time, log_file=os.path.join(trial_dir, submit.LOG_NAME), work_dir=work_dir,
            nodes=(t.nodes or None) if spread else None, ntasks=(t.ntasks or None) if spread else None,
            mem=t.mem, gpus=gpus, constraint=t.constraint, exclusive=t.exclusive, after_ok=after)
    except ValueError as exc:
        raise BenchError(f"the [target] makes no job header: {exc}") from exc


def _send(cfg: BenchConfig, ws: Workspace, trial_dir: str, name: str, lines: list[str], *, partition: str,
          gpus: int, watcher: dict | None, after: str = "") -> dict:
    """Submit one job running *lines*: ``{"id", "host", "job_dir", "log", "plan"}``."""
    host = host_of(cfg)
    plan_path = os.path.join(trial_dir, f"{name}.plan")
    with open(plan_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    script = os.path.join(trial_dir, "trial.sh")
    shutil.copyfile(NODE_SCRIPT, script)
    command = "\n".join([*submit.gpu_preflight_lines(gpus, exit_code=PREFLIGHT_EXIT),
                         f"bash {shlex.quote(script)} {shlex.quote(trial_dir)} {shlex.quote(plan_path)}"])
    header = _header(cfg, host, trial_dir, ws.root, partition=partition, gpus=gpus, after=after, spread=name == "run")
    answer = submit.submit(host, trial_dir, command, header, partition=partition,
                           comment=f"bench {cfg.name}", reached=[ws.root, trial_dir], watcher=watcher)
    if answer.get("status") != "ok":
        raise BenchError(f"the {name} job was not submitted: {answer.get('error')}", hint=answer.get("hint", ""))
    return {"id": answer["job_id"], "host": host, "job_dir": answer["job_dir"], "log": answer["log"],
            "plan": name, **({"node_view": answer["node_view"]} if answer.get("node_view") else {})}


def start(ws: Workspace, cfg: BenchConfig, trial_dir: str, reference_dir: str, draws: int, timeout: float,
          watcher: dict, beside: Workspace | None = None) -> list[dict]:
    """Submit trial *trial_dir*'s jobs: one, or a build on its partition and the run after
    it (*beside* as for ``plan``). A build on the login node is the caller's, before this."""
    return _send_all(cfg, ws, trial_dir,
                     plan(ws, cfg, trial_dir, reference_dir, draws, timeout, build=True, run=False),
                     plan(ws, cfg, trial_dir, reference_dir, draws, timeout, build=False, run=True,
                          beside=beside), watcher)


def start_profile(ws: Workspace, cfg: BenchConfig, run_dir: str, argv: list[str], env: dict[str, str],
                  watcher: dict) -> list[dict]:
    """Submit a profile: the build, under *env* too (shell words, so that a value may extend
    the node's own), then *argv* (``profiling.on_node``), asked the trials' GPUs."""
    built = plan(ws, cfg, run_dir, "", 1, 0, build=True, run=False)
    if built:
        built[-1:-1] = [_line("env", k, v) for k, v in env.items()]
    return _send_all(cfg, ws, run_dir, built, [_line("run", "profile", 0, ws.root, 0, shlex.join(argv))], watcher)


def _send_all(cfg: BenchConfig, ws: Workspace, work_dir: str, built: list[str], ran: list[str],
              watcher: dict) -> list[dict]:
    """Submit the lines of a build and of what runs after it where [target] builds."""
    os.makedirs(work_dir, exist_ok=True)
    on, after = cfg.target.build_on, []
    if on.startswith("partition:"):
        after = [_send(cfg, ws, work_dir, "build", built, partition=on.split(":", 1)[1], gpus=0, watcher=None)]
    return [*after, _send(cfg, ws, work_dir, "run", (built if on == "node" else []) + ran,
                          partition=cfg.target.partition, gpus=cfg.target.gpus, watcher=watcher,
                          after=after[0]["id"] if after else "")]


def state(jobs: list[dict]) -> str:
    """``running`` while a job is queued or running, else ``done``, ``crashed`` (one failed)
    or ``unknown`` (the scheduler forgot one)."""
    words = []
    for job in jobs:
        found = site.job_state_on(job["id"], job["host"], TIMEOUT_READ)
        word = found.state if found is not None else "running"
        if word in TERMINAL:
            settled([job], word)
        words.append(word)
    if any(w not in TERMINAL for w in words):
        return "running"
    return "crashed" if "crashed" in words else "unknown" if "unknown" in words else "done"


def settled(jobs: list[dict], word: str) -> None:
    """Write *word* as the ending of each of *jobs* in its submission's directory, once.

    The client reads a submission as running until that word is there, and the bench's
    own watcher never asks ``cluster_job_status``, which is the other writer."""
    for job in jobs:
        record_terminal_state(str(job.get("job_dir") or ""), word)


def cancel(jobs: list[dict]) -> list[str]:
    """Cancel every job of a trial: the errors, empty when all went."""
    errors = []
    for job in jobs:
        sched = site.scheduler_for(job["host"])
        res = run_argv([sched.cancel_command, job["id"]], TIMEOUT_SUBMIT, host=job["host"])
        if res.get("status") != "ok":
            errors.append(f"job {job['id']}: {res.get('stderr') or res.get('error')}")
        else:
            settled([job], "unknown")
    return errors


def _fields(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in read_text(path).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out.setdefault(key.strip(), value.strip())
    return out


def _number(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def machine(trial_dir: str) -> dict:
    """The node's facts as ``machine.txt`` holds them, with their signature; ``gpus`` are the
    node's, ``gpus_allocated`` the job's (None when nothing states them), ``hosts`` every node
    of a job of several, whose kinds are then all in ``cpu_model``."""
    gpus = []
    nodes: list[list[str]] = []
    facts: dict[str, str] = {}
    for line in read_text(os.path.join(trial_dir, "machine.txt")).splitlines():
        key, _, value = line.partition("=")
        if key == "gpu":
            gpus.append(value.strip())
        elif key == "node":
            nodes.append(value.strip().split("|", 2))
        elif key:
            facts[key] = value.strip()
    hosts = sorted({n[0] for n in nodes} or set(expand_hostlist(facts.get("nodelist", ""))))
    kinds = sorted({n[2] for n in nodes if len(n) == 3 and n[2]}) or [facts.get("cpu_model", "")]
    model = " + ".join(kinds)
    allocated = gpus_allocated({key[len("env."):]: v for key, v in facts.items() if key.startswith("env.")})
    return {"host": facts.get("host", ""), **({"hosts": hosts} if len(hosts) > 1 else {}),
            "arch": facts.get("arch", ""), "cpu_model": model,
            "gpus": gpus, "gpus_allocated": allocated,
            "machine_signature": machine_signature(facts.get("arch", ""), {"model": model},
                                                   gpus[:allocated] if allocated else gpus)}


def ended(cfg: BenchConfig, trial_dir: str, jobs: list[dict], bench_dir: str = "") -> dict:
    """What every job says once it ended: ``node_hours``, ``machine``, ``build``, and an
    ``outcome`` (with its ``cause``) when it stopped before its plan ran."""
    results = os.path.join(trial_dir, "results")
    hours = 0.0
    for job in jobs:
        timing = _fields(os.path.join(results, f"job.{job['plan']}"))
        start_s, end_s = _number(timing.get("started")), _number(timing.get("ended"))
        if start_s is not None and end_s is not None:
            hours += max(0.0, end_s - start_s) / 3600 * (max(1, cfg.target.nodes) if job["plan"] == "run" else 1)
    record: dict = {"node_hours": round(hours, 6), "jobs": jobs}
    logs = "".join(read_text(job["log"]) for job in jobs)
    ran = os.path.isfile(os.path.join(results, "job.run"))
    # Only a line the preflight printed, and only when it stopped the job before trial.sh:
    # LSF copies the job's script into its log, preflight's echo line included.
    said = None if ran else next((line for line in logs.splitlines() if line.startswith(PREFLIGHT_MARK)), None)
    if said is not None:
        return {**record, "outcome": "gpu_preflight", "cause": said.split("] ", 1)[-1],
                "stderr_tail": said}
    if not ran:
        if not any(os.path.exists(job["log"]) for job in jobs):
            # The scheduler opens the log before the first line runs: a job with none never
            # reached its directory. The verdict that the nodes see it goes, and the
            # opposite is filed, so the next setup's doctor refuses before a job queues.
            shared_roots.forget_view(trial_dir)
            job = jobs[-1]
            shared_roots.record_unwritable(site.name_of(job["host"]), cfg.target.partition, job["log"],
                                           also=[bench_dir])
            return {**record, "outcome": "lost",
                    "cause": f"the job ended without writing its log: the compute nodes most likely do not see "
                             f"{trial_dir}. bench_setup(name={cfg.name!r}, store_dir='<a directory the nodes "
                             "write to>') moves the bench there; cluster_node_profile's paths_seen, or a short "
                             "cluster_submit with work_dir there, says which they do"}
        return {**record, "outcome": "lost", "cause": "the job ended before trial.sh wrote its results",
                "stderr_tail": logs[-2000:]}
    record["machine"] = machine(trial_dir)
    built = _fields(os.path.join(results, "build.-.0"))
    if built:
        rc = int(built.get("rc", "1"))
        spent = (_number(built.get("ended")) or 0.0) - (_number(built.get("started")) or 0.0)
        record["build"] = {"status": "ok" if rc == 0 else "timeout" if rc == 124 else "failed", "returncode": rc,
                           "duration_s": round(max(0.0, spent), 3),
                           "log": os.path.join(trial_dir, "logs", "build.log")}
        if rc:
            return {**record, "outcome": "build_failed", "cause": f"the build exited {rc}",
                    "stderr_tail": read_text(record["build"]["log"])[-2000:]}
    else:
        record["build"] = {"status": "skipped" if cfg.build is None or cfg.target.build_on == "login" else "lost"}
    return record


# What starts a program elsewhere than under the command itself, whose memory is then the
# launcher's.
_LAUNCHERS = re.compile(r"(?<![\w.-])(srun|jsrun|aprun|blaunch|mpirun|mpiexec|orterun|prun)(?![\w-])")


def launches_elsewhere(ws: Workspace, cfg: BenchConfig) -> bool:
    """Whether the run command, or a script it names, starts the program through a launcher."""
    words = shlex.split(cfg.run.cmd)
    scripts = [path for w in words if os.path.isfile(path := os.path.join(ws.root, w.replace("{bench.dir}", ws.files)))
               and os.path.getsize(path) < 512 * 1024]
    return any(_LAUNCHERS.search(text) for text in (cfg.run.cmd, *map(read_text, scripts)))


def _drawn(cfg: BenchConfig, trial_dir: str, phase: str, case: str, draws: int, memory: bool) -> dict:
    """What the *phase* (run, beside) of *case* left on the node, shaped as ``runner.run_case``
    shapes it; its peak memory only when *memory* is the program's."""
    rows: list[dict] = []
    ran: dict = {"case": case, "draws": rows, "status": "ok"}
    for k in range(max(1, draws)):
        res = _fields(os.path.join(trial_dir, "results", f"{phase}.{case}.{k}"))
        log = os.path.join(trial_dir, "logs", f"{case}.{k}.beside.log" if phase == "beside" else f"{case}.{k}.log")
        text = read_text(log)
        if not res:
            return {**ran, "status": "crashed", "cause": f"draw {k} never ran", "log": log}
        rc = int(res.get("rc", "1"))
        if rc:
            return {**ran, "status": "timeout" if rc == 124 else "crashed", "returncode": rc, "log": log,
                    "cause": f"draw {k} exited {rc}", "stderr_tail": text[-2000:]}
        wall = (_number(res.get("ended")) or 0.0) - (_number(res.get("started")) or 0.0)
        row = draw_row(cfg, text, wall, None, _number(res.get("rss_kb")) if memory else None)
        if row is None:
            return {**ran, "status": "no_time", "log": log, "stderr_tail": text[-2000:],
                    "cause": f"run.time.regex found no time in draw {k}'s output"}
        rows.append(row)
    return ran


def collect(ws: Workspace, cfg: BenchConfig, trial_dir: str, jobs: list[dict], draws: int,
            bench_dir: str = "", paired: bool = False) -> dict:
    """What the jobs left: ``build``, ``cases`` and ``checks`` shaped as a run here shapes
    them, ``machine``, ``node_hours``, and when *paired* what the best gave ``beside`` it, or
    why nothing (``unpaired``); ``outcome`` gpu_preflight or lost when a job ended before its
    plan did."""
    record = ended(cfg, trial_dir, jobs, bench_dir)
    if "outcome" in record:
        return record
    results = os.path.join(trial_dir, "results")
    memory = not launches_elsewhere(ws, cfg)
    cases = [_drawn(cfg, trial_dir, "run", case.name, draws, memory) for case in cases_of(cfg)]
    if failed := next((ran for ran in cases if ran["status"] != "ok"), None):
        return {**record, "cases": cases[:cases.index(failed) + 1], "outcome": failed["status"],
                "cause": f"{failed['case']}: {failed['cause']}", "stderr_tail": failed.get("stderr_tail", "")}
    if paired:
        best = [_drawn(cfg, trial_dir, "beside", case.name, draws, memory) for case in cases_of(cfg)]
        failed = next((ran for ran in best if ran["status"] != "ok"), None)
        if failed:
            record["unpaired"] = f"the best did not run beside it ({failed['case']}: {failed['cause']})"
        else:
            values, series = reduce(best)
            record["beside"] = {"values": values, "draws": series}
    checks = []
    if cfg.check is not None and cfg.check.cmd:
        for case in cases_of(cfg):
            for k in range(max(1, draws)):
                # The node skips the check of a draw that wrote what the one before did.
                if (res := _fields(os.path.join(results, f"check.{case.name}.{k}"))) or k == max(1, draws) - 1:
                    log = os.path.join(trial_dir, "logs", f"{case.name}.{k}.check.log")
                    checks.append({**check_row(case.name, int(res.get("rc", "1")) if res else 1, log), "draw": k})
    return {**record, "cases": cases, "checks": checks, "outcome": "ran"}
