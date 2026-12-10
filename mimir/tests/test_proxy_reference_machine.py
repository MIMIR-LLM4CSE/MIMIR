"""A reference holds the machine that sealed it: the seal builds the proxy and records where
it ran, a compute node can seal it (proxy_cluster), and an error to it bounded by an
absolute threshold is not compared on another machine."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from mimir.servers.proxy import server_proxy
from mimir.servers.proxy._lib import execute
from mimir.servers.proxy._ops import eval_runs, references
from mimir.tests.support.proxy import _FakeSbatchTest, _TmpStorageTest, _eval
from mimir.tests.test_proxy_opt_loop import _RatchetFixture
from mimir.servers.proxy._lib import ratchet_store


def _machine(host: str, signature: str, context: str = "compute") -> dict:
    return {"host": host, "execution_context": context, "arch": "x86_64",
            "cpu_model": f"cpu of {host}", "machine_signature": signature}


class SealTests(_TmpStorageTest):
    def test_the_seal_records_its_machine_and_says_a_login_node(self) -> None:
        self._register()
        login = _machine("login1", "sig-login", context="login")
        with mock.patch.object(execute, "local_machine", return_value={**login, "power": {"turbo": True}}):
            res = references.create(self.st, "tiny", "ref")
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(self.st.load_ref_config("ref")["machine"], login)
        self.assertEqual(res["machine"]["machine_signature"], "sig-login")
        self.assertIn("proxy_cluster(op='reference'", res["note"])

        node = _machine("node07", "sig-node")
        with mock.patch.object(execute, "local_machine", return_value=node):
            res = references.create(self.st, "tiny", "ref_node")
        self.assertNotIn("note", res)

    def test_the_seal_builds_first_and_a_failed_build_seals_nothing(self) -> None:
        built = os.path.join(self.root, "built")
        self._register(metadata={"build_cmd": f"touch {built}"})
        self.assertEqual(references.create(self.st, "tiny", "ref")["status"], "ok")
        self.assertTrue(os.path.isfile(built))

        self._register(name="broken", metadata={"build_cmd": "false"})
        res = references.create(self.st, "broken", "ref_broken")
        self.assertEqual(res["status"], "error")
        self.assertIn("Build failed before the reference", res["error"])
        self.assertFalse(os.path.isdir(self.st.reference_dir("ref_broken")))


class _ReferenceSession(_RatchetFixture):
    """A session whose one case is bounded against a reference sealed on *sealed_on*."""

    def _with_reference(self, sealed_on: dict | None, bound: dict) -> None:
        self._register()
        rd = self.st.reference_dir("ref")
        os.makedirs(rd)
        with open(os.path.join(rd, "config.json"), "w") as fh:
            json.dump({"proxy_name": "tiny", **({"machine": sealed_on} if sealed_on else {})}, fh)
        with open(os.path.join(rd, "metrics.json"), "w") as fh:
            json.dump({}, fh)
        server_proxy.proxy_manage(op="suite_define", name="bench", confirm=True,
                                  cases=[{"case_id": "a", "proxy_name": "tiny", "reference_name": "ref"}])
        self.source = os.path.join(self.root, "harness.py")
        with open(self.source, "w") as fh:
            fh.write("import optimized\n")
        self.optimized = os.path.join(self.root, "optimized.py")
        self._write_source("v0")
        res = _eval(op="init", proxy_name="tiny", benchmark_name="bench",
                    requirements=[{"metric": "time_s", "operator": "lt", "threshold": 100.0},
                                  {"metric": "l2_rel", "operator": "lt", **bound}],
                    proxy_source_path=self.source, optimize_paths=[self.optimized],
                    primary_metric="time_s", primary_goal="min", confirm=True)
        self.assertEqual(res.get("status"), "ok", res)

    def _run_on(self, run_id: str, machine: dict, time_s: float = 9.0) -> dict:
        run_dir = self._complete_run(run_id, all_passed=True, time_s=time_s, extra={"l2_rel": 1e-9})
        with open(os.path.join(run_dir, "machine.json"), "w") as fh:
            json.dump(machine, fh)
        return self._results()


class SettleTests(_ReferenceSession):
    def test_an_absolute_bound_against_another_machine_is_not_compared(self) -> None:
        self._with_reference(_machine("login1", "sig-login", "login"), {"threshold": 1e-6})
        res = self._run_on("20240101T000000Z", _machine("node07", "sig-node"))
        self.assertEqual((res["verdict"], res["unjudged"]), ("incomparable", "reference machine"))
        self.assertIn("'ref', sealed on login1", res["recommendation"])
        self.assertIn("proxy_cluster(op='reference', proxy_name='tiny', reference_name='ref'",
                      res["next_step"])
        self.assertIn("'of_baseline'", res["next_step"])
        # Not even the baseline: nothing measured against it is recorded.
        self.assertFalse(self.st.load_opt_config("tiny").get("baseline_run_id"))
        self.assertIsNone(ratchet_store.load_best(self.st, "tiny"))

    def test_the_reference_s_machine_or_a_relative_bound_compares(self) -> None:
        self._with_reference(_machine("node01", "sig-node"), {"threshold": 1e-6})
        self.assertEqual(self._run_on("20240101T000000Z", _machine("node07", "sig-node"))["verdict"],
                         "accept")

    def test_a_bound_of_baseline_takes_the_machines_in(self) -> None:
        self._with_reference(_machine("login1", "sig-login", "login"), {"of_baseline": 10})
        self.assertEqual(self._run_on("20240101T000000Z", _machine("node07", "sig-node"))["verdict"],
                         "accept")

    def test_a_reference_sealed_before_machines_were_recorded_is_not_held_back(self) -> None:
        self._with_reference(None, {"threshold": 1e-6})
        self.assertEqual(self._run_on("20240101T000000Z", _machine("node07", "sig-node"))["verdict"],
                         "accept")


class LocalRunTests(_ReferenceSession):
    def test_a_local_run_against_a_reference_from_elsewhere_is_refused_before_it_runs(self) -> None:
        self._with_reference(_machine("node07", "sig-node"), {"threshold": 1e-6})
        here = _machine("login1", "sig-login", "login")
        with mock.patch.object(eval_runs, "local_machine", return_value=here) as probed:
            res = eval_runs.run(self.st, "tiny")
        probed.assert_called_once()
        self.assertEqual(res["status"], "error")
        self.assertTrue(res["error"].startswith("Not run:"), res["error"])
        self.assertIn("Nothing was measured", res["error"])
        self.assertIn("proxy_cluster(op='reference'", res["hint"])
        session_dir = self.st.opt_session_runs_dir("tiny")
        self.assertFalse([d for d in os.listdir(session_dir)
                          if os.path.isdir(os.path.join(session_dir, d))])

    def test_a_session_without_a_bounded_reference_never_probes_the_machine(self) -> None:
        self._init()
        with mock.patch.object(eval_runs, "local_machine") as probed, \
                mock.patch.object(eval_runs, "launch_detached", return_value=4242):
            eval_runs.run(self.st, "tiny")
        probed.assert_not_called()


class ClusterSealTests(_FakeSbatchTest):
    def test_reference_is_sealed_by_a_job_on_the_node(self) -> None:
        self._register()
        res = server_proxy.proxy_cluster(op="reference", partition="gpu", proxy_name="tiny",
                                          reference_name="ref", gpus=1, confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        job_dir = res["job_dir"]
        with open(os.path.join(job_dir, "job.json")) as fh:
            job = json.load(fh)
        self.assertEqual((job["op"], job["args"]["reference_name"]), ("reference", "ref"))
        script = self._submitted_scripts()[-1]
        self.assertIn("#SBATCH --partition=gpu", script)
        self.assertIn("mimir.servers.proxy._proxy_job", script)
        self.assertIn(job_dir, script)
        self.assertNotIn("--exclusive", script)
        # Read like a local job: the watcher polls proxy_get(run_status) on the job dir.
        self.assertEqual(res["background_job"]["status_op"]["args"]["run_id"], job_dir)
        status = server_proxy.proxy_get(op="run_status", run_id=job_dir)
        self.assertEqual(status["op"], "reference")

    def test_benchmark_create_and_the_missing_arguments(self) -> None:
        self._register()
        res = server_proxy.proxy_cluster(op="benchmark_create", partition="gpu", proxy_name="tiny",
                                          benchmark_name="bench", confirm=True)
        self.assertEqual(res.get("status"), "ok", res)
        missing = server_proxy.proxy_cluster(op="reference", partition="gpu", proxy_name="tiny",
                                              confirm=True)
        self.assertEqual(missing["status"], "error")
        self.assertIn("reference_name", missing["error"] + missing.get("hint", ""))
        unknown = server_proxy.proxy_cluster(op="reference", partition="gpu", proxy_name="nope",
                                              reference_name="r", confirm=True)
        self.assertEqual(unknown["status"], "error")


if __name__ == "__main__":
    unittest.main()
