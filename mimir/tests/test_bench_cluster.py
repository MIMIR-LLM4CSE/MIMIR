"""A bench on a scheduler: trial.sh on a node with nothing but a shell, the GPU preflight,
and a campaign through submitted jobs, settled when they end."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mimir.evals import same_code
from mimir.shared import exec_seals
from mimir.shared.atomic import read_json
from mimir.shared.bench import campaign, cluster
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore
from mimir.shared.cluster import cpu_facts, shared_roots, submit
from mimir.shared.cluster.schedulers import JobState, Lsf
from mimir.shared.jobs import SLURM_STATE, recorded_terminal_state
from mimir.shared.paths.state import workspace_id
from mimir.tests.support.scheduler import local_slurm

# What trial.sh may call on a node; nothing else is on the PATH it runs with.
NODE_TOOLS = ("bash", "sh", "date", "grep", "sed", "hostname", "uname", "mkdir", "rm", "tail", "basename",
              "timeout", "cat", "echo", "mv", "dirname", "diff")


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _node_bin(tmp: str) -> str:
    """A directory holding only the node tools, as links."""
    bin_dir = os.path.join(tmp, "node-bin")
    os.makedirs(bin_dir)
    for tool in NODE_TOOLS:
        found = shutil.which(tool)
        if found:
            os.symlink(found, os.path.join(bin_dir, tool))
    return bin_dir


class TrialScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = os.path.join(self.tmp, "trial")
        os.makedirs(self.dir)

    def run_plan(self, lines: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
        plan = os.path.join(self.dir, "run.plan")
        _write(plan, "\n".join(lines) + "\n")
        path = _node_bin(self.tmp)
        return subprocess.run(["bash", cluster.NODE_SCRIPT, self.dir, plan], capture_output=True, text=True,
                              env={"PATH": path, "HOME": self.tmp, **(env or {})}, timeout=60)

    def results(self, name: str) -> dict:
        with open(os.path.join(self.dir, "results", name)) as fh:
            return dict(line.split("=", 1) for line in fh.read().split())

    def test_it_runs_with_no_python_and_records_each_step(self) -> None:
        self.assertNotIn("python", open(cluster.NODE_SCRIPT).read())
        step = shlex.join(["sh", "-c", "echo Elapsed: 1.25 s; echo \"$GREETING\""])
        res = self.run_plan([
            "env\tGREETING\t'hello there'",
            f"build\t-\t0\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'echo built'])}",
            f"run\tsmall\t0\t{self.tmp}\t60\t{step}",
            f"run\tsmall\t1\t{self.tmp}\t60\t{step}",
            f"check\tsmall\t0\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'echo l2_rel=0.0'])}",
        ])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.results("build.-.0")["rc"], "0")
        self.assertEqual(self.results("run.small.1")["rc"], "0")
        with open(os.path.join(self.dir, "logs", "small.0.log")) as fh:
            self.assertEqual(fh.read(), "Elapsed: 1.25 s\nhello there\n")
        with open(os.path.join(self.dir, "machine.txt")) as fh:
            self.assertIn("arch=", fh.read())
        self.assertEqual(self.results("job.run").get("stopped"), "")

    def test_a_failed_run_stops_the_plan(self) -> None:
        self.run_plan([
            f"run\tsmall\t0\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'exit 3'])}",
            f"run\tsmall\t1\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'true'])}",
        ])
        self.assertEqual(self.results("run.small.0")["rc"], "3")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "results", "run.small.1")))
        self.assertEqual(self.results("job.run")["stopped"], "run.small.0")

    def test_each_different_answer_is_set_aside_and_checked(self) -> None:
        out, seen = os.path.join(self.dir, "outputs", "small"), os.path.join(self.tmp, "seen")
        lines = []
        for k, text in enumerate(("same", "same", "other", "same")):
            lines += [f"aside\tsmall\t{k - 1}\t{self.tmp}\t0\t"] if k else []
            lines.append(f"run\tsmall\t{k}\t{self.tmp}\t60\t"
                         + shlex.join(["sh", "-c", f"test ! -e {out}/f && mkdir -p {out} && echo {text} > {out}/f"]))
        for k in range(4):
            at = out if k == 3 else os.path.join(self.dir, "draws", str(k), "outputs", "small")
            lines.append(f"check\tsmall\t{k}\t{self.tmp}\t60\t{shlex.join(['sh', '-c', f'cat {at}/f >> {seen}'])}")
        self.run_plan(lines)
        self.assertEqual(self.results("job.run")["stopped"], "")
        with open(seen) as fh:
            self.assertEqual(fh.read().split(), ["same", "other", "same"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "results", "check.small.1")))

    def facts(self, launcher: str, body: str, env: dict) -> dict:
        """The machine read back from a job of two nodes whose *launcher* does *body*."""
        extra = os.path.join(self.tmp, "launchers")
        _write(os.path.join(extra, launcher), "#!/bin/bash\n" + body)
        os.chmod(os.path.join(extra, launcher), 0o755)
        res = self.run_plan([], {"PATH": f"{extra}:{os.path.join(self.tmp, 'node-bin')}", **env})
        self.assertEqual(res.returncode, 0, res.stderr)
        return cluster.machine(self.dir)

    def test_every_node_of_a_job_gives_its_facts(self) -> None:
        said = 'echo "node=n1|x86_64|Kind A"; echo "node=n2|x86_64|Kind B"\n'
        slurm = self.facts("srun", said, {"SLURM_JOB_NUM_NODES": "2", "SLURM_JOB_NODELIST": "n[1-2]"})
        self.assertEqual((slurm["hosts"], slurm["cpu_model"]), (["n1", "n2"], "Kind A + Kind B"))
        shutil.rmtree(os.path.join(self.tmp, "node-bin"))
        lsf = self.facts("blaunch", '[ "$1 $2" = "-z n1 n2" ] || exit 1\n' + said, {"LSB_MCPU_HOSTS": "n1 4 n2 4"})
        self.assertEqual(lsf["machine_signature"], slurm["machine_signature"])

    def test_nodes_whose_launcher_fails_are_named_at_least(self) -> None:
        held = self.facts("srun", "exit 1\n", {"SLURM_JOB_NUM_NODES": "2", "SLURM_JOB_NODELIST": "n[1-2]"})
        self.assertEqual(held["hosts"], ["n1", "n2"])
        self.assertNotIn("+", held["cpu_model"])

    def test_a_step_reading_stdin_does_not_eat_the_plan(self) -> None:
        self.run_plan([
            f"run\tsmall\t0\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'cat > /dev/null'])}",
            f"run\tsmall\t1\t{self.tmp}\t60\t{shlex.join(['sh', '-c', 'true'])}",
        ])
        self.assertEqual(self.results("run.small.1")["rc"], "0")


# The job's environment, the GPUs nvidia-smi lists on its node, then what gpus_allocated
# reads and whether a job asking for one goes on.
ALLOCATIONS = (
    ("a device given", {"CUDA_VISIBLE_DEVICES": "0"}, 4, 1, True),
    ("two given", {"CUDA_VISIBLE_DEVICES": "0,GPU-5f"}, 4, 2, True),
    ("set and empty", {"CUDA_VISIBLE_DEVICES": ""}, 4, 0, False),
    ("minus one", {"CUDA_VISIBLE_DEVICES": "-1"}, 4, 0, False),
    ("Slurm's word for none", {"CUDA_VISIBLE_DEVICES": "NoDevFiles"}, 4, 0, False),
    ("AMD devices", {"ROCR_VISIBLE_DEVICES": "0,1"}, 0, 2, True),
    ("one variable of two names some", {"CUDA_VISIBLE_DEVICES": "", "ROCR_VISIBLE_DEVICES": "0"}, 0, 1, True),
    ("Slurm's count", {"SLURM_JOB_ID": "7", "SLURM_GPUS_ON_NODE": "2"}, 4, 2, True),
    ("Slurm's list", {"SLURM_JOB_ID": "7", "SLURM_JOB_GPUS": "0,1,3"}, 4, 3, True),
    ("a Slurm job stating none", {"SLURM_JOB_ID": "7"}, 4, 0, False),
    ("nothing stated, GPUs on the node", {"LSB_JOBID": "7"}, 4, None, True),
    ("nothing stated, no GPU seen", {"LSB_JOBID": "7"}, 0, None, False),
)


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.bin, True)

    def run_lines(self, env: dict, on_node: int = 0, gpus: int = 1) -> subprocess.CompletedProcess:
        smi = os.path.join(self.bin, "nvidia-smi")
        _write(smi, "#!/bin/sh\n" + "".join(f"echo 'GPU {k}: card'\n" for k in range(on_node)))
        os.chmod(smi, 0o755)
        script = "\n".join([*submit.gpu_preflight_lines(gpus), "echo ran"])
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={"PATH": f"{self.bin}:{os.environ['PATH']}", **env}, timeout=30)

    def test_the_shell_and_python_read_an_allocation_alike(self) -> None:
        for what, env, on_node, allocated, goes_on in ALLOCATIONS:
            with self.subTest(what):
                self.assertEqual(cpu_facts.gpus_allocated(env), allocated)
                res = self.run_lines(env, on_node)
                self.assertEqual((res.returncode, res.stdout.strip()), (0, "ran") if goes_on else (79, ""), res.stderr)
                self.assertEqual("not verified" in res.stderr, allocated is None and goes_on)
                self.assertEqual(cluster.PREFLIGHT_MARK in res.stderr, not goes_on)

    def test_a_job_holding_fewer_than_asked_says_how_many(self) -> None:
        res = self.run_lines({"CUDA_VISIBLE_DEVICES": "0"}, 4, gpus=2)
        self.assertEqual(res.returncode, 79)
        self.assertIn("[mimir] gpu preflight: 2 GPU(s) asked, 1 allocated", res.stderr)

    def test_no_gpu_asked_adds_nothing(self) -> None:
        self.assertEqual(submit.gpu_preflight_lines(0), [])


class MachineTests(unittest.TestCase):
    def machine(self, text: str) -> dict:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        _write(os.path.join(tmp, "machine.txt"), "host=n1\narch=x86_64\ngpu=card\ngpu=card\n" + text)
        return cluster.machine(tmp)

    def test_the_node_s_gpus_are_not_the_job_s(self) -> None:
        self.assertEqual(self.machine("env.CUDA_VISIBLE_DEVICES=0\n")["gpus_allocated"], 1)
        self.assertEqual(self.machine("env.CUDA_VISIBLE_DEVICES=\n")["gpus_allocated"], 0)
        unstated = self.machine("")
        self.assertIsNone(unstated["gpus_allocated"])
        self.assertEqual(unstated["gpus"], ["card", "card"])


SOLVER = """\
import os, sys
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
os.makedirs(sys.argv[1], exist_ok=True)
print("Elapsed:", float(cfg["cost"]) * float(os.environ.get("NODE_SLOWNESS", "1")), "s")
"""


class _FakeScheduler:
    """sbatch or bsub run at once: the job script under bash, its output where its header says."""

    def __init__(self, env: dict) -> None:
        self.env = env
        self.next_id = 500
        self.scripts: list[str] = []
        # LSF's way: the log opens with the job's own script, under "Your job looked like:".
        self.echo_script = False

    def send(self, host: str, script: str, hint: str) -> tuple[str, dict | None]:
        self.next_id += 1
        job_id = str(self.next_id)
        self.scripts.append(script)
        log = re.search(r"^#(?:SBATCH --output=|BSUB -oo? )(\S+)", script, re.M).group(1).replace("%j", job_id)
        log = log.replace("%J", job_id)
        ran = subprocess.run(["bash", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, env={**os.environ, **self.env}, timeout=120)
        with open(log, "w") as fh:
            if self.echo_script:
                fh.write(f"Your job looked like:\n\n{script}\n\nThe output (if any) follows:\n\n")
            fh.write(ran.stdout)
        return job_id, None


class ClusterCampaignTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.real = os.path.join(tmp, "real")
        _write(os.path.join(self.real, "solve.py"), SOLVER)
        self.kernel("2.0")
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(tmp, "benches"),
                                           "MIMIR_STATE_DIR": os.path.join(tmp, "state")})
        env.start()
        self.addCleanup(env.stop)
        local_slurm(self)
        self.sched = _FakeScheduler({"CUDA_VISIBLE_DEVICES": "0"})
        for target, fake in ((submit, self.sched.send),):
            patcher = mock.patch.object(target, "send", fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        state = mock.patch("mimir.shared.cluster.site.job_state_on", return_value=JobState("done"))
        state.start()
        self.addCleanup(state.stop)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{workspace_id(os.path.realpath(self.real))}-kern")

    def kernel(self, cost: str) -> None:
        _write(os.path.join(self.real, "src", "kernel.txt"), f"cost={cost}\nscale=1\n")

    def fields(self, **target) -> dict:
        return {"name": "kern", "code": {"paths": ["src/"]},
                "run": {"cmd": f"{sys.executable} solve.py {{trial.outputs}}", "repeat": 3,
                        "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
                "target": {"scheduler": "slurm", "partition": "gpu", "gpus": 1, "wall_time": "00:10:00", **target},
                "budget": {"max_trials": 5},
                "goal": {"minimize": "time_s"}}

    def settled_trial(self, note: str, slowness: str = "1") -> dict:
        """A trial whose job runs on a node *slowness* times slower than the baseline's."""
        self.sched.env["NODE_SLOWNESS"] = slowness
        campaign.try_trial(self.store, "kern", note)
        return campaign.status(self.store, "kern", "trial")

    def open_paired(self, **target) -> "campaign.Bench":
        campaign.setup(self.store, self.real, "kern", fields=self.fields(pair=True, **target))
        campaign.status(self.store, "kern", "trial")
        return campaign.Bench.open(self.store, "kern")

    def test_the_best_runs_by_turns_in_each_trial_s_job(self) -> None:
        b = self.open_paired()
        same = self.settled_trial("nothing changed, on a faster node", "0.9")
        self.assertEqual((same["verdict"], same["kind"], same["delta_pct"], same["beside"]),
                         ("reject", "within_margin", 0.0, 1.8), same)
        with open(os.path.join(b.trial_dir(1), "run.plan")) as fh:
            turns = [line.split("\t")[0] for line in fh if line.split("\t")[0] in ("run", "beside")]
        self.assertEqual(turns, ["run", "beside", "beside", "run", "run", "beside"])
        self.assertFalse(os.path.exists(os.path.join(b.trial_dir(1), "beside", "outputs")))

    def test_a_gain_on_a_slower_node_is_kept_and_read_on_the_start_s_scale(self) -> None:
        b = self.open_paired()
        self.kernel("1.9")
        kept = self.settled_trial("5 % faster", "1.2")
        self.assertEqual((kept["verdict"], kept["delta_pct"]), ("accept", -5.0), kept)
        self.assertAlmostEqual(kept["best"]["on_start"], 1.9, places=5)
        self.kernel("1.71")
        again = self.settled_trial("10 % more", "0.8")
        self.assertEqual((again["verdict"], again["delta_pct"]), ("accept", -10.0), again)
        self.assertAlmostEqual(campaign.campaign_gain(b, b.campaign(), b.best())["gain_pct"], 14.5, places=2)

    def test_a_best_that_cannot_run_beside_leaves_its_own_record_to_judge(self) -> None:
        b = self.open_paired()
        os.remove(os.path.join(b.trial_dir(0), "version", "solve.py"))
        self.kernel("1.0")
        lone = self.settled_trial("faster")
        self.assertEqual(lone["verdict"], "accept", lone)
        self.assertIn("does not run beside", str(lone["warnings"]))
        self.assertNotIn("beside", lone)
        shutil.rmtree(os.path.join(b.trial_dir(1), "version"))
        self.kernel("0.5")
        submitted = campaign.try_trial(self.store, "kern", "faster still")
        self.assertIn("no copy of it was kept", str(submitted["warnings"]))

    def test_the_last_checks_are_one_job_read_once_it_ends(self) -> None:
        self.open_paired()
        self.kernel("1.8")
        self.assertEqual(self.settled_trial("10 % faster")["verdict"], "accept")
        self.sched.env["NODE_SLOWNESS"] = "2"
        ended = campaign.decide(self.store, "kern", "end")
        self.assertEqual(ended["final"]["state"], "running", ended)
        self.assertEqual(ended["background_job"]["status_op"]["args"]["what"], "final")
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual(b.active(), "")
        read = campaign.status(self.store, "kern", "final")
        rows = {r["check"]: r for r in read["checks"]}
        self.assertEqual((read["state"], rows["gain"]["status"], read["gain_pct"]), ("done", "ok", 10.0), read)
        self.assertEqual(rows["memory"]["status"], "not run")
        self.assertFalse(os.path.isdir(os.path.join(b.trial_dir(1, b.last()), "version")))
        self.assertEqual(campaign.status(self.store, "kern", "final"), read)

    def test_the_last_checks_job_can_be_stopped(self) -> None:
        self.open_paired()
        self.kernel("1.8")
        self.settled_trial("10 % faster")
        campaign.decide(self.store, "kern", "end")
        with mock.patch("mimir.shared.bench.cluster.cancel", return_value=[]) as cancelled:
            stopped = campaign.decide(self.store, "kern", "stop")
        self.assertEqual((stopped["stopped"], cancelled.call_count), ("final", 1))
        self.assertEqual({r["status"] for r in campaign.status(self.store, "kern", "final")["checks"]}, {"not run"})

    def test_the_same_code_tried_again_is_never_kept_beside_the_best(self) -> None:
        self.open_paired()
        self.sched.env["NODE_SLOWNESS"] = "0.9"
        with contextlib.redirect_stdout(io.StringIO()) as said:
            rows = same_code.measure(self.store, "kern", 2, 0.0)
        self.assertEqual([(r["verdict"], r["beside"]) for r in rows], [("reject", True)] * 2, said.getvalue())

    def test_a_kept_gain_of_noise_is_judged_out_and_the_next_still_runs_beside(self) -> None:
        self.open_paired()
        self.kernel("1.8")
        self.assertEqual(self.settled_trial("faster")["verdict"], "accept")
        campaign.decide(self.store, "kern", "judge", 1, "not worth it")
        self.assertIn("beside", self.settled_trial("again"))

    def test_a_job_too_short_for_both_runs_the_trial_alone(self) -> None:
        b = self.open_paired(wall_time="00:01:00")
        path = os.path.join(b.trial_dir(0), "trial.json")
        held = read_json(path)
        held["cases"][0]["draws"][0]["wall_s"] = 40.0
        _write(path, json.dumps(held))
        self.assertIn("wall_time", str(campaign.try_trial(self.store, "kern", "x")["warnings"]))

    def test_a_modest_gain_timed_on_another_node_says_so(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        campaign.status(self.store, "kern", "trial")
        b = campaign.Bench.open(self.store, "kern")
        path = os.path.join(b.trial_dir(0), "machine.json")
        _write(path, json.dumps({**read_json(path), "host": "another"}))
        self.kernel("1.9")
        self.assertIn("pair = true", str(self.settled_trial("5 % faster")["warnings"]))

    def test_nodes_and_tasks_are_asked_of_both_schedulers(self) -> None:
        fields = self.fields(nodes=2, ntasks=8, cpus_per_task=4)
        fields["target"]["build_on"] = "partition:build"
        fields["build"] = {"cmd": "true"}
        campaign.setup(self.store, self.real, "kern", fields=fields)
        build, run = self.sched.scripts
        self.assertNotIn("--nodes=2", build)
        self.assertIn("#SBATCH --nodes=2", run)
        self.assertIn("#SBATCH --ntasks=8", run)
        lsf = Lsf.header(job_name="j", partition="q", cpus_per_task=4, wall_time="01:00:00", log_file="/l",
                                    work_dir="/w", nodes=2, ntasks=8, mem="", gpus=0, constraint="", exclusive=False,
                                    after_ok="")
        self.assertIn("#BSUB -n 32", lsf)
        self.assertIn('#BSUB -R "span[ptile=16]"', lsf)

    def test_a_target_that_contradicts_itself_is_refused(self) -> None:
        for target in ({"nodes": 2, "ntasks": 1}, {"nodes": -1}, {"scheduler": "local", "pair": True}):
            with self.subTest(target), self.assertRaises(BenchError):
                campaign.setup(self.store, self.real, "kern", fields=self.fields(**target))

    def test_a_launcher_s_memory_is_not_the_program_s(self) -> None:
        fields = self.fields()
        fields["check"] = {"metrics": {"peak_rss_mb": {"of_baseline": 1.1}}}
        _write(os.path.join(self.real, "go.sh"), "mpirun -n 4 ./solve\n")
        fields["run"]["cmd"] = "bash go.sh"
        answer = campaign.setup(self.store, self.real, "kern", fields=fields)
        self.assertEqual((answer["status"], answer["stopped_at"]), ("error", "doctor"), answer)
        self.assertIn("launcher", str(answer))

    def test_a_kind_this_host_does_not_run_is_refused_with_the_reason(self) -> None:
        # "lsf" meant this host's LSF, this host runs Slurm, and the bench went
        # through sbatch, whose refusal ("Please provide a valid comment") named nothing.
        answer = campaign.setup(self.store, self.real, "kern", fields=self.fields(scheduler="lsf"))
        self.assertEqual(answer["status"], "error", answer)
        text = str(answer)
        self.assertIn("this host's scheduler is slurm", text)
        self.assertIn("target.scheduler", text)
        self.assertEqual(self.sched.scripts, [])

    def test_the_baseline_and_a_trial_are_jobs_settled_when_they_end(self) -> None:
        started = campaign.setup(self.store, self.real, "kern", fields=self.fields())
        self.assertEqual((started["status"], started["state"]), ("ok", "running"), started)
        cid = campaign.Bench.open(self.store, "kern").active()
        self.assertEqual(started["background_job"]["status_op"],
                         {"tool": "bench_status",
                          "args": {"name": "kern", "what": "trial", "trial": 0, "campaign": cid}})
        self.assertIn("#SBATCH --partition=gpu", self.sched.scripts[0])
        self.assertIn("gpu preflight", self.sched.scripts[0])
        with self.assertRaises(BenchError):
            campaign.try_trial(self.store, "kern", "too early")
        settled = campaign.status(self.store, "kern", "trial")
        self.assertEqual((settled["status"], settled["state"]), ("ok", "done"), settled)
        self.assertEqual(settled["baseline"]["value"], 2.0)
        self.assertEqual(settled["machine"]["gpus_allocated"], 1)
        self.assertEqual(campaign.status(self.store, "kern", "trial", trial=0)["state"], "done")
        self.kernel("1.0")
        pending = campaign.try_trial(self.store, "kern", "faster")
        self.assertEqual(pending["state"], "running")
        judged = campaign.status(self.store, "kern", "trial")
        self.assertEqual((judged["verdict"], judged["kind"], judged["state"]), ("accept", "improved", "done"))
        rows = campaign.status(self.store, "kern", "trials")["trials"]
        self.assertGreater(rows[1]["node_hours"], 0)

    def test_a_rebaseline_on_a_node_is_settled_as_the_base_when_its_job_ends(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        campaign.status(self.store, "kern", "trial")
        pending = campaign.try_trial(self.store, "kern", "", rebaseline=True)
        self.assertEqual(pending["state"], "running")
        settled = campaign.status(self.store, "kern", "trial")
        self.assertEqual((settled["verdict"], settled["kind"], settled["state"]), ("baseline", "rebaseline", "done"))
        b = campaign.Bench.open(self.store, "kern")
        self.assertEqual((b.campaign().get("base"), b.campaign().get("pending"), b.best()["trial"]), (1, None, 1))

    def test_a_slower_command_on_the_nodes_is_put_back_when_its_job_ends(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        self.assertFalse(campaign.status(self.store, "kern", "trial").get("warnings"))
        before = campaign.status(self.store, "kern", "config")["text"]
        _write(os.path.join(self.real, "slow.py"), SOLVER + 'print("Elapsed: 9.0 s")\nopen("extra.csv", "w").write("1")\n')
        fields = self.fields()
        fields["run"]["cmd"] = f"{sys.executable} slow.py {{trial.outputs}}"
        self.assertEqual(campaign.setup(self.store, self.real, "kern", fields=fields)["state"], "running")
        settled = campaign.status(self.store, "kern", "trial")
        self.assertEqual((settled["verdict"], settled["kind"]), ("reject", "regressed"), settled)
        self.assertEqual(campaign.status(self.store, "kern", "config")["text"], before)
        campaign.decide(self.store, "kern", "end")
        campaign.setup(self.store, self.real, "kern", fields=fields)
        said = campaign.status(self.store, "kern", "trial")["warnings"]
        self.assertTrue(any("extra.csv" in w for w in said), said)

    def test_a_baseline_on_a_node_is_held_to_its_own_spread(self) -> None:
        _write(os.path.join(self.real, "solve.py"), SOLVER + (
            "import numpy as np\nlater = 1 if os.path.isdir(os.path.join(sys.argv[1], '..', '..', 'draws')) else -1\n"
            "np.save(os.path.join(sys.argv[1], 'f.npy'), np.arange(1.0, 9.0) * (1 + 1e-6 * later))\n"))
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        settled = campaign.status(self.store, "kern", "trial")
        self.assertEqual((settled["status"], settled["state"]), ("ok", "done"), settled)
        plan = os.path.join(campaign.Bench.open(self.store, "kern").trial_dir(0), "run.plan")
        with open(plan) as fh:
            self.assertEqual(sum(line.startswith("aside\t") for line in fh), 2)
        campaign.try_trial(self.store, "kern", "the same code")
        judged = campaign.status(self.store, "kern", "trial")
        self.assertNotEqual(judged["kind"], "check_failed", judged)

    def test_a_job_without_its_gpu_stops_the_setup_with_the_reason(self) -> None:
        self.sched.env = {"CUDA_VISIBLE_DEVICES": ""}
        self.sched.echo_script = True
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        settled = campaign.status(self.store, "kern", "trial", trial=0)
        self.assertEqual((settled["status"], settled["state"], settled["stopped_at"]), ("error", "crashed", "run"))
        self.assertIn("1 GPU(s) asked, 0 allocated", settled["error"])
        self.assertIn("GPU request", settled["hint"])
        self.assertEqual(campaign.status(self.store, "kern", "trial", trial=0), settled)

    def test_a_log_that_copies_the_script_is_not_read_as_a_preflight_stop(self) -> None:
        # LSF copied the script into the log, preflight's echo line with it, and
        # a baseline that ran both cases was settled as "1 GPU(s) asked, $_mimir_gpus allocated".
        self.sched.echo_script = True
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        settled = campaign.status(self.store, "kern", "trial", trial=0)
        self.assertEqual((settled["status"], settled["state"]), ("ok", "done"), settled)
        self.assertEqual(settled["baseline"]["value"], 2.0)

    def test_gpus_nothing_stated_are_said_unverified_on_the_baseline_and_a_trial(self) -> None:
        self.sched.env = {}
        smi = os.path.join(os.path.dirname(self.real), "bin", "nvidia-smi")
        _write(smi, "#!/bin/sh\n[ \"$1\" = -L ] && echo 'GPU 0: card' || echo card\n")
        os.chmod(smi, 0o755)
        clean = {k: v for k, v in os.environ.items() if k not in cpu_facts.GPU_VISIBILITY_VARS and not k.startswith("SLURM_")}
        with mock.patch.dict(os.environ, {**clean, "PATH": f"{os.path.dirname(smi)}:{os.environ['PATH']}"}, clear=True):
            campaign.setup(self.store, self.real, "kern", fields=self.fields())
            baseline = campaign.status(self.store, "kern", "trial")
            self.kernel("1.0")
            campaign.try_trial(self.store, "kern", "faster")
            trial = campaign.status(self.store, "kern", "trial")
        self.assertEqual(trial["verdict"], "accept", trial)
        for answer in (baseline, trial):
            self.assertTrue(any("GPUs are not verified: 1 asked, the node shows 1" in w for w in answer["warnings"]), answer)
            self.assertNotIn("gpus_allocated", answer["machine"])

    def test_a_job_that_left_no_log_says_the_nodes_may_not_see_the_store(self) -> None:
        self.sched.send = lambda host, script, hint: ("777", None)
        with mock.patch.object(submit, "send", self.sched.send), \
                mock.patch("mimir.shared.cluster.shared_roots.forget_view") as forget:
            campaign.setup(self.store, self.real, "kern", fields=self.fields())
            settled = campaign.status(self.store, "kern", "trial", trial=0)
        self.assertEqual((settled["status"], settled["stopped_at"]), ("error", "run"), settled)
        self.assertIn("do not see", settled["error"])
        self.assertIn("store_dir", settled["error"])
        forget.assert_called_once()
        # The opposite is filed: the next setup's doctor refuses before a job waits in a queue.
        tdir = forget.call_args.args[0]
        self.assertEqual(shared_roots.node_view("local", "gpu", tdir), shared_roots.ABSENT)
        again = campaign.setup(self.store, self.real, "kern", fields=self.fields())
        self.assertEqual((again["status"], again["stopped_at"]), ("error", "doctor"), again)
        self.assertIn("store_dir", str(again))
        self.assertTrue(forget.call_args.args[0].startswith(self.store.dir), forget.call_args)
        self.assertTrue(forget.call_args.args[0].endswith(os.path.join("trials", "0")), forget.call_args)

    def test_nodes_a_probe_found_unable_to_compile_stop_a_build_there(self) -> None:
        # The build ran on nodes with no glibc headers and died after the queue.
        shared_roots.record_build("local", "gpu", "n1", shared_roots.parse_build_probe(
            "failed /usr/bin/cc\ncc_t.c:1:10: fatal error: stdio.h: No such file or directory"))
        fields = {**self.fields(build_on="node"), "build": {"cmd": f"{sys.executable} -c pass"}}
        res = campaign.setup(self.store, self.real, "kern", fields=fields)
        self.assertEqual((res["status"], res["stopped_at"]), ("error", "doctor"), res)
        self.assertIn("cannot compile", res["error"])
        self.assertEqual(self.sched.scripts, [])

    def test_a_scheduler_target_needs_a_budget(self) -> None:
        fields = {k: v for k, v in self.fields().items() if k != "budget"}
        res = campaign.setup(self.store, self.real, "kern", fields=fields)
        self.assertEqual((res["status"], res["stopped_at"]), ("error", "doctor"))
        self.assertIn("budget", res["error"])

    def test_the_node_hours_budget_stops_the_trials(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields={**self.fields(), "budget": {"max_node_hours": 1e-9}})
        campaign.status(self.store, "kern", "trial")
        with self.assertRaises(BenchError) as caught:
            campaign.try_trial(self.store, "kern", "the baseline's hours count")
        self.assertIn("node-hours", str(caught.exception))

    def test_a_build_on_its_partition_is_a_job_the_run_waits_for(self) -> None:
        _write(os.path.join(self.real, "Makefile"), "all:\n\t@echo built\n")
        fields = {**self.fields(build_on="partition:cpu"), "build": {"cmd": "make"}}
        campaign.setup(self.store, self.real, "kern", fields=fields)
        build, run = self.sched.scripts
        self.assertIn("#SBATCH --partition=cpu", build)
        self.assertNotIn("gpu preflight", build)
        self.assertIn("#SBATCH --dependency=afterok:501", run)
        self.assertEqual(campaign.status(self.store, "kern", "trial")["state"], "done")

    def test_stop_cancels_the_running_trial(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        campaign.status(self.store, "kern", "trial")
        with mock.patch("mimir.shared.cluster.site.job_state_on", return_value=JobState("running")):
            campaign.try_trial(self.store, "kern", "slow")
            self.assertEqual(campaign.status(self.store, "kern", "trial")["state"], "running")
            with mock.patch.object(cluster, "cancel", return_value=[]) as cancelled:
                res = campaign.decide(self.store, "kern", "stop")
        self.assertEqual(cancelled.call_count, 1)
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "stopped"))
        self.assertIsNone(campaign.Bench.open(self.store, "kern").campaign().get("pending"))

    def _job_dirs(self, number: int) -> list[str]:
        held = campaign.Bench.open(self.store, "kern")
        trial = os.path.join(held.trial_dir(number), "trial.json")
        return [j["job_dir"] for j in (read_json(trial, {}) or {})["jobs"]]

    def test_a_trial_s_submissions_say_they_ended_once_it_settles(self) -> None:
        """The client reads a submission as running until its directory says otherwise,
        and nothing but the bench polls a trial's jobs."""
        with mock.patch("mimir.shared.cluster.site.job_state_on", return_value=JobState("running")):
            started = campaign.setup(self.store, self.real, "kern", fields=self.fields())
            campaign.status(self.store, "kern", "trial")
        self.assertEqual(started["background_job"]["run_dir"],
                         campaign.Bench.open(self.store, "kern").trial_dir(0))
        dirs = self._job_dirs(0)
        self.assertEqual([recorded_terminal_state(d) for d in dirs], [""])
        campaign.status(self.store, "kern", "trial")
        self.assertEqual([recorded_terminal_state(d) for d in dirs], ["done"])

    def test_a_settled_trial_read_again_writes_what_its_submissions_lack(self) -> None:
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        campaign.status(self.store, "kern", "trial")
        dirs = self._job_dirs(0)
        for d in dirs:
            os.remove(os.path.join(d, SLURM_STATE))
        self.assertEqual(campaign.status(self.store, "kern", "trial", trial=0)["state"], "done")
        self.assertEqual([recorded_terminal_state(d) for d in dirs], ["done"])

    def test_a_trial_is_read_in_the_campaign_its_watcher_names(self) -> None:
        """A watcher re-armed after its campaign closed reads that campaign's trial, not the
        one of the same number in the campaign open since."""
        campaign.setup(self.store, self.real, "kern", fields=self.fields())
        first = campaign.status(self.store, "kern", "trial")
        old = campaign.Bench.open(self.store, "kern").active()
        campaign.decide(self.store, "kern", "end")
        with mock.patch("mimir.shared.cluster.site.job_state_on", return_value=JobState("running")):
            campaign.setup(self.store, self.real, "kern", fields=self.fields())
            self.assertNotEqual(campaign.Bench.open(self.store, "kern").active(), old)
            self.assertEqual(campaign.status(self.store, "kern", "trial", trial=0)["state"], "running")
            again = campaign.status(self.store, "kern", "trial", trial=0, campaign_id=old)
        self.assertEqual((again["state"], again["baseline"]), ("done", first["baseline"]))
        with self.assertRaises(BenchError):
            campaign.status(self.store, "kern", "trial", trial=7, campaign_id=old)

    def test_a_cancelled_job_s_submission_says_it_ended(self) -> None:
        job_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, job_dir, True)
        with mock.patch.object(cluster, "run_argv", return_value={"status": "ok"}):
            self.assertEqual(cluster.cancel([{"id": "7", "host": "", "job_dir": job_dir}]), [])
        self.assertEqual(recorded_terminal_state(job_dir), "unknown")


if __name__ == "__main__":
    unittest.main()
