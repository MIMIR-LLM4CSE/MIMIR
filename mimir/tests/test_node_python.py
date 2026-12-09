"""The Python a job runs MIMIR's side with, found on the compute node from what the job
needs: the generated lines run under bash with made-up interpreters and a made-up
``module``, the proxy's requirements and registration, and the report a run's status
gives when nothing fitted.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest

from mimir.shared.cluster import node_runtime
from mimir.shared.cluster import script as job_script
from mimir.servers.proxy._lib import node_python, procs
from mimir.tests.support.proxy import _FakeSbatchTest, _TmpStorageTest, server_proxy


def _executable(path: str, body: str) -> None:
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)


class ResolutionOnTheNodeTests(unittest.TestCase):
    """``node_python_lines`` under bash: an interpreter that lacks a module the job needs
    is passed over for one that has it, wherever that one comes from."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        mods = os.path.join(self.tmp, "site-packages")
        os.makedirs(mods)
        open(os.path.join(mods, "fieldlib.py"), "w").close()
        # ``plain`` has the standard library only, ``full`` imports fieldlib too.
        self.plain, self.full = (os.path.join(self.tmp, d) for d in ("plain", "full"))
        for folder, env in ((self.plain, ""), (self.full, f"PYTHONPATH={mods} ")):
            os.makedirs(folder)
            _executable(os.path.join(folder, "python3"), f'{env}exec {sys.executable} "$@"\n')
        # A name of its own too: on a PATH, a name finds its first holder only.
        os.symlink(os.path.join(self.full, "python3"), os.path.join(self.full, "python3.11"))
        self.loads = os.path.join(self.tmp, "loads")
        self.cache = os.path.join(self.tmp, "cache")

    def _module(self, avail: list[str], provides: dict[str, str]) -> str:
        """A ``module`` listing *avail* (headers and tags as sites print them) whose
        ``load`` puts *provides*' folder on PATH, and fails for any other name."""
        cases = " ".join(f"{name}) PATH={folder}:$PATH ;;" for name, folder in provides.items())
        listing = "\\n".join(["/opt/modulefiles:", *avail])
        return ("module() {\n"
                f"  case \"$1\" in -t) echo listed >> {self.loads}; printf '{listing}\\n' >&2 ;;\n"
                f"  load) echo \"load $2\" >> {self.loads}; case \"$2\" in {cases} *) return 1 ;; esac ;;\n"
                "  esac\n}\n")

    def _run(self, lines: list[str], prefix: str = "", path: str = "") -> subprocess.CompletedProcess:
        script = prefix + "\n".join(lines + ['echo "PY=$_MIMIR_PY"'])
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={"HOME": self.tmp,
                                   "PATH": f"{path or self.plain}:/usr/bin:/bin"})

    def _lines(self, **kw) -> list[str]:
        kw.setdefault("requires", ["fieldlib"])
        return (job_script.node_python_lines(**kw)
                + job_script.node_python_refusal(kw["requires"], "declare it"))

    def test_the_one_on_the_path_that_imports_what_is_needed(self) -> None:
        res = self._run(self._lines(), path=f"{self.plain}:{self.full}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"PY={self.full}/python3.11", res.stdout)

    def test_a_site_module_providing_one_is_loaded_and_remembered(self) -> None:
        lines = self._lines(cache_dir=self.cache)
        # Every module named for a Python is tried, and what each lacks is reported.
        res = self._run(lines, prefix=self._module(
            ["python/", "python/3.12", "miniforge3/24(default)", "cmake/3"],
            {"python/3.12": self.plain}))
        self.assertEqual(res.returncode, job_script.NODE_PYTHON_EXIT, res.stderr)
        report = job_script.node_python_report(res.stderr)
        self.assertEqual(report["needs"], "Python >= 3.10, fieldlib")
        tried = "\n".join(report["tried"])
        self.assertRegex(tried, r"module python/3.12: .*lacks fieldlib")
        self.assertIn("module miniforge3/24: does not load", tried)
        self.assertNotIn("cmake", res.stderr)
        # The one that fits is loaded in the job's shell, said, and remembered.
        module = self._module(["python/3.12", "Anaconda3/2024"],
                              {"python/3.12": self.plain, "Anaconda3/2024": self.full})
        res = self._run(lines, prefix=module)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"PY={self.full}/python3\n", res.stdout)
        self.assertIn("(module load Anaconda3/2024)", res.stderr)
        cached, = os.listdir(self.cache)
        with open(os.path.join(self.cache, cached)) as fh:
            self.assertIn("modules=Anaconda3/2024", fh.read())
        # The next job on such a node loads it without listing the modules again.
        os.remove(self.loads)
        res = self._run(lines, prefix=module)
        self.assertIn(f"PY={self.full}/python3", res.stdout)
        with open(self.loads) as fh:
            self.assertNotIn("listed", fh.read())

    def test_the_declared_setup_runs_first(self) -> None:
        res = self._run(self._lines(setup=[f"export PATH={self.full}:$PATH"]))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"PY={self.full}/python3", res.stdout)

    def test_a_declared_interpreter_comes_first_and_is_reported_when_missing(self) -> None:
        res = self._run(self._lines(explicit=f"{self.full}/python3"),
                        path=f"{self.plain}:{self.full}")
        self.assertIn(f"PY={self.full}/python3", res.stdout)
        res = self._run(self._lines(explicit="/nowhere/python3"))
        self.assertEqual(res.returncode, 78)
        report = job_script.node_python_report(res.stderr)
        self.assertEqual(report["tried"][0], "python_executable /nowhere/python3: not found")
        self.assertIn(f"({self.plain}/python3): ", "\n".join(report["tried"]))

    def test_nothing_needed_beyond_the_standard_library(self) -> None:
        res = self._run(self._lines(requires=[]))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("PY=", res.stdout)


class RequirementsTests(unittest.TestCase):
    """What MIMIR's node-side code imports depends on the proxy's output."""

    def test_a_field_output_needs_numpy(self) -> None:
        self.assertEqual(node_python.requirements({}), ["numpy"])     # npz by default
        self.assertEqual(node_python.requirements({"output_format": "raw_float64"}), ["numpy"])
        self.assertEqual(node_python.requirements({"output_format": "none"}), [])

    def test_the_declared_modules_are_added(self) -> None:
        self.assertEqual(node_python.requirements(
            {"output_format": "none", "python_requires": ["scipy.sparse", "h5py"]}),
            ["h5py", "scipy.sparse"])


class RegistrationTests(_FakeSbatchTest):
    """``proxy_manage`` takes what the node needs, and the job script carries it."""

    def test_bad_declarations_are_refused(self) -> None:
        for metadata in ({"node_setup": ["module load a\nmodule load b"]},
                         {"node_setup": ["#SBATCH --exclusive"]},
                         {"node_setup": "module load a"},
                         {"python_requires": ["numpy; import os"]},
                         {"python_executable": "/opt/py\n#BSUB -x"}):
            with self.subTest(metadata=metadata):
                self.assertEqual(self._register(metadata=metadata)["status"], "error")

    def test_the_job_finds_its_python_after_the_declared_setup(self) -> None:
        self._session(metadata={"node_setup": ["module load toolchain"],
                                "python_requires": ["h5py"]})
        res = server_proxy.proxy_manage(op="update", name="tiny", confirm=True,
                                        metadata={"python_executable": "/opt/env/bin/python"})
        self.assertEqual(res["status"], "ok", res)
        res = server_proxy.proxy_cluster(proxy_name="tiny", op="eval", partition="debug",
                                         confirm=True)
        self.assertEqual(res.get("status"), "ok", msg=res)
        script, = self._submitted_scripts()
        self.assertLess(script.index("module load toolchain"), script.index("_mimir_probe="))
        self.assertRegex(script, r"for n in \[.*h5py.*numpy.*\]:")
        self.assertIn("/opt/env/bin/python", script)
        self.assertIn(node_runtime.interpreters_dir(self.st.dir), script)
        self.assertIn(f"exit {job_script.NODE_PYTHON_EXIT}", script)


class AStatusSaysWhatTheNodeLackedTests(_TmpStorageTest):
    """A job stopped for want of an interpreter reads as that, with what to declare."""

    def test_the_report_reaches_the_run_status(self) -> None:
        run_dir = os.path.join(self.root, "run")
        os.makedirs(run_dir)
        with open(procs.run_log_path(run_dir), "w") as fh:
            fh.write("building\n" + job_script.NODE_PYTHON_MISSING
                     + " (Python >= 3.10, numpy). Tried:\n  module python/3.9: 3.9 (needs >= 3.10)\n"
                     "[mimir] declare it\n")
        state = procs.run_state(run_dir)
        self.assertEqual(state["state"], "crashed")
        self.assertEqual(state["node_python"], {
            "needs": "Python >= 3.10, numpy",
            "tried": ["module python/3.9: 3.9 (needs >= 3.10)"]})
        self.assertIn("node_setup", state["hint"])

    def test_an_ordinary_crash_says_nothing_of_it(self) -> None:
        run_dir = os.path.join(self.root, "run2")
        os.makedirs(run_dir)
        with open(procs.run_log_path(run_dir), "w") as fh:
            fh.write("Segmentation fault\n")
        self.assertNotIn("node_python", procs.run_state(run_dir))


class TheCacheOutlivesTheCopiesTests(unittest.TestCase):
    def test_pruning_old_copies_keeps_the_interpreters(self) -> None:
        with tempfile.TemporaryDirectory() as store:
            kept = node_runtime.interpreters_dir(store)
            os.makedirs(kept)
            old = time.time() - 60 * 86400
            os.utime(kept, (old, old))
            node_runtime._prune(os.path.dirname(kept), "current")
            self.assertTrue(os.path.isdir(kept))


if __name__ == "__main__":
    unittest.main()
