"""The Python a node probe runs with, found on the compute node: the generated lines run
under bash with made-up interpreters and a made-up ``module``."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

from mimir.shared.cluster import script as job_script


def _executable(path: str, body: str) -> None:
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)


class ResolutionOnTheNodeTests(unittest.TestCase):
    """``node_python_lines`` under bash: an interpreter too old is passed over for one
    that fits, wherever that one comes from."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # ``old`` answers the probe as a Python 3.9 would, ``good`` is this interpreter.
        self.old, self.good = (os.path.join(self.tmp, d) for d in ("old", "good"))
        os.makedirs(self.old)
        os.makedirs(self.good)
        _executable(os.path.join(self.old, "python3"), 'printf "3.9 (needs >= 3.10)"; exit 1\n')
        _executable(os.path.join(self.good, "python3"), f'exec {sys.executable} "$@"\n')
        # A name of its own too: on a PATH, a name finds its first holder only.
        os.symlink(os.path.join(self.good, "python3"), os.path.join(self.good, "python3.11"))
        self.loads = os.path.join(self.tmp, "loads")
        # The tools the lines use, without the machine's own interpreters beside them.
        self.tools = os.path.join(self.tmp, "tools")
        os.makedirs(self.tools)
        for tool in ("sed", "grep", "sort", "head", "uname", "tr"):
            os.symlink(shutil.which(tool), os.path.join(self.tools, tool))

    def _module(self, avail: list[str], provides: dict[str, str]) -> str:
        """A ``module`` listing *avail* (headers and tags as sites print them) whose
        ``load`` puts *provides*' folder on PATH, and fails for any other name."""
        cases = " ".join(f"{name}) PATH={folder}:$PATH ;;" for name, folder in provides.items())
        listing = "\\n".join(["/opt/modulefiles:", *avail])
        return ("module() {\n"
                f"  case \"$1\" in -t) echo listed >> {self.loads}; printf '{listing}\\n' >&2 ;;\n"
                f"  load) echo \"load $2\" >> {self.loads}; case \"$2\" in {cases} *) return 1 ;; esac ;;\n"
                "  esac\n}\n")

    def _run(self, prefix: str = "", path: str = "") -> subprocess.CompletedProcess:
        # The interpreter running this test is a candidate by its own path, and the
        # checkout's portable venv by its folder: hide both.
        with unittest.mock.patch.object(job_script.sys, "executable", "/nowhere/python3"), \
                unittest.mock.patch.object(job_script, "PACKAGE_PARENT", "/nowhere"):
            lines = job_script.node_python_lines()
        script = prefix + "\n".join(lines + ['echo "PY=$_MIMIR_PY"',
                                             'printf "%s\\n" "$_MIMIR_PY_TRIED"'])
        # MIMIR's own launcher is not a candidate either.
        env = {"HOME": self.tmp, "PATH": f"{path or self.old}:{self.tools}",
               "MIMIR_STATE_HOME": os.path.join(self.tmp, "none")}
        return subprocess.run([shutil.which("bash") or "bash", "-c", script], capture_output=True, text=True, env=env)

    def test_the_one_on_the_path_that_fits(self) -> None:
        res = self._run(path=f"{self.old}:{self.good}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"PY={self.good}/python3.11", res.stdout)

    def test_a_site_module_providing_one_is_loaded(self) -> None:
        res = self._run(prefix=self._module(
            ["python/", "python/3.12", "miniforge3/24(default)", "Anaconda3/2024", "cmake/3"],
            {"python/3.12": self.old, "Anaconda3/2024": self.good}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"PY={self.good}/python3\n", res.stdout)
        self.assertIn("(module load Anaconda3/2024)", res.stderr)
        self.assertRegex(res.stdout, r"module python/3.12: .*needs >= 3.10")
        self.assertIn("module miniforge3/24: does not load", res.stdout)
        with open(self.loads) as fh:
            self.assertNotIn("cmake", fh.read())


if __name__ == "__main__":
    unittest.main()
