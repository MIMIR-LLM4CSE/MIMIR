"""The bench library: its workspace paths, its store, its snapshots and merges, and
bench.toml's schema."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mimir.shared.bench import config, replies, snapshots
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore, name_problem
from mimir.shared.paths.state import bench_dir
from mimir.shared.bench.workspace import Workspace

VALID = """\
name = "kernel"
keep_outputs = "best"

[code]
paths = ["src/kernel.f90", "src/gpu/*.f90"]

[build]
cmd = "make"

[run]
cmd = "bin/solver {case.param}"
time = { regex = "Time:\\\\s+([0-9.]+)", unit = "ms" }

[[cases]]
name = "small"
param = "tests/small.param"

[target]
scheduler = "slurm"
partition = "gpu"
gpus = 1
wall_time = "00:20:00"

[goal]
minimize = "time_s"
"""


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class _Tree(unittest.TestCase):
    """A workspace with a few source files, reached also through a symbolic link."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = os.path.realpath(os.path.join(self.tmp, "real"))
        _write(os.path.join(self.real, "src", "kernel.f90"), "k0\n")
        _write(os.path.join(self.real, "src", "gpu", "a.f90"), "a0\n")
        _write(os.path.join(self.real, "src", "gpu", "deep", "b.f90"), "b0\n")
        _write(os.path.join(self.real, "harness", "run.sh"), "true\n")
        self.link = os.path.join(self.tmp, "link")
        os.symlink(self.real, self.link)
        self.ws = Workspace.at(self.link)
        self.blobs = os.path.join(self.tmp, "store", "blobs")


class WorkspaceTests(_Tree):
    def test_the_root_is_resolved_and_a_path_through_the_link_is_inside(self) -> None:
        self.assertEqual(self.ws.root, self.real)
        self.assertEqual(self.ws.rel(os.path.join(self.link, "src", "kernel.f90")), "src/kernel.f90")
        self.assertEqual(self.ws.rel("src/kernel.f90"), "src/kernel.f90")

    def test_a_path_outside_raises_with_its_cause(self) -> None:
        with self.assertRaises(BenchError) as caught:
            self.ws.rel(os.path.join(self.tmp, "elsewhere.f90"))
        self.assertIn("outside the workspace", caught.exception.cause)
        with self.assertRaises(BenchError):
            self.ws.rel("../x")

    def test_files_directories_and_globs_expand_to_files(self) -> None:
        self.assertEqual(self.ws.expand(["src/gpu/*.f90"]), ["src/gpu/a.f90"])
        self.assertEqual(self.ws.expand(["src/gpu/**/*.f90"]), ["src/gpu/a.f90", "src/gpu/deep/b.f90"])
        self.assertEqual(self.ws.expand([os.path.join(self.link, "src")]),
                         ["src/gpu/a.f90", "src/gpu/deep/b.f90", "src/kernel.f90"])

    def test_covers_reads_a_glob_as_glob_does(self) -> None:
        self.assertTrue(self.ws.covers(["src/gpu/*.f90"], "src/gpu/new.f90"))
        self.assertFalse(self.ws.covers(["src/gpu/*.f90"], "src/gpu/deep/b.f90"))
        self.assertTrue(self.ws.covers(["src/gpu/**/*.f90"], "src/gpu/deep/b.f90"))
        self.assertTrue(self.ws.covers(["src"], "src/anything.c"))
        self.assertFalse(self.ws.covers(["src/kernel.f90"], "src/kernel.f90.bak"))


class RepliesTests(unittest.TestCase):
    def test_a_failure_carries_the_command_and_its_stderr(self) -> None:
        proc = subprocess.run([sys.executable, "-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(3)"],
                              capture_output=True, text=True)
        out = replies.failure(BenchError.of_process("the build failed", proc, hint="Read build.log."))
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error"], "the build failed")
        self.assertEqual(out["returncode"], 3)
        self.assertEqual(out["stderr_tail"], "boom")
        self.assertEqual(out["hint"], "Read build.log.")

    def test_a_success_proposes_its_next_call_as_data(self) -> None:
        out = replies.success({"verdict": "reject"}, next=replies.proposal("bench_decide", name="k", action="revert"),
                              why="slower than the best beyond the margin")
        self.assertEqual(out["next"], {"tool": "bench_decide", "args": {"name": "k", "action": "revert"}})
        self.assertNotIn("warnings", out)


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_bench_dir_follows_the_state_and_never_the_workspace(self) -> None:
        ws = os.path.join(self.tmp, "project")
        os.makedirs(ws)
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("MIMIR_BENCH_DIR", "MIMIR_STATE_DIR", "MIMIR_STATE_HOME")}
        with mock.patch.dict(os.environ, {**clean, "MIMIR_STATE_HOME": os.path.join(self.tmp, "home")}, clear=True):
            found = bench_dir(ws)
            self.assertTrue(found.startswith(os.path.join(self.tmp, "home", "project-")))
            self.assertFalse(found.startswith(ws))
            os.environ["MIMIR_STATE_DIR"] = os.path.join(self.tmp, "state")
            self.assertEqual(bench_dir(ws), os.path.join(self.tmp, "state", "bench"))
            os.environ["MIMIR_BENCH_DIR"] = os.path.join(self.tmp, "scratch")
            self.assertEqual(bench_dir(ws), os.path.join(self.tmp, "scratch"))

    def test_names_that_would_leave_the_store_are_refused(self) -> None:
        for bad in ("", "../x", "a/b", ".hidden", "x" * 65):
            self.assertTrue(name_problem("a bench name", bad), bad)
        self.assertIsNone(name_problem("a bench name", "solver-gpu.v2"))
        with self.assertRaises(BenchError):
            BenchStore(self.tmp).bench("../escape")

    def test_usage_and_gc_keep_what_a_manifest_names(self) -> None:
        st = BenchStore(os.path.join(self.tmp, "bench"))
        _write(st.config_path("k"), VALID)
        ws = Workspace.at(self.tmp)
        _write(os.path.join(self.tmp, "kept.txt"), "kept")
        _write(os.path.join(self.tmp, "dropped.txt"), "dropped, and longer")
        kept = snapshots.take(ws, st.blobs("k"), ["kept.txt"])
        snapshots.save(os.path.join(st.trial("k", "c1", 1), "manifest.json"), kept)
        snapshots.take(ws, st.blobs("k"), ["dropped.txt"])  # named by no manifest
        usage = st.usage("k")["benches"]["k"]
        self.assertEqual(usage["blobs"], len("kept") + len("dropped, and longer"))
        self.assertIn("1", usage["campaigns"]["c1"]["trials"])
        self.assertEqual(st.gc("k"), {"removed": 1, "freed_bytes": len("dropped, and longer")})
        self.assertEqual(os.listdir(st.blobs("k")), [kept["kept.txt"]])
        self.assertEqual(st.names(), ["k"])

    def test_the_index_records_the_workspace(self) -> None:
        st = BenchStore(os.path.join(self.tmp, "bench"))
        st.remember("k", "/work/project")
        st.remember("k", "/work/project")
        self.assertEqual(st.index()["k"]["workspace"], "/work/project")


class SnapshotTests(_Tree):
    def test_a_snapshot_restores_every_file_through_the_link(self) -> None:
        rels = self.ws.expand(["src"])
        base = snapshots.take(self.ws, self.blobs, rels)
        _write(os.path.join(self.real, "src", "kernel.f90"), "k1\n")
        os.remove(os.path.join(self.real, "src", "gpu", "a.f90"))
        self.assertEqual(snapshots.differing(self.ws, base), ["src/gpu/a.f90", "src/kernel.f90"])
        self.assertEqual(snapshots.restore(self.ws, self.blobs, base), ["src/gpu/a.f90", "src/kernel.f90"])
        self.assertEqual(snapshots.differing(self.ws, base), [])
        self.assertEqual(snapshots.restore(self.ws, self.blobs, base), [])

    def test_a_file_absent_from_the_snapshot_is_removed_on_restore(self) -> None:
        base = snapshots.take(self.ws, self.blobs, ["src/kernel.f90", "src/new.f90"])
        self.assertIsNone(base["src/new.f90"])
        _write(os.path.join(self.real, "src", "new.f90"), "n\n")
        snapshots.restore(self.ws, self.blobs, base)
        self.assertFalse(os.path.exists(os.path.join(self.real, "src", "new.f90")))

    def test_a_missing_blob_stops_the_restore_before_any_file_changes(self) -> None:
        base = snapshots.take(self.ws, self.blobs, ["src/kernel.f90", "src/gpu/a.f90"])
        _write(os.path.join(self.real, "src", "kernel.f90"), "k1\n")
        _write(os.path.join(self.real, "src", "gpu", "a.f90"), "a1\n")
        os.remove(os.path.join(self.blobs, base["src/kernel.f90"]))
        with self.assertRaises(BenchError) as caught:
            snapshots.restore(self.ws, self.blobs, base)
        self.assertIn("missing", caught.exception.cause)
        with open(os.path.join(self.real, "src", "gpu", "a.f90")) as fh:
            self.assertEqual(fh.read(), "a1\n")
        leftovers = [n for _d, _s, names in os.walk(self.real) for n in names if n.endswith("restore_tmp")]
        self.assertEqual(leftovers, [])

    def test_diff_and_changed_read_the_blobs(self) -> None:
        a = snapshots.take(self.ws, self.blobs, ["src/kernel.f90"])
        _write(os.path.join(self.real, "src", "kernel.f90"), "k1\n")
        b = snapshots.take(self.ws, self.blobs, ["src/kernel.f90"])
        self.assertEqual(snapshots.changed(a, b), ["src/kernel.f90"])
        self.assertIn("-k0\n+k1\n", snapshots.diff(self.blobs, a, b))

    def test_a_manifest_round_trips(self) -> None:
        files = snapshots.take(self.ws, self.blobs, ["src/kernel.f90"])
        path = os.path.join(self.tmp, "m", "manifest.json")
        snapshots.save(path, files, note="baseline")
        self.assertEqual(snapshots.load(path), files)
        with self.assertRaises(BenchError):
            snapshots.load(os.path.join(self.tmp, "none.json"))


class MergeTests(_Tree):
    BASE = ["a\n", "b\n", "c\n", "d\n", "e\n"]

    def test_edits_in_different_places_merge_cleanly(self) -> None:
        ours = ["A\n", "b\n", "c\n", "d\n", "e\n"]
        theirs = ["a\n", "b\n", "c\n", "d\n", "E\n"]
        self.assertEqual(snapshots.merge3(self.BASE, ours, theirs), (["A\n", "b\n", "c\n", "d\n", "E\n"], 0))

    def test_the_same_edit_on_both_sides_is_taken_once(self) -> None:
        same = ["a\n", "B\n", "c\n", "d\n", "e\n"]
        self.assertEqual(snapshots.merge3(self.BASE, same, same), (same, 0))

    def test_overlapping_edits_are_marked(self) -> None:
        lines, n = snapshots.merge3(self.BASE, ["a\n", "X\n", "c\n", "d\n", "e\n"],
                                    ["a\n", "Y\n", "c\n", "d\n", "e\n"])
        self.assertEqual(n, 1)
        self.assertEqual(lines, ["a\n", "<<<<<<< ours\n", "X\n", "=======\n", "Y\n", ">>>>>>> theirs\n",
                                 "c\n", "d\n", "e\n"])

    def test_manifests_merge_per_file(self) -> None:
        rels = ["src/kernel.f90", "src/gpu/a.f90"]
        base = snapshots.take(self.ws, self.blobs, rels)
        _write(os.path.join(self.real, "src", "kernel.f90"), "k-ours\n")
        ours = snapshots.take(self.ws, self.blobs, rels)
        snapshots.restore(self.ws, self.blobs, base)
        _write(os.path.join(self.real, "src", "gpu", "a.f90"), "a-theirs\n")
        theirs = snapshots.take(self.ws, self.blobs, rels)
        merged, conflicts = snapshots.merge(self.blobs, base, ours, theirs)
        self.assertEqual(conflicts, [])
        self.assertEqual(merged, {"src/kernel.f90": ours["src/kernel.f90"], "src/gpu/a.f90": theirs["src/gpu/a.f90"]})


class PrintedMetricsTests(unittest.TestCase):
    def test_what_the_bench_measures_is_its_own_and_a_code_s_invariants_are_kept(self) -> None:
        from mimir.shared.bench import runner
        printed = runner.printed_metrics("l2_rel=0\nwall_s=0.1\nfinite=1\nconvergence_order=3.98\n"
                                         "conservation_residual=1e-12\n")
        self.assertEqual(printed, {"convergence_order": 3.98, "conservation_residual": 1e-12})

    def test_the_catalog_lists_what_a_trial_records(self) -> None:
        from mimir.shared.bench.metric_catalog import CATALOG
        self.assertLessEqual({"time_s", "wall_s", "peak_rss_mb", "peak_rss_total_mb"}, set(CATALOG))
        self.assertFalse({"wall_time_s", "best_time_s", "total_time_s"} & set(CATALOG))


class ConfigTests(_Tree):
    def test_a_valid_file_reads_whole(self) -> None:
        cfg = config.parse(VALID)
        self.assertEqual(cfg.code_paths, ("src/kernel.f90", "src/gpu/*.f90"))
        self.assertEqual(cfg.run.time, config.TimeSource(r"Time:\s+([0-9.]+)", "ms"))
        self.assertEqual(cfg.cases[0].values, {"param": "tests/small.param"})
        self.assertEqual((cfg.target.partition, cfg.target.gpus, cfg.target.local), ("gpu", 1, False))
        self.assertEqual((cfg.goal.metric, cfg.goal.direction), ("time_s", "min"))
        self.assertIsNone(cfg.check)

    def test_every_problem_is_named_with_its_line(self) -> None:
        text = VALID.replace('cmd = "make"', 'cmd = ["make", "-j4"]').replace("gpus = 1", "gpus = 1\ngpu = 2")
        with self.assertRaises(BenchError) as caught:
            config.parse(text)
        said = caught.exception.cause
        self.assertIn("bench.toml:8: build.cmd: is a string, not list ['make', '-j4']", said)
        self.assertIn("bench.toml:22: target.gpu: unknown key", said)

    def test_a_missing_section_and_a_bad_value_are_both_reported(self) -> None:
        text = VALID.replace('[goal]\nminimize = "time_s"\n', "").replace('wall_time = "00:20:00"', 'wall_time = "20 min"')
        with self.assertRaises(BenchError) as caught:
            config.parse(text)
        self.assertIn("goal: is required", caught.exception.cause)
        self.assertIn("target.wall_time: is HH:MM:SS", caught.exception.cause)

    def test_the_peak_bandwidth_is_read_and_never_negative(self) -> None:
        self.assertEqual(config.parse(VALID.replace("gpus = 1", "gpus = 1\npeak_bandwidth_gbytes_per_s = 204.8"))
                         .target.peak_bandwidth_gbytes_per_s, 204.8)
        with self.assertRaises(BenchError) as caught:
            config.parse(VALID.replace("gpus = 1", "gpus = 1\npeak_bandwidth_gbytes_per_s = -1"))
        self.assertIn("target.peak_bandwidth_gbytes_per_s: is 0 or more", caught.exception.cause)

    def test_a_syntax_error_names_its_line(self) -> None:
        with self.assertRaises(BenchError) as caught:
            config.parse('name = "k"\n[run\n')
        self.assertIn("line 2", caught.exception.cause)

    def test_a_time_regex_needs_its_group(self) -> None:
        with self.assertRaises(BenchError) as caught:
            config.parse(VALID.replace("([0-9.]+)", "[0-9.]+"))
        self.assertIn("run.time.regex", caught.exception.cause)

    def test_dumps_writes_what_parse_reads(self) -> None:
        data = {"name": "k", "code": {"paths": ["src/*.f90"]},
                "run": {"cmd": "bin/x", "time": {"regex": r"T=([0-9.]+) \"s\"", "unit": "s"}},
                "cases": [{"name": "a", "param": "p.txt"}, {"name": "b", "n": 4}],
                "check": {"metrics": {"l2_rel": {"lte": 1e-5, "precision_floor": True}}},
                "goal": {"minimize": "time_s"}}
        cfg = config.parse(config.dumps(data))
        self.assertEqual(cfg.run.time.regex, r"T=([0-9.]+) \"s\"")
        self.assertEqual(cfg.cases[1].values, {"n": "4"})
        self.assertEqual(cfg.check.metrics, {"l2_rel": {"lte": 1e-5, "precision_floor": True}})

    def test_the_workspace_check_finds_what_is_missing_and_what_is_forbidden(self) -> None:
        cfg = config.parse(VALID.replace('"src/kernel.f90", ', '"src/kernel.f90", "src/gone.f90", "harness/run.sh", '))
        problems = config.check_workspace(cfg, self.ws)
        self.assertEqual(problems, [f"code.paths: src/gone.f90 is not in the workspace {self.real}"])
        cfg = config.parse(VALID.replace('"src/kernel.f90", ', '"harness/run.sh", '))
        self.assertIn("part of the harness", config.check_workspace(cfg, self.ws, harness=self.ws.path("harness"))[0])
        _write(os.path.join(self.real, "src", "kernel.f90"), "call mimir_region_begin()\n")
        cfg = config.parse(VALID)
        self.assertIn("uses mimir_region", config.check_workspace(cfg, self.ws)[0])


if __name__ == "__main__":
    unittest.main()
