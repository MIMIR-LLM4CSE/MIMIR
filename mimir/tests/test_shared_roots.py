"""Where work can go so the compute nodes see it: the candidates, the room each offers, what a
probe saw from a node, and the check made before a job is submitted."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from mimir.shared.cluster import shared_roots

_MOUNTINFO = (
    "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n"
    "36 22 0:32 / /site_share rw,relatime shared:9 - autofs auto.site_share rw,fd=5\n"
    "40 22 0:50 / /lustre/work rw,relatime shared:12 - lustre 10.0.0.1@o2ib:/work rw\n"
)


class _Isolated(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, {"MIMIR_GLOBAL_STATE_DIR": os.path.join(self.tmp, "g")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def dir(self, name: str) -> str:
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        return path


class CandidatesTests(_Isolated):
    def test_the_setting_first_durable_then_scratch_home_last_never_tmp(self) -> None:
        env = {"MIMIR_CLUSTER_SHARED_DIR": self.dir("mine"), "SCRATCH": self.dir("scr"),
               "WORK": self.dir("work"), "HOME": self.dir("home"),
               "TMPDIR": self.dir("tmp"), "CCCSCRATCHDIR": self.dir("tmp")}
        with mock.patch.dict(os.environ, env, clear=True):
            found = shared_roots.candidates()
        self.assertEqual([c["source"] for c in found],
                         ["mimir.hpc.sharedDir", "$WORK", "$SCRATCH", "$HOME"])
        self.assertEqual([c["purged"] for c in found], [False, False, True, False])
        self.assertTrue(found[-1]["home"])

    def test_one_directory_named_twice_is_one_candidate(self) -> None:
        same = self.dir("same")
        with mock.patch.dict(os.environ, {"WORK": same, "STORE": same + "/"}, clear=True):
            self.assertEqual(len(shared_roots.candidates()), 1)


class MountTests(unittest.TestCase):
    def test_a_path_under_an_automount_names_it(self) -> None:
        table = shared_roots.mounts(_MOUNTINFO)
        self.assertEqual(shared_roots.under_autofs("/site_share/demo-solver/src", table), "/site_share")
        self.assertEqual(shared_roots.under_autofs("/lustre/work/u", table), "")


class NodeViewTests(_Isolated):
    def test_the_probe_lines_say_what_the_node_sees(self) -> None:
        there, gone = self.dir("there"), os.path.join(self.tmp, "gone")
        out = os.path.join(self.tmp, "paths")
        script = "\n".join(shared_roots.probe_path_lines([there, gone], out_file=out))
        subprocess.run(["bash", "-c", script], check=True)
        with open(out) as fh:
            seen = shared_roots.parse_probe_paths(fh.read())
        self.assertEqual(seen, {there: "rw", gone: "no"})

    def test_the_nearest_probed_directory_answers_and_a_failed_job_forgets_it(self) -> None:
        shared_roots.record_view("local", "cpu", "n1", {"/site_share": "no", "/scratch": "rw"})
        self.assertEqual(shared_roots.node_view("local", "cpu", "/site_share/w/run"), "no")
        self.assertEqual(shared_roots.node_view("local", "gpu", "/scratch/u"), "rw")
        self.assertIsNone(shared_roots.node_view("other", "cpu", "/scratch/u"))
        shared_roots.forget_view("/scratch/u/run1")
        self.assertIsNone(shared_roots.node_view("local", "cpu", "/scratch/u"))

    def test_what_the_probes_saw_is_read_by_partition(self) -> None:
        shared_roots.record_view("local", "cpu", "n1", {"/site_share": "no"})
        shared_roots.record_view("local", "gpu", "g1", {"/scratch": "rw"})
        self.assertEqual(shared_roots.paths_seen("local", "cpu"), {"cpu": {"/site_share": "no"}})
        self.assertEqual(set(shared_roots.paths_seen("local")), {"cpu", "gpu"})
        self.assertEqual(shared_roots.paths_seen("other"), {})


class SubmissionCheckTests(_Isolated):
    table = shared_roots.mounts(_MOUNTINFO)

    def test_refused_only_on_what_a_probe_saw(self) -> None:
        shared_roots.record_view("local", "cpu", "n1", {"/site_share": "no"})
        refusal, hint, _ = shared_roots.submission_check(
            "local", ["cpu"], ["/site_share/w"], self.table)
        self.assertIn("do not see /site_share/w", refusal)
        self.assertIn("run-on-cluster", hint)

    def test_an_unprobed_automount_is_a_notice_not_a_refusal(self) -> None:
        refusal, _, notice = shared_roots.submission_check(
            "local", ["cpu"], ["/site_share/w"], self.table)
        self.assertEqual(refusal, "")
        self.assertIn("automount", notice)

    def test_a_path_the_nodes_see_says_nothing(self) -> None:
        shared_roots.record_view("local", "cpu", "n1", {"/site_share": "rw"})
        self.assertEqual(shared_roots.submission_check(
            "local", ["cpu", ""], ["/site_share/w"], self.table), ("", "", ""))


class CommandCheckTests(_Isolated):
    """The paths a job's command names, judged by what exists here and what a probe saw."""

    def file(self, name: str) -> str:
        path = os.path.join(self.dir("data"), name)
        with open(path, "w") as fh:
            fh.write("x")
        return path

    def test_what_a_command_names_and_this_host_has(self) -> None:
        mesh, tool = self.file("mesh.bin"), self.file("run.py")
        data = os.path.dirname(mesh)
        for command, named in {
            f"python {tool} --mesh={mesh}": [tool, mesh],
            f"for i in 1 2; do ./a.out '{mesh}' > out; done": [mesh],
            f"gcc -I{data} x.c && ./a.out<{mesh}": [data, mesh],
            "./a.out $DATA/mesh.bin": [mesh],
            "./a.out ~/mesh.bin": [mesh],
            f"cp r.txt {data}/new.txt; ls sub{mesh}": [],
            "echo done": [],
        }.items():
            with self.subTest(command), \
                    mock.patch.dict(os.environ, {"DATA": data, "HOME": data}):
                self.assertEqual(shared_roots.paths_named(command), named)

    def test_refused_only_where_a_probe_saw_it_missing(self) -> None:
        mesh = self.file("mesh.bin")
        data = os.path.dirname(mesh)
        with mock.patch.dict(os.environ, {"TMPDIR": "/nowhere"}):
            shared_roots.record_view("local", "cpu", "n1", {data: "no"})
            refusal, hint, _ = shared_roots.command_check("local", "cpu", f"./a.out {mesh}")
            self.assertIn(mesh, refusal)
            self.assertIn("cluster_probe_node", hint)
            for state in ("rw", "ro"):
                shared_roots.record_view("local", "cpu", "n1", {data: state})
                self.assertEqual(
                    shared_roots.command_check("local", "cpu", f"./a.out {mesh}"), ("", "", ""))

    def test_this_host_s_own_disk_is_a_notice(self) -> None:
        mesh = self.file("mesh.bin")
        with mock.patch.dict(os.environ, {"TMPDIR": self.tmp}):
            refusal, _, notice = shared_roots.command_check("local", "cpu", f"./a.out {mesh}")
        self.assertEqual(refusal, "")
        self.assertIn(mesh, notice)

    def test_the_scratchpad_is_among_what_a_probe_checks(self) -> None:
        with mock.patch.dict(os.environ, {"MIMIR_SCRATCH_DIR": self.dir("pad")}):
            self.assertIn(os.path.join(self.tmp, "pad"), shared_roots.paths_to_probe())


class ProbeHarvestTests(_Isolated):
    def test_a_probe_checks_the_paths_and_its_harvest_records_them(self) -> None:
        from mimir.servers.hpc import node_profiles
        script = node_profiles.probe_script("/w", ["#!/bin/bash"], paths=["/site_share/x"])
        self.assertIn("/site_share/x", script)
        self.assertLess(script.index("> paths"), script.index("> mode"))
        jobs = self.dir("jobs")
        job = os.path.join(jobs, "p1")
        os.makedirs(job)
        for name, text in (("mode", "partial\n"), ("node", "n7\n"),
                           ("paths", "no /site_share/x\nrw /scratch/u\n"), ("fallback.txt", "")):
            with open(os.path.join(job, name), "w") as fh:
                fh.write(text)
        with open(os.path.join(job, node_profiles.PROBE_MARKER), "w") as fh:
            fh.write('{"job_id": "1", "partition": "cpu", "host": ""}')
        with mock.patch.object(node_profiles, "_hpc_jobs_dir", return_value=jobs), \
                mock.patch.object(node_profiles, "write_node_profile"):
            node_profiles.harvest_probes({}, "")
        self.assertEqual(shared_roots.node_view("local", "cpu", "/site_share/x"), "no")
        self.assertEqual(shared_roots.node_view("local", "cpu", "/scratch/u/w"), "rw")


if __name__ == "__main__":
    unittest.main()
