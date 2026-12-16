"""A proxy store becomes benches: each proxy drafted from its registration, suite and
session, set up from it with its records kept in lab/history, flagged by bench_status,
and the line MIMIR added to info/exclude dropped once the directory is gone."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mimir.shared import exec_seals
from mimir.shared.bench import campaign, migrate
from mimir.shared.bench.store import BenchStore

SOLVER = """\
import sys
import numpy as np
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
np.savez(sys.argv[1], field=np.arange(8.0) * float(sys.argv[2]))
print("Elapsed:", cfg["cost"], "s")
"""
_MARK = "# MIMIR's proxy store: kept out of the project's commits"


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _json(path: str, data: object) -> None:
    _write(path, json.dumps(data))


class _Legacy(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.root = os.path.realpath(os.path.join(tmp, "proj"))
        _write(os.path.join(self.root, "solve.py"), SOLVER)
        _write(os.path.join(self.root, "src", "kernel.txt"), "cost=2.0\n")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.proxy_dir = os.path.join(self.root, "proxy_bench")
        _json(os.path.join(self.proxy_dir, "registry.json"), {
            "wave": {"name": "wave", "executable_path": os.path.join(self.root, "solve.py"),
                     "run_cmd_template": f"{sys.executable} {{executable}} {{output_file}} {{scale}} {{extra_params}}",
                     "output_format": "npz", "build_cmd": "true", "build_partition": "cpu"},
            "bare": {"name": "bare", "executable_path": os.path.join(self.root, "solve.py"),
                     "run_cmd_template": "{executable} {output_file}", "output_format": "raw_float64"}})
        _json(os.path.join(self.proxy_dir, "suites", "main", "suite.json"), {"name": "main", "cases": [
            {"case_id": "small", "proxy_name": "wave", "param_sweeps": [{"scale": 1.0}, {"scale": 2.0}]}]})
        session = os.path.join(self.proxy_dir, "opt_runs", "wave")
        _json(os.path.join(session, "opt_config.json"), {
            "proxy_name": "wave", "benchmark_name": "main", "optimize_paths": [os.path.join(self.root, "src", "kernel.txt")],
            "proxy_source_path": os.path.join(self.root, "solve.py"), "primary_metric": "time_s",
            "primary_goal": "min", "repeat": 3,
            "requirements": [{"metric": "l2_rel", "operator": "lte", "threshold": 1e-9}]})
        _write(os.path.join(session, "ledger.jsonl"), '{"run_id": "r1"}\n{"run_id": "r2"}\n')
        _json(os.path.join(self.proxy_dir, "history", "wave@20260101.json"), {"steps": []})
        self.exclude = os.path.join(self.root, ".git", "info", "exclude")
        with open(self.exclude, "a", encoding="utf-8") as fh:
            fh.write(f"{_MARK}\n/proxy_bench/\n")
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(tmp, "benches"),
                                           "MCP_FILES_ROOT": self.root})
        env.start()
        self.addCleanup(env.stop)
        self.store = BenchStore.at()
        from mimir.shared.paths.state import workspace_id
        self.addCleanup(exec_seals.unseal, f"bench-{workspace_id(self.root)}-wave")


class DraftTests(_Legacy):
    def test_a_proxy_becomes_its_bench_fields_with_what_did_not_translate(self) -> None:
        found = campaign.status(self.store, what="import")
        self.assertEqual(found["store"], self.proxy_dir)
        wave = next(p for p in found["proxies"] if p["proxy"] == "wave")
        fields = wave["fields"]
        self.assertEqual(fields["code"]["paths"], ["src/kernel.txt"])
        self.assertEqual(fields["run"]["cmd"], f"{sys.executable} solve.py {{trial.outputs}}/output.npz {{case.scale}}")
        self.assertEqual(fields["cases"], [{"name": "small-1", "scale": 1.0}, {"name": "small-2", "scale": 2.0}])
        self.assertEqual(fields["check"], {"metrics": {"l2_rel": {"lte": 1e-9}}})
        self.assertEqual(fields["goal"], {"minimize": "time_s"})
        self.assertEqual(fields["build"], {"cmd": "true"})
        self.assertTrue(any("partition:cpu" in n for n in wave["untranslated"]))
        self.assertEqual(wave["session_runs"], 2)
        self.assertEqual(wave["setup"]["args"], {"name": "wave", "from_proxy": self.proxy_dir})
        bare = next(p for p in found["proxies"] if p["proxy"] == "bare")
        self.assertTrue(any("code.paths" in n for n in bare["untranslated"]))
        self.assertEqual(bare["fields"]["check"], {"raw": {"*.dat": "<f8"}})
        self.assertIn("{trial.outputs}/output.dat", bare["fields"]["run"]["cmd"])

    def test_bench_status_flags_the_proxy_store(self) -> None:
        res = campaign.status(self.store)
        self.assertEqual(res["proxy_store"], self.proxy_dir)
        self.assertEqual(res["next"]["args"], {"what": "import"})


class SetupFromProxyTests(_Legacy):
    def test_a_proxy_is_set_up_as_a_bench_its_records_kept(self) -> None:
        res = campaign.setup(self.store, "", "wave", from_proxy=self.root)
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["imported"]["history"], ["opt_config.json", "ledger.jsonl", "wave@20260101.json"])
        self.assertTrue(os.path.isfile(os.path.join(self.store.lab("wave"), "history", "wave", "ledger.jsonl")))
        self.assertEqual(campaign.Bench.open(self.store, "wave").ws.root, self.root)
        with open(self.exclude, encoding="utf-8") as fh:
            self.assertIn("/proxy_bench/", fh.read())

    def test_a_draft_that_does_not_parse_comes_back_to_be_completed(self) -> None:
        res = campaign.setup(self.store, "", "bare", from_proxy=self.proxy_dir)
        self.assertEqual((res["status"], res["stopped_at"]), ("error", "config"))
        self.assertEqual(res["next"]["args"]["fields"], res["draft"])
        self.assertFalse(os.path.exists(self.store.config_path("bare")))


class ExcludeTests(_Legacy):
    def test_the_line_mimir_added_goes_once_the_directory_is_gone(self) -> None:
        self.assertFalse(migrate.forget_exclude(self.root))
        shutil.rmtree(self.proxy_dir)
        self.assertTrue(migrate.forget_exclude(self.root))
        with open(self.exclude, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(_MARK, text)
        self.assertNotIn("/proxy_bench/", text)
        self.assertIn("# ", text)


if __name__ == "__main__":
    unittest.main()
