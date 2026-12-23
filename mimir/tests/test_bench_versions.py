"""A runnable copy of a version, and a modest gain measured again from such copies by turns."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from mimir.shared import exec_seals
from mimir.shared.bench import campaign, config, snapshots, versions
from mimir.shared.bench.store import BenchStore
from mimir.shared.bench.workspace import Workspace
from mimir.shared.paths.state import workspace_id

# The time is a cost times what the machine is worth now, read from outside the project.
SOLVER = """\
import os, sys
import numpy as np
cfg = dict(line.split("=") for line in open("src/kernel.txt").read().split())
np.save(os.path.join(sys.argv[1], "field.npy"), np.arange(8.0))
print("Elapsed:", float(cfg["cost"]) * float(open(sys.argv[2]).read()), "s")
"""


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class _Tree(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = os.path.join(self.tmp, "real")
        self.to = os.path.join(self.tmp, "copy")

    def write(self, rel: str, text: str) -> str:
        path = os.path.join(self.real, rel)
        _write(path, text)
        return path


class CopyTests(_Tree):
    def keep(self, cmd: str, paths: tuple[str, ...] = ("src/",)) -> str:
        cfg = config.parse(config.dumps({"name": "k", "code": {"paths": list(paths)}, "run": {"cmd": cmd},
                                         "goal": {"minimize": "time_s"}}), "k")
        self.ws = Workspace.at(self.real)
        files = snapshots.take(self.ws, os.path.join(self.tmp, "blobs"), self.ws.expand(list(paths)))
        return versions.keep(self.ws, cfg, files, self.to, time.time() + 1)

    def test_the_copy_keeps_its_version_and_shares_the_large_files(self) -> None:
        self.write("src/a.c", "one")
        with mock.patch.object(versions, "_SMALL", 100):
            self.write("mesh.dat", "x" * 1000)
            os.symlink(os.path.join(self.real, "src", "a.c"), os.path.join(self.real, "current.c"))
            self.assertEqual(self.keep("./run mesh.dat"), "")
        self.write("src/a.c", "two")
        for name in ("src/a.c", "current.c"):
            with open(os.path.join(self.to, name)) as fh:
                self.assertEqual(fh.read(), "one", name)
        self.assertTrue(os.path.islink(os.path.join(self.to, "mesh.dat")))
        self.assertEqual(versions.unusable(self.ws, self.to), "")
        self.write("mesh.dat", "y" * 1001)
        self.assertIn("mesh.dat", versions.unusable(self.ws, self.to))

    def test_what_leads_back_to_the_project_is_refused(self) -> None:
        self.write("src/a.py", "x = 1\n")
        self.write("data/in.txt", "1")
        script = self.write("run.sh", f"cd {self.real} && ./solver\n")
        self.assertIn("run.sh", self.keep("sh run.sh"))
        self.assertFalse(os.path.isdir(self.to))
        _write(script, "./solver\n")
        self.assertEqual(self.keep("sh run.sh"), "")
        self.assertIn("run.cmd", self.keep(f"sh {self.real}/run.sh"))
        with mock.patch.dict(os.environ, {"PYTHONPATH": os.path.join(self.real, "src")}):
            self.assertIn("PYTHONPATH", self.keep(f"{sys.executable} src/a.py"))
        self.assertEqual(self.keep(f"{sys.executable} src/a.py"), "")

    def test_a_program_built_outside_the_project_is_refused(self) -> None:
        self.write("src/a.c", "one")
        outside = os.path.join(self.tmp, "build", "solver")
        os.makedirs(os.path.dirname(outside))
        shutil.copy(shutil.which("true") or "", outside)
        self.assertIn("built outside", self.keep(f"{outside} --fast"))
        self.write("run.sh", f"exec {outside}\n")
        self.assertIn("built outside", self.keep("sh run.sh"))
        self.assertEqual(self.keep("true"), "")

    @unittest.skipUnless(shutil.which("gcc") and shutil.which("readelf"), "needs gcc and readelf")
    def test_a_program_bound_to_the_project_s_library_is_refused(self) -> None:
        self.write("src/f.c", "int f(void){return 1;}\n")
        self.write("src/main.c", "int f(void); int main(void){return f() - 1;}\n")

        def link(rpath: str) -> None:
            subprocess.run(["gcc", "-shared", "-fPIC", "-o", "libf.so", "src/f.c"], cwd=self.real, check=True)
            subprocess.run(["gcc", "-o", "main", "src/main.c", "-L.", "-lf", f"-Wl,-rpath,{rpath}"], cwd=self.real, check=True)
        link(self.real)
        self.assertIn("rpath", self.keep("./main"))
        link("$ORIGIN")
        self.assertEqual(self.keep("./main"), "")
        self.assertEqual(subprocess.run(["./main"], cwd=self.to).returncode, 0)


class ConfirmTests(_Tree):
    """A machine that speeds up between two trials is no gain; an edit is one whenever drawn."""

    def setUp(self) -> None:
        super().setUp()
        self.pace = os.path.join(self.tmp, "pace")
        _write(self.pace, "1.0")
        self.write("solve.py", SOLVER)
        self.write("src/kernel.txt", "cost=2.0\n")
        env = mock.patch.dict(os.environ, {"MIMIR_BENCH_DIR": os.path.join(self.tmp, "benches")})
        env.start()
        self.addCleanup(env.stop)
        self.store = BenchStore.at()
        self.addCleanup(exec_seals.unseal, f"bench-{workspace_id(self.real)}-k")

    def setup_bench(self, cmd: str = "") -> None:
        fields = {"name": "k", "code": {"paths": ["src/"]}, "goal": {"minimize": "time_s"},
                  "run": {"cmd": cmd or f"{sys.executable} solve.py {{trial.outputs}} {self.pace}", "repeat": 3,
                          "time": {"regex": r"Elapsed:\s+([0-9.]+)", "unit": "s"}}}
        self.assertEqual(campaign.setup(self.store, self.real, "k", fields=fields)["status"], "ok")

    def test_an_edit_worth_a_tenth_is_confirmed_from_the_copies(self) -> None:
        self.setup_bench()
        self.write("src/kernel.txt", "cost=1.8\n")
        res = campaign.try_trial(self.store, "k", "a tenth")
        self.assertEqual((res["verdict"], res["kind"], res["again"]["confirmed"]), ("accept", "improved", True), res)
        self.assertEqual((res["again"]["trial"], res["again"]["best"]), (1.8, 2.0))
        self.assertIn("confirmed, by turns", res["why"])
        with open(os.path.join(self.real, "src", "kernel.txt")) as fh:
            self.assertEqual(fh.read(), "cost=1.8\n")
        self.write("src/kernel.txt", "cost=1.6\n")
        res = campaign.try_trial(self.store, "k", "another tenth, against the new best")
        self.assertEqual((res["verdict"], res["again"]["best"]), ("accept", 1.8), res)

    def test_a_machine_that_sped_up_is_no_gain(self) -> None:
        self.setup_bench()
        _write(self.pace, "0.9")
        self.write("src/kernel.txt", "cost=2.0\nnote=x\n")
        res = campaign.try_trial(self.store, "k", "nothing, on a faster clock")
        self.assertEqual((res["verdict"], res["kind"]), ("reject", "not_confirmed"), res)
        self.assertEqual(res["best"]["trial"], 0)

    def test_a_large_gain_is_not_measured_again(self) -> None:
        self.setup_bench()
        self.write("src/kernel.txt", "cost=1.0\n")
        self.assertNotIn("again", campaign.try_trial(self.store, "k", "half"))

    def test_a_gain_that_cannot_be_measured_again_is_kept_and_said(self) -> None:
        self.write("run.sh", f"cd {self.real} && {sys.executable} solve.py $1 $2\n")
        self.setup_bench(cmd=f"sh run.sh {{trial.outputs}} {self.pace}")
        self.write("src/kernel.txt", "cost=1.8\n")
        res = campaign.try_trial(self.store, "k", "a tenth")
        self.assertEqual(res["verdict"], "accept", res)
        self.assertTrue(any("measured once" in w and "run.sh" in w for w in res["warnings"]), res["warnings"])


if __name__ == "__main__":
    unittest.main()
