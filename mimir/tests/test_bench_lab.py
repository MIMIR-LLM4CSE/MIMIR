"""The lab around a bench: requests tagged by a trial's note, forks set up in a copy,
their kept edits merged back one measured trial at a time (cleanly, and through a
conflict), the map of it all, the profile's refusals, and the tools through the server."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from mimir.shared import exec_seals
from mimir.shared.bench import campaign, config as config_mod, lab, mapview, profiles
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore

# The time is the sum of two costs set on lines far apart, so two forks can each edit one.
SOLVER = """\
import os, sys
import numpy as np
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
os.makedirs(sys.argv[1], exist_ok=True)
np.save(os.path.join(sys.argv[1], "field.npy"), np.arange(8.0))
print("Elapsed:", float(cfg["cost_a"]) + float(cfg["cost_b"]), "s")
"""
_FILLER = "".join(f"pad{i}=0\n" for i in range(8))


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _kernel(root: str, a: str = "1.0", b: str = "1.0") -> None:
    _write(os.path.join(root, "src", "kernel.txt"), f"cost_a={a}\n{_FILLER}cost_b={b}\n")


def _fields() -> dict:
    return {"name": "kern",
            "code": {"paths": ["src/"]},
            "run": {"cmd": f"{sys.executable} solve.py {{trial.outputs}}", "repeat": 3,
                    "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}},
            "check": {"metrics": {"l2_rel": {"lte": 1e-9}}},
            "goal": {"minimize": "time_s"}}


def _wid(root: str) -> str:
    from mimir.shared.paths.state import workspace_id
    return workspace_id(os.path.realpath(root))


class _Lab(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = os.path.join(self.tmp, "real")
        _write(os.path.join(self.real, "solve.py"), SOLVER)
        _kernel(self.real)
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(self.tmp, "benches")})
        env.start()
        self.addCleanup(env.stop)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{_wid(self.real)}-kern")
        self.assertEqual(campaign.setup(self.store, self.real, "kern", fields=_fields())["status"], "ok")

    def fork(self, axis: str, a: str = "1.0", b: str = "1.0") -> str:
        """A copy of the parent's tree, forked on *axis*, set up, edited and kept."""
        copy = os.path.join(self.tmp, f"copy-{axis}")
        shutil.copytree(self.real, copy)
        res = lab.fork(self.store, "kern", axis, copy)
        child = res["forked"]
        self.addCleanup(exec_seals.unseal, f"bench-{_wid(copy)}-{child}")
        self.assertEqual(res["next"]["tool"], "bench_setup")
        self.assertEqual(campaign.setup(self.store, "", child, from_step="doctor")["status"], "ok")
        _kernel(copy, a, b)
        self.assertEqual(campaign.try_trial(self.store, child, axis)["verdict"], "accept")
        return child

    def text(self) -> str:
        with open(os.path.join(self.real, "src", "kernel.txt"), encoding="utf-8") as fh:
            return fh.read()

    def measure(self, res: dict) -> dict:
        """Run the trial a merge step proposes, then go on."""
        self.assertEqual(res["next"]["tool"], "bench_try", res)
        campaign.try_trial(self.store, "kern", res["next"]["args"]["note"])
        return lab.merge(self.store, "next", "kern")


class RequestTests(_Lab):
    def test_a_trial_tagged_with_a_request_is_read_back_with_it(self) -> None:
        opened = lab.request_open(self.store, "kern", mode="try", kind="algorithm", idea="halve cost a",
                                  targets=["src/kernel.txt", {"file": "solve.py", "symbol": "main"}])
        self.assertEqual(opened["request"]["id"], "R1")
        self.assertEqual(opened["request"]["from_trial"], 0)
        self.assertTrue(opened["next"]["args"]["note"].startswith("[R1]"))
        _kernel(self.real, a="0.5")
        campaign.try_trial(self.store, "kern", "[R1] halve cost a")
        got = lab.request_view(self.store, "kern", "R1")
        self.assertEqual([t["trial"] for t in got["trials"]], [1])
        lab.request_update(self.store, "kern", "R1", status="done", conclusion="kept")
        self.assertEqual(lab.request_view(self.store, "kern")["requests"][0]["status"], "done")
        self.assertEqual(lab.request_of("[R3.2] x"), ("R3", 2))
        self.assertIsNone(lab.request_of("no tag"))

    def test_a_request_out_of_its_vocabulary_is_refused(self) -> None:
        with self.assertRaises(BenchError):
            lab.request_open(self.store, "kern", mode="guess", kind="other", idea="x")
        with self.assertRaises(BenchError):
            lab.request_update(self.store, "kern", "R9", status="done")


class ForkTests(_Lab):
    def test_a_fork_is_the_bench_set_up_again_in_the_copy(self) -> None:
        child = self.fork("cost a", a="0.2")
        self.assertEqual(child, "kern.cost-a")
        self.assertEqual(lab.forked_from(self.store, child)["parent"], "kern")
        self.assertEqual(campaign.Bench.open(self.store, child).ws.root, os.path.realpath(
            os.path.join(self.tmp, "copy-cost a")))

    def test_a_fork_takes_the_parent_s_own_files(self) -> None:
        with open(os.path.join(self.store.files("kern"), "wrap.sh"), "w") as fh:
            fh.write("true\n")
        child = self.fork("cost a", a="0.2")
        self.assertTrue(os.path.isfile(os.path.join(self.store.files(child), "wrap.sh")))

    def test_the_parents_own_tree_is_not_a_copy(self) -> None:
        with self.assertRaises(BenchError) as caught:
            lab.fork(self.store, "kern", "x", self.real)
        self.assertIn("copy", caught.exception.cause)

    def test_a_copy_missing_what_the_bench_edits_is_refused(self) -> None:
        copy = os.path.join(self.tmp, "bare")
        _write(os.path.join(copy, "solve.py"), SOLVER)
        with self.assertRaises(BenchError) as caught:
            lab.fork(self.store, "kern", "x", copy)
        self.assertIn("src", caught.exception.cause)


class MergeTests(_Lab):
    def test_two_forks_on_different_lines_merge_and_both_gains_are_kept(self) -> None:
        a = self.fork("cost a", a="0.2")
        b = self.fork("cost b", b="0.3")
        plan = lab.merge(self.store, "plan", "kern")
        self.assertEqual([s["bench"] for s in plan["sources"]], [a, b])
        self.assertEqual(plan["overlapping"], {f"{a} + {b}": ["src/kernel.txt"]})
        step = lab.merge(self.store, "start", "kern", plan["next"]["args"]["benches"])
        self.assertIn("cost_a=0.2", self.text())
        step = self.measure(step)
        self.assertIn("cost_a=0.2", self.text())
        self.assertIn("cost_b=0.3", self.text())
        done = self.measure(step)
        self.assertEqual(done["phase"], "done")
        self.assertEqual([s["status"] for s in done["sources"]], ["measured", "measured"])
        best = campaign.Bench.open(self.store, "kern").best()
        self.assertAlmostEqual(best["values"]["time_s"], 0.5)

    def test_a_conflict_waits_for_its_resolution_then_is_measured(self) -> None:
        a = self.fork("fast a", a="0.2")
        c = self.fork("other a", a="0.4")
        step = lab.merge(self.store, "start", "kern", [a, c])
        step = self.measure(step)
        self.assertEqual(step["phase"], "conflict")
        self.assertIn("src/kernel.txt", step["conflicts"])
        self.assertIn("<<<<<<<", self.text())
        with self.assertRaises(BenchError):
            lab.merge(self.store, "resolved", "kern", resolution="none yet")
        _kernel(self.real, a="0.2")
        step = lab.merge(self.store, "resolved", "kern", resolution="kept the faster")
        self.assertEqual(step["phase"], "measure")
        done = self.measure(step)
        self.assertEqual(done["phase"], "done")
        self.assertEqual(lab.merge(self.store, "report", "kern")["sources"][1]["status"], "lost_in_merge")
        self.assertIn(c, done["warnings"][0])
        drawn = mapview.answer(self.store, "kern", root=self.real)["merge"]
        self.assertEqual(drawn["pairs"][0]["conflicts"], ["src/kernel.txt"])
        self.assertEqual({k["bench"]: k["flagged"] for k in drawn["kernels"]}, {a: False, c: True})
        self.assertEqual((drawn["dropped"], [m["bench"] for m in drawn["merged"]]), ([], [a, c]))

    def test_a_fork_measured_again_on_a_slower_machine_keeps_its_gain(self) -> None:
        child = self.fork("fast a", a="0.2")
        copy = campaign.Bench.open(self.store, child).ws.root
        _write(os.path.join(copy, "solve.py"), SOLVER.replace('print("Elapsed:", ', 'print("Elapsed:", 3 * (').replace(
            ', "s")', '), "s")'))
        again = campaign.try_trial(self.store, child, "", rebaseline=True)
        self.assertEqual(again["verdict"], "baseline", again)
        plan = lab.merge(self.store, "plan", "kern")
        self.assertEqual([s["gain_pct"] for s in plan["sources"]], [40.0], plan)

    def test_a_metric_to_maximise_merges_the_largest_gain_first(self) -> None:
        campaign.decide(self.store, "kern", "end")
        _write(os.path.join(self.real, "solve.py"), SOLVER + 'print(f"rate={4 / (float(cfg[\'cost_a\']) + float(cfg[\'cost_b\']))}")\n')
        fields = {**_fields(), "goal": {"maximize": "rate"}}
        self.assertEqual(campaign.setup(self.store, self.real, "kern", fields=fields)["status"], "ok")
        small, large = self.fork("cost a", a="0.6"), self.fork("cost b", b="0.0")
        plan = lab.merge(self.store, "plan", "kern")
        self.assertEqual([(s["bench"], s["gain_pct"]) for s in plan["sources"]], [(large, 50.0), (small, 20.0)], plan)
        there = campaign.Bench.open(self.store, large).ws.root
        meta = {m["name"]: m["gain"] for m in mapview.answer(self.store, large, root=there)["benches_meta"]}
        self.assertEqual(meta[large], 0.5, meta)

    def test_a_fork_that_kept_nothing_is_refused_in_the_plan(self) -> None:
        copy = os.path.join(self.tmp, "copy-idle")
        shutil.copytree(self.real, copy)
        child = lab.fork(self.store, "kern", "idle", copy)["forked"]
        self.addCleanup(exec_seals.unseal, f"bench-{_wid(copy)}-{child}")
        campaign.setup(self.store, "", child, from_step="doctor")
        plan = lab.merge(self.store, "plan", "kern")
        self.assertEqual(plan["sources"], [])
        self.assertEqual(plan["refused"][0]["bench"], child)


class MapTests(_Lab):
    def test_the_map_draws_a_bench_s_trials_its_requests_and_its_forks_tree(self) -> None:
        lab.request_open(self.store, "kern", mode="study", kind="layout", idea="look at the loop order", token="t1")
        again = lab.request_open(self.store, "kern", mode="study", kind="layout", idea="look", token="t1")
        self.assertEqual(again["request"]["id"], "R1")
        _kernel(self.real, a="0.5")
        campaign.try_trial(self.store, "kern", "[R1] reorder")
        _kernel(self.real, a="0.9")
        campaign.try_trial(self.store, "kern", "worse")
        child = self.fork("cost b", a="0.5", b="0.5")
        found = mapview.answer(self.store, root=self.real)
        self.assertEqual((found["bench"], found["benches"], found["here"]), ("kern", ["kern"], False))
        self.assertEqual(found["baseline"]["value"], 2.0)
        one, two = found["steps"]
        self.assertEqual((one["run_id"], one["axis"], one["verdict"], one["changed"]), ("1", "[R1] reorder", "accept",
                                                                                         ["src/kernel.txt"]))
        self.assertEqual((two["incumbent_run_id"], two["verdict"]), ("1", "reject"))
        self.assertAlmostEqual(two["delta"], 0.4 / 1.5)
        self.assertAlmostEqual(two["regressed"], 0.4 / 1.5)
        self.assertNotIn("near_miss", two)
        request = found["requests"][0]
        self.assertEqual((request["id"], request["status"], request["start_value"]), ("R1", "trying", 2.0))
        self.assertEqual([s["run_id"] for s in request["steps"]], ["1"])
        self.assertEqual([a["id"] for a in request["actions"]], ["drop"])
        self.assertEqual([t["benches"] for t in found["trees"] if t["benches"]], [[child]])
        self.assertEqual([a["id"] for a in found["actions"]], ["request", "profile"])
        fork = mapview.answer(self.store, root=found["trees"][0]["root"])
        self.assertEqual(fork["benches_meta"][0]["fork_of"], "kern")

    def test_a_configuration_kept_is_a_step_whose_gain_counts(self) -> None:
        fields = _fields()
        _write(os.path.join(self.real, "quick.py"),
               open(os.path.join(self.real, "solve.py"), encoding="utf-8").read() + 'print("Elapsed: 0.5 s")\n')
        fields["run"]["cmd"] = fields["run"]["cmd"].replace("solve.py", "quick.py")
        self.assertEqual(campaign.setup(self.store, self.real, "kern", fields=fields)["verdict"], "baseline")
        found = mapview.answer(self.store, root=self.real)
        self.assertEqual((found["steps"][0]["configured"], found["steps"][0]["value"]), (["run"], 0.5))
        self.assertEqual(found["benches_meta"][0]["gain"], 0.75)

    def test_the_picker_says_how_a_closed_campaign_ended(self) -> None:
        self.assertEqual(mapview.answer(self.store, root=self.real)["benches_meta"][0]["closed"], "")
        campaign.decide(self.store, "kern", "end")
        self.assertEqual(mapview.answer(self.store, root=self.real)["benches_meta"][0]["closed"], "ended")

    def test_a_merge_and_what_merging_promises(self) -> None:
        a = self.fork("cost a", a="0.2")
        b = self.fork("cost b", b="0.3")
        copy = campaign.Bench.open(self.store, a).ws.root
        promised = mapview.forecast(self.store, [a, b])
        self.assertEqual([s["bench"] for s in promised["sources"]], [a, b])
        self.assertEqual(promised["pairs"][0]["shared"], ["src/kernel.txt"])
        step = lab.merge(self.store, "start", "kern", [a, b])
        drawn = mapview.answer(self.store, "kern", root=self.real)["merge"]
        self.assertEqual((drawn["phase"], [m["bench"] for m in drawn["merged"]]), ("measure", [a]))
        self.assertTrue(copy)
        self.assertEqual(step["next"]["tool"], "bench_try")


class ProfileTests(_Lab):
    def test_an_unknown_level_or_profiler_is_refused(self) -> None:
        with self.assertRaises(BenchError):
            profiles.profile(self.store, "kern", "everything")
        with self.assertRaises(BenchError):
            profiles.profile(self.store, "kern", "file", tool="nope")

    def test_a_profile_names_the_trial_on_disk_and_lands_in_the_store(self) -> None:
        with mock.patch.object(profiles.profiling, "profile", return_value={}) as run, \
                mock.patch.object(profiles.profiling, "top", return_value={"files": []}):
            res = profiles.profile(self.store, "kern", "file")
        self.assertEqual(res["of"], "trial-0")
        self.assertTrue(res["dir"].startswith(self.store.dir))
        self.assertEqual(run.call_args.kwargs["level"], "file")
        _kernel(self.real, a="0.7")
        with mock.patch.object(profiles.profiling, "profile", return_value={}), \
                mock.patch.object(profiles.profiling, "top", return_value={}):
            self.assertEqual(profiles.profile(self.store, "kern", "file")["of"], "edited")

    def test_a_kept_profile_is_reused_for_its_own_tool_only(self) -> None:
        kept = {"tool": "py-spy", "files": {"solve.py": 1.0}}
        with mock.patch.object(profiles.profiling, "kept", return_value=kept), \
                mock.patch.object(profiles.profiling, "profile", return_value=kept) as run, \
                mock.patch.object(profiles.profiling, "top", return_value={}):
            profiles.profile(self.store, "kern", "file", tool="py-spy")
            self.assertEqual(run.call_count, 0)
            profiles.profile(self.store, "kern", "file", tool="cprofile")
            self.assertEqual(run.call_count, 1)

    def test_a_profile_is_of_the_code_it_was_taken_on(self) -> None:
        """Two edits no trial measured share a directory, not a profile; the same code, its
        build unchanged, keeps its own."""
        def taken() -> dict:
            return profiles.profile(self.store, "kern", "file", tool="cprofile")["view"]
        # What the profile shows is when it was taken: a run of its own prints a new one.
        with mock.patch.object(profiles.profiling.cpu, "sample", side_effect=lambda *_a, **_k: {
                "samples": 1, "files": {f"run-{sample.call_count}": 1.0}, "outside": {}}) as sample:
            _kernel(self.real, a="0.7")
            self.assertEqual(taken()["files"], {"run-1": 1.0})
            self.assertEqual(taken()["files"], {"run-1": 1.0})
            _kernel(self.real, a="0.6")
            self.assertEqual(taken()["files"], {"run-2": 1.0})

    def test_what_a_profile_s_build_writes_is_no_edit_of_the_next_trial(self) -> None:
        def git(*args: str) -> None:
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.real, check=True,
                           capture_output=True)
        _write(os.path.join(self.real, "build.py"), "open('tool.bin', 'a').write('x')\n")
        _write(os.path.join(self.real, "tool.bin"), "x")
        git("init", "-q")
        git("add", "-A")
        git("commit", "-qm", "start")
        campaign.decide(self.store, "kern", "end")
        campaign.setup(self.store, self.real, "kern", fields={**_fields(), "build": {"cmd": f"{sys.executable} build.py"}})
        profiles.profile(self.store, "kern", "file", tool="cprofile")
        _kernel(self.real, a="0.5")
        self.assertEqual(campaign.try_trial(self.store, "kern", "cheaper")["verdict"], "accept")

    def test_a_profile_knows_what_the_trial_s_run_learnt(self) -> None:
        with mock.patch.object(profiles.profiling, "profile", return_value={}) as run, \
                mock.patch.object(profiles.profiling, "top", return_value={}):
            profiles.profile(self.store, "kern", "file")
            own = run.call_args.kwargs["measured"]
            _kernel(self.real, a="0.7")
            profiles.profile(self.store, "kern", "file")
            edited = run.call_args.kwargs["measured"]
        self.assertGreater(own.wall_s, 0)
        self.assertGreater(own.peak_mb, 0)
        self.assertTrue([p for p in own.fingerprint["programs"] if "python" in p], own)
        # Code no trial ran: the command is known, its time and memory are not.
        self.assertEqual((edited.wall_s, edited.peak_mb, edited.fingerprint), (None, None, own.fingerprint))

    def test_a_view_perf_lacks_asks_for_the_admin_command(self) -> None:
        with mock.patch.object(profiles.profiling, "profile", return_value={}), \
                mock.patch.object(profiles.profiling, "top", side_effect=lambda _p, level, focus: (
                    {"unavailable": "perf is blocked"} if level == "counters" else {"files": []})), \
                mock.patch.object(profiles.profiling.cpu, "perf_admin", return_value="sudo sysctl x=1"):
            res = profiles.profile(self.store, "kern", ["file", "counters"])
            self.assertEqual(res["admin"], {"command": "sudo sysctl x=1", "levels": ["counters"]})
            self.assertEqual(res["next"]["tool"], "ask_user_question")
            self.assertIn("sudo sysctl x=1", res["next"]["args"]["questions"][0]["question"])
            self.assertNotIn("admin", profiles.profile(self.store, "kern", "file"))

    def test_perf_s_admin_command_is_named_only_when_the_kernel_blocks_it(self) -> None:
        from mimir.shared.bench.profiling import cpu
        with mock.patch.object(cpu.shutil, "which", return_value="/usr/bin/perf"), \
                mock.patch.object(cpu, "_root", return_value=False):
            for level, said in ((4, cpu.PERF_ADMIN), (2, ""), (None, "")):
                with mock.patch.object(cpu, "_paranoid", return_value=level):
                    self.assertEqual(cpu.perf_admin(), said)

    def test_the_declared_peak_bandwidth_reaches_a_counters_profile(self) -> None:
        bench = campaign.Bench.open(self.store, "kern")
        target = config_mod.Target(peak_bandwidth_gbytes_per_s=200.0)
        with mock.patch.object(campaign.Bench, "open", return_value=dataclasses.replace(bench, cfg=dataclasses.replace(
                    bench.cfg, target=target))), \
                mock.patch.object(profiles.profiling, "profile", return_value={}) as run, \
                mock.patch.object(profiles.profiling, "top", return_value={}):
            profiles.profile(self.store, "kern", "counters")
        self.assertEqual(run.call_args.kwargs["peak_gbytes_per_s"], 200.0)


class ServerTests(_Lab):
    def test_the_tools_answer_through_the_server(self) -> None:
        from mimir.servers.lab import asks, server_lab
        with mock.patch("mimir.servers.lab.server_lab.BenchStore.at", return_value=self.store):
            opened = asyncio.run(server_lab.lab_map(op="open", name="kern", idea="tile the loop"))
            self.assertEqual(opened["request"]["id"], "R1")
            listed = asyncio.run(server_lab.lab_map(op="list", name="kern"))
            self.assertEqual(len(listed["requests"]), 1)
            bad = asyncio.run(server_lab.lab_map(op="nope", name="kern"))
            self.assertEqual(bad["status"], "error")
            missing = asyncio.run(server_lab.lab_merge(op="next", name="kern"))
            self.assertEqual(missing["status"], "error")
            self.assertIn("lab_merge", missing["hint"])
            self.assertEqual(server_lab.map_state({"root": self.real})["benches"], ["kern"])
            self.assertIn("lab_map(op='open', name=\"kern\"", asks.open_request(
                token="t", mode="try", kind="layout", targets='[{"file": "src/kernel.txt", "share": 0.4}]',
                idea="tile", bench="kern"))


if __name__ == "__main__":
    unittest.main()
