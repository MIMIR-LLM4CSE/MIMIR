"""An LSF cluster read as a Slurm one is: hosts as nodes, queues as partitions, USERS as
access, bjobs as the queue and its load, and an interactive allocation through bsub -I.
"""

import os
import tempfile
import unittest
from unittest import mock

from mimir.shared.cluster import commands as cluster_commands
from mimir.servers.hpc import cluster_reads, lsf_hosts, node_profiles, server_hpc
from mimir.servers.hpc.jobs import JOB_ID_RE
from mimir.shared.cluster import site as cluster_site
from mimir.shared.cluster.schedulers import LSF, lsf_gpu
from mimir.tests.support.scheduler import local_scheduler
from mimir.tests.support.stubs import stub_attr

LSHOSTS = """\
HOST_NAME                       type       model  cpuf ncpus maxmem maxswp server RESOURCES
login1                        X86_64  Intel_EM64T  60.0    16  62.7G     4G    Yes (mg)
c001                          X86_64 XeonGold6148  60.0    40 187.5G     4G    Yes (avx512 ib)
c002                          X86_64 XeonGold6148  60.0    40 187.5G     4G    Yes (avx512 ib)
g001                      LINUXPPC64       POWER9 250.0   160   500G     4G    Yes (gpu nvlink)
client1                       X86_64  Intel_EM64T  60.0     -      -      -     No ()
"""

BHOSTS = """\
HOST_NAME          STATUS       JL/U    MAX  NJOBS    RUN  SSUSP  USUSP    RSV
c001               ok              -     40      0      0      0      0      0
c002               closed_Full     -     40     40     40      0      0      0
g001               ok              -    160     16     16      0      0      0
login1             closed_Adm      -     16      0      0      0      0      0
"""

LSHOSTS_GPU = """\
HOST_NAME              gpu_id       gpu_model   gpu_driver   gpu_factor      numa_id
g001                        0       TeslaV100       418.40          7.0            0
                            1       TeslaV100       418.40          7.0            0
"""

BQUEUES_L = """\
QUEUE: normal
  -- Default queue.

PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV PJOBS
 30   20  Open:Active       -    -    -    -    56    16    40     0     0    0     0
Interval for a host to accept two jobs is 0 seconds

 RUNLIMIT
 1440.0 min

SCHEDULING PARAMETERS
           r15s   r1m  r15m   ut      pg    io   ls    it    tmp    swp    mem
 loadSched   -     -     -     -       -     -    -     -     -      -      -

USERS: all
HOSTS:  cpu_hosts/
-------------------------------------------------------------------------------

QUEUE: gpu
  -- GPU queue.

PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV PJOBS
 40   20  Open:Active       -    -    -    -    16     0    16     0     0    0     0

 RUNLIMIT
 720.0 min

USERS: gpu_users/
HOSTS:  g001

QUEUE: maint
PARAMETERS/STATISTICS
PRIO NICE STATUS          MAX JL/U JL/P JL/H NJOBS  PEND   RUN SSUSP USUSP  RSV PJOBS
 10   20  Closed:Inact      -    -    -    -     0     0     0     0     0    0     0

USERS: all
HOSTS:  all
"""

BMGROUP = "GROUP_NAME    HOSTS\ncpu_hosts    c001 c002\n"
BUGROUP = "GROUP_NAME    USERS\ngpu_users    bob carol\n"

LOAD = "normal|RUN|40|-\nnormal|PEND|8|-\nnormal|PEND|4|ended(123)\ngpu|RUN|16|-\n"

JOBS = ("1201|0|alice|RUN|3600 second(s)|1440.0/c001|1|40*c002|-|train\n"
        "1202|3|alice|PEND|0 second(s)|-|-|-|New job is waiting for scheduling;|sweep[3]\n")

S = lsf_hosts.SECTION


def _capture(script: str, timeout: int, *, host: str = "") -> str | None:
    """The LSF login shell's answers, by the read asked for."""
    if script.startswith("lshosts -w;"):
        return f"{LSHOSTS}{S}\n{BHOSTS}{S}\n{LSHOSTS_GPU}{S}\n{BQUEUES_L}{S}\n{BMGROUP}"
    if script.startswith("bqueues -l"):
        return f"{BQUEUES_L}{S}\n{BUGROUP}{S}\nalice\n"
    if "bjobs -u all" in script:
        return LOAD
    return None


class LsfParsingTests(unittest.TestCase):
    def test_hosts_read_as_nodes_in_their_queues(self) -> None:
        nodes = {n["node"]: n for n in cluster_reads.read_nodes("lsf-a")[0]}
        self.assertEqual(sorted(nodes), ["c001", "c002", "g001", "login1"])
        self.assertEqual(nodes["c001"]["state"], "IDLE")
        self.assertEqual(nodes["c001"]["partitions"], ["normal", "maint"])
        self.assertEqual(nodes["c001"]["features"], "avx512,ib")
        self.assertEqual(nodes["c001"]["mem_mb"], 192000)
        self.assertEqual(nodes["c002"]["state"], "ALLOCATED")
        self.assertEqual(nodes["c002"]["cpus_free"], 0)
        self.assertEqual(nodes["g001"]["arch"], "ppc64le")
        self.assertEqual(nodes["g001"]["state"], "MIXED")
        self.assertEqual(nodes["g001"]["gres"], "gpu:teslav100:2")
        self.assertEqual(nodes["g001"]["gpus"], 2)
        self.assertEqual(nodes["login1"]["state"], "DRAIN")
        self.assertEqual(nodes["login1"]["status"], "closed_Adm")

    def test_queues_read_as_partitions(self) -> None:
        rows = {r["partition"]: r for r in cluster_reads.read_partitions("lsf-a")}
        self.assertEqual(rows["normal"]["time_limit"], "1-00:00:00")
        self.assertEqual(rows["normal"]["nodes"], "2")
        self.assertEqual(rows["normal"]["cpus_per_node"], "40")
        self.assertEqual(rows["gpu"]["time_limit"], "12:00:00")
        self.assertEqual(rows["maint"]["availability"], "closed")
        self.assertEqual(rows["maint"]["time_limit"], "UNLIMITED")

    def test_the_load_counts_what_waits_and_what_is_held(self) -> None:
        load = cluster_reads.read_queue_load("lsf-a")
        self.assertEqual(load["normal"], {"running": 1, "waiting": 1, "waiting_cpus": 8,
                                          "waiting_gpus": 0, "held": 1})

    def test_a_group_left_unread_does_not_close_a_queue(self) -> None:
        self.assertIsNone(lsf_hosts.open_to(["gpu_users/"], "alice", None))
        self.assertFalse(lsf_hosts.open_to(["gpu_users/"], "alice", {"gpu_users": ["bob"]}))
        self.assertTrue(lsf_hosts.open_to(["staff/"], "alice", {"staff": ["ops/"], "ops": ["alice"]}))
        self.assertFalse(lsf_hosts.open_to(["~alice"], "alice", {}))

    def test_memory_and_architecture_spellings(self) -> None:
        self.assertEqual(lsf_hosts.mem_mb("1T"), 1024 * 1024)
        self.assertEqual(lsf_hosts.mem_mb("128000M"), 128000)
        self.assertIsNone(lsf_hosts.mem_mb("-"))
        self.assertEqual(lsf_hosts.arch_of("LINUXPPC64"), "ppc64le")
        self.assertEqual(lsf_hosts.arch_of("-"), "")

    def setUp(self) -> None:
        _on_lsf(self)


def _on_lsf(case: unittest.TestCase) -> None:
    """One LSF scheduler, ``lsf-a``, reached over ssh, answering through :func:`_capture`."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    env = mock.patch.dict(os.environ, {"MIMIR_STATE_DIR": tmp.name})
    env.start()
    case.addCleanup(env.stop)
    local_scheduler(case, "")
    cluster_site.record_host("lsf-a", LSF.kind)
    stub_attr(case, cluster_commands, "capture", _capture)
    cluster_reads.forget_cluster_digest()
    case.addCleanup(cluster_reads.forget_cluster_digest)


class LsfDigestTests(unittest.TestCase):
    def setUp(self) -> None:
        _on_lsf(self)

    def test_only_the_queues_open_to_the_user_are_usable(self) -> None:
        digest = cluster_reads.cluster_digest("lsf-a")
        self.assertEqual(digest["source"], "lshosts")
        self.assertEqual(digest["degraded"], "")
        self.assertEqual([p["partition"] for p in digest["partitions"]], ["normal"])
        self.assertEqual(digest["left_out"]["partitions"],
                         {"gpu": "not open to you", "maint": "closed"})
        self.assertEqual(digest["left_out"]["nodes"], 2)
        self.assertEqual({t["arch"] for t in digest["node_types"]}, {"x86_64"})


class LsfToolTests(unittest.TestCase):
    def setUp(self) -> None:
        _on_lsf(self)

    def test_partitions_name_the_queue_and_its_load(self) -> None:
        res = server_hpc.cluster_partitions()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["kind"], "LSF")
        self.assertEqual([r["partition"] for r in res["partitions"]], ["normal"])
        self.assertEqual(res["queue"]["normal"]["waiting"], 1)
        self.assertEqual(res["left_out"]["gpu"], "not open to you")

    def test_nodes_are_the_usable_hosts_in_service(self) -> None:
        res = server_hpc.cluster_nodes(detail=True)
        self.assertEqual([n["node"] for n in res["nodes"]], ["c001", "c002"])
        self.assertNotIn("degraded", res)
        self.assertEqual(server_hpc.cluster_nodes(node="g001")["nodes"][0]["arch"], "ppc64le")

    def test_the_queue_lists_bjobs_with_array_ids(self) -> None:
        asked = []

        def run_bash(script, timeout, stdin=None, *, host=""):
            asked.append(script)
            return {"status": "ok", "stdout": JOBS, "stderr": "", "returncode": 0}

        stub_attr(self, cluster_commands, "run_bash", run_bash)
        res = server_hpc.cluster_queue(states="PD")
        self.assertIn("-u $USER", asked[0])
        self.assertEqual([r["job_id"] for r in res["jobs"]], ["1202[3]"])
        self.assertEqual(res["jobs"][0]["reason_or_node"], "New job is waiting for scheduling;")
        res = server_hpc.cluster_queue()
        self.assertEqual(res["jobs"][0]["reason_or_node"], "40*c002")

    def test_a_node_profile_reads_lsf_hosts(self) -> None:
        stub_attr(self, node_profiles, "NODE_PROFILES_DIR", os.environ["MIMIR_STATE_DIR"])
        stub_attr(self, node_profiles, "host_identity", lambda: {
            "arch": "x86_64", "os": {"id": "rhel", "version": "9.4", "glibc": "2.34"},
            "cpu": {"model": "x", "simd": {}}})
        with mock.patch.dict(os.environ, {"MIMIR_HPC_JOBS_DIR": os.environ["MIMIR_STATE_DIR"]}):
            res = server_hpc.cluster_node_profile()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["node_types"][0]["arch"], "x86_64")
        self.assertEqual(res["execution_context"]["scheduler"], "lsf")

    def test_a_probe_is_a_bsub_job(self) -> None:
        sent = []
        stub_attr(self, node_profiles.submit, "send",
                  lambda host, script, hint: sent.append((host, script)) or ("77", None))
        with mock.patch.dict(os.environ, {"MIMIR_HPC_JOBS_DIR": os.environ["MIMIR_STATE_DIR"]}):
            res = server_hpc.cluster_probe_node(partition="normal", scheduler="lsf-a", confirm=True)
        self.assertEqual(res["status"], "ok")
        host, script = sent[0]
        self.assertEqual(host, "lsf-a")
        self.assertIn("#BSUB -q normal", script)
        self.assertNotIn("#SBATCH", script)
        self.assertIn("LSB_HOSTS", script)


class LsfInteractiveTests(unittest.TestCase):
    def setUp(self) -> None:
        local_scheduler(self, "lsf")

    def test_the_allocation_is_bsub_interactive(self) -> None:
        res = server_hpc.cluster_allocate(partition="normal", ntasks=2, cpus_per_task=4,
                                       mem="8G", time="02:30:00", gres="gpu:a100:2",
                                       constraint="avx512", extra_args="-x")
        command = res["command"]
        self.assertTrue(command.startswith("bsub -I -J mimir-interactive -q normal -n 8"))
        self.assertIn("-W 2:30", command)
        self.assertIn("-M 8GB", command)
        self.assertIn("-gpu num=2:gmodel=a100", command)
        self.assertIn("'select[avx512]'", command)
        self.assertTrue(command.endswith("-x /bin/bash"))

    def test_what_lsf_has_no_word_for_is_refused(self) -> None:
        self.assertIn("QOS", server_hpc.cluster_allocate(partition="normal", qos="high")["error"])
        self.assertIn("GPUs only", server_hpc.cluster_allocate(partition="normal", gres="mps:100")["error"])
        self.assertEqual(lsf_gpu("gpu:4"), "num=4")

    def test_an_array_task_id_is_one_job(self) -> None:
        self.assertTrue(JOB_ID_RE.fullmatch("1234[5]"))
        self.assertTrue(JOB_ID_RE.fullmatch("1234_5"))
        self.assertFalse(JOB_ID_RE.fullmatch("1234[5"))
