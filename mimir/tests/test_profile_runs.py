"""A profile's runs: GPU tools stood in for by scripts that write what the real ones do, and
the CPU's own; the tool found, tried and passed over; a run that crashes under one; one
run's files never read with another's; a build without line tables given them."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from mimir.shared.bench import device_memory, profiling
from mimir.shared.bench.config import BenchConfig, Build, Goal, Run
from mimir.shared.bench.profiling import Measured, cpu, describe, gpu, lines, tools
from mimir.shared.bench.workspace import Workspace

# Each stand-in runs the program it is given, and ends as it does.
_NSYS = """\
args = sys.argv[1:]
if args[0] == "stats":
    with open(args[args.index("--output") + 1] + "_cuda_gpu_kern_sum.csv", "w") as fh:
        fh.write('"Time (%)","Total Time (ns)","Instances","Name"\\n"100","500000000","40","stencil(float *)"\\n')
    sys.exit()
rep = args[args.index("-o") + 1]
code = subprocess.run(args[args.index("-o") + 2:]).returncode
if "BLIND" not in os.environ:
    open(rep + ".nsys-rep", "w").close()
sys.exit(code)
"""
_NVIDIA_SMI = """\
if "-L" in sys.argv:
    print("GPU 0: a device")
elif "--query-gpu=index,utilization.gpu,memory.used" in sys.argv:
    print("index, utilization.gpu [%], memory.used [MiB]\\n0, 60, 900")
else:
    print("pid, used_gpu_memory [MiB]")
"""
_ROCPROFV3 = """\
args = sys.argv[1:]
out, program = args[args.index("-d") + 1], args[args.index("--") + 1:]
here = os.path.join(out, "host", str(os.getpid()))
os.makedirs(here)
with open(os.path.join(here, "run_kernel_stats.csv"), "w") as fh:
    fh.write('"Name","Calls","TotalDurationNs"\\n"stencil(float*) [clone .kd]","40","250000000"\\n')
with open(os.path.join(here, "run_counter_collection.csv"), "w") as fh:
    fh.write('"Kernel_Name","Counter_Name","Counter_Value"\\n'
             '"stencil(float*) [clone .kd]","VALUBusy","80"\\n"stencil(float*) [clone .kd]","VALUBusy","60"\\n'
             '"stencil_edges(float*) [clone .kd]","VALUBusy","10"\\n')
sys.exit(subprocess.run(program).returncode)
"""
_ROCPROF = """\
args = sys.argv[1:]
if args == ["--version"]:
    sys.exit()
out = args[args.index("-o") + 1]
with open(out.replace(".csv", ".stats.csv"), "w") as fh:
    fh.write('"Name","Calls","TotalDurationNs"\\n"stencil(float*)","40","250000000"\\n')
with open(out.replace(".csv", ".hip_stats.csv"), "w") as fh:
    fh.write('"Name","Calls","TotalDurationNs"\\n"hipLaunchKernel","40","900000000"\\n')
sys.exit(subprocess.run(args[args.index("-o") + 2:]).returncode)
"""
_ROCM_SMI = """\
if "--csv" in sys.argv:
    print("device,GPU use (%),VRAM Total Memory (B),VRAM Total Used Memory (B)\\ncard0,50,17163091968,1048576000")
else:
    print("GPU[0] : GPU use (%): 50")
"""
_NCU = """\
args = sys.argv[1:]
if args == ["--version"]:
    sys.exit()
with open(os.environ["NCU_CALLS"], "a") as fh:
    fh.write(" ".join(args) + "\\n")
with open(args[args.index("--log-file") + 1], "w") as fh:
    if "LOCKED" in os.environ:
        fh.write("==ERROR== ERR_NVGPUCTRPERM\\n")
    elif "--launch-skip" not in args or "FEW" not in os.environ:
        fh.write('"ID","Kernel Name","sm__throughput.avg.pct_of_peak_sustained_elapsed"\\n"","","%"\\n"0","stencil","34.0"\\n')
"""
_STANDINS = {"nsys": _NSYS, "nvidia-smi": _NVIDIA_SMI, "ncu": _NCU, "rocprofv3": _ROCPROFV3, "rocprof": _ROCPROF,
             "rocm-smi": _ROCM_SMI}


class _Dir(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)

    def write(self, rel: str, text: str, mode: int = 0o644) -> str:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def install(self, *names: str, where: str = "bin") -> None:
        for name in names:
            self.write(f"{where}/{name}", f"#!{sys.executable}\nimport os, subprocess, sys\n{_STANDINS[name]}", 0o755)

    def env(self, **values: str) -> None:
        patched = mock.patch.dict(os.environ, values)
        patched.start()
        self.addCleanup(patched.stop)


class GpuRunTests(_Dir):
    def setUp(self) -> None:
        super().setUp()
        self.env(PATH=f"{self.root}/bin:{os.path.dirname(sys.executable)}:/usr/bin:/bin", CUDA_HOME="", ROCM_PATH="",
                 NCU_CALLS=os.path.join(self.root, "ncu.calls"))
        # What this machine may hold of the real suites is not what is tested.
        found = tools.find
        patched = mock.patch.object(tools, "find", side_effect=lambda name: found(name) if os.path.exists(
            os.path.join(self.root, "bin", name)) else ("", f"{name} is not there"))
        patched.start()
        self.addCleanup(patched.stop)

    def profile(self, vendor: str, argv: list[str] | None = None, level: str = "file", focus: str = "",
                measured: Measured = Measured(wall_s=1.0)) -> dict:
        with mock.patch.object(gpu, "gpu_vendor", return_value=vendor), \
                mock.patch.object(profiling, "choose", return_value=("", "no CPU profiler")):
            return profiling.profile(argv or ["sleep", "0.5"], self.out, self.root, [], level=level, focus=focus,
                                     measured=measured)

    def test_the_first_tool_that_works_is_taken_and_the_others_said(self) -> None:
        for vendor, installed, tool, busy in (("nvidia", ("nsys", "nvidia-smi"), "nsys", 0.5),
                                              ("nvidia", ("nvidia-smi",), "nvidia-smi", 0.6),
                                              ("amd", ("rocprofv3", "rocm-smi"), "rocprofv3", 0.25),
                                              ("amd", ("rocprof",), "rocprof", 0.25),
                                              ("amd", ("rocm-smi",), "rocm-smi", 0.5)):
            with self.subTest(tool):
                shutil.rmtree(os.path.join(self.root, "bin"), ignore_errors=True)
                self.install(*installed)
                found = self.profile(vendor)["gpu"]
                self.assertEqual((found["tool"], found["busy"]), (tool, busy), found)
                before = gpu.TRACERS[vendor][:gpu.TRACERS[vendor].index(tool)]
                for name in before:
                    self.assertIn(f"{name} is not there", found["note"])
                self.assertEqual(found.get("missing", []), list(before))
                if tool.endswith("smi"):
                    self.assertEqual(found["kernels"], {})
                    self.assertIn("no kernel, copy or file is seen", found["note"])

    def test_a_tracer_that_sees_nothing_gives_way_to_the_next(self) -> None:
        self.install("nsys", "nvidia-smi")
        self.env(BLIND="1")
        with mock.patch.object(tools, "find", side_effect=lambda name: (f"{self.root}/bin/{name}", "")):
            found = self.profile("nvidia")["gpu"]
        self.assertEqual(found["tool"], "nvidia-smi")
        self.assertIn("nsys was tried: it wrote no report", found["note"])

    def test_a_second_profile_does_not_add_to_the_first(self) -> None:
        self.install("rocprofv3")
        first = self.profile("amd")["gpu"]
        self.assertEqual(self.profile("amd")["gpu"]["kernels"], first["kernels"])

    def test_one_kernel_s_counters_are_not_another_s(self) -> None:
        self.install("rocprofv3")
        for name, mean, launches in (("stencil", 70.0, 2), ("stencil_edges", 10.0, 1), ("stencil", 70.0, 2)):
            found = self.profile("amd", level="kernel", focus=name)["kernel_detail"]
            self.assertEqual((found["sm_pct"], found["launches"]), (mean, launches), found)

    def test_a_kernel_is_counted_in_the_middle_of_the_run(self) -> None:
        self.install("nsys", "ncu")
        self.write("src/k.cu", "__global__ void stencil(float *a) { a[0] = 1; }\n")
        with mock.patch.object(gpu, "gpu_vendor", return_value="nvidia"):
            profiling.profile(["true"], self.out, self.root, ["src/k.cu"])
            found = profiling.profile(["true"], self.out, self.root, ["src/k.cu"], level="kernel", focus="stencil")
        detail = found["kernel_detail"]
        self.assertEqual((detail["launch"], detail["file"], detail["line"]), (21, "src/k.cu", 1))
        with open(os.environ["NCU_CALLS"]) as fh:
            self.assertIn("--kernel-name regex:^stencil$ --launch-skip 20 --launch-count 1", fh.read())
        # Fewer launches than the trace counted: the first is taken.
        self.env(FEW="1")
        self.assertEqual(self.profile("nvidia", level="kernel", focus="stencil")["kernel_detail"]["launch"], 1)
        self.env(LOCKED="1")
        self.assertIn("NVreg_RestrictProfilingToAdminUsers",
                      self.profile("nvidia", level="kernel", focus="stencil")["kernel_detail"]["unavailable"])

    def test_a_run_that_crashes_under_the_tracer_is_said(self) -> None:
        self.install("nsys", "rocprofv3")
        for vendor, tool in (("nvidia", "nsys"), ("amd", "rocprofv3")):
            with self.subTest(tool):
                found = self.profile(vendor, ["sh", "-c", "exit 3"])["gpu"]
                self.assertTrue(found["partial"])
                self.assertIn(f"exited 3 under {tool}", found["note"])
                self.assertTrue(profiling.top({"gpu": found, "files": {"a": 1}})["gpu"]["partial"])
        self.assertNotIn("partial", self.profile("nvidia")["gpu"])

    def test_the_gpu_side_alone_is_taken_again_once_its_tool_is_there(self) -> None:
        self.install("nvidia-smi")
        kept = {**self.profile("nvidia"), "tool": "perf", "files": {"src/a.c": 1.0}, "outside": {}}
        kept.pop("unavailable")
        self.assertEqual(profiling.lacks(kept, "file"), "")
        self.install("nsys")
        self.assertEqual(profiling.lacks(kept, "file"), profiling.GPU)
        with open(os.path.join(self.out, "profile.json"), "w") as fh:
            json.dump(kept, fh)
        with mock.patch.object(profiling.cpu, "sample", side_effect=AssertionError("the CPU side is kept")):
            again = self.profile("nvidia", level=profiling.GPU)
        self.assertEqual((again["files"], again["gpu"]["tool"]), ({"src/a.c": 1.0}, "nsys"))
        self.assertEqual(profiling.lacks(again, "file"), "")

    def test_an_mpi_run_says_which_rank_is_seen(self) -> None:
        self.install("nsys")
        self.write("bin/mpirun", "#!/bin/sh\nshift 2\nexec \"$@\"\n", 0o755)
        self.assertIn("rank 0 of the MPI run", self.profile("nvidia", ["mpirun", "-n", "2", "true"])["gpu"]["note"])


class ToolTests(_Dir):
    """``node/tool.sh``: where a tool is, and whether it works."""

    def test_a_tool_is_found_where_its_suite_installs_it(self) -> None:
        self.install("nsys", where="cuda/bin")
        with mock.patch.dict(os.environ, {"PATH": f"{os.path.dirname(sys.executable)}:/usr/bin:/bin",
                                          "CUDA_HOME": os.path.join(self.root, "cuda")}):
            self.assertEqual(tools.find("nsys"), (os.path.join(self.root, "cuda/bin/nsys"), ""))

    def test_a_tool_is_found_in_the_site_s_modules(self) -> None:
        self.install("rocprofv3", where="site")
        init = self.write("modules/init/bash", textwrap.dedent(f"""\
            module() {{ [ "$1 $2" = "load rocm" ] && PATH={self.root}/site:$PATH; }}
            """))
        env = {"PATH": f"{os.path.dirname(sys.executable)}:/usr/bin:/bin", "ROCM_PATH": "", "ROCM_HOME": "",
               "MODULESHOME": os.path.dirname(os.path.dirname(init))}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(tools.find("rocprofv3")[0], os.path.join(self.root, "site/rocprofv3"))

    def test_a_tool_that_does_not_work_says_why_and_is_tried_again(self) -> None:
        self.write("bin/nvidia-smi", "#!/bin/sh\necho 'cannot talk to the driver'; exit 9\n", 0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{self.root}/bin:{os.path.dirname(sys.executable)}:/usr/bin:/bin"}):
            path, why = tools.find("nvidia-smi")
            self.assertEqual(path, "")
            self.assertIn("does not work here: cannot talk to the driver", why)
            self.install("nvidia-smi")
            self.assertEqual(tools.find("nvidia-smi"), (os.path.join(self.root, "bin/nvidia-smi"), ""))

    def test_an_offload_runtime_is_the_machine_s_gpu(self) -> None:
        for vendor in ("nvidia", "amd", ""):
            with mock.patch.object(device_memory, "device_vendor", return_value=vendor):
                for runtime in ("accdevice", "omptarget", "gomp-plugin-nvptx"):
                    self.assertEqual(device_memory.vendor_of([runtime, "stdc++"]), vendor, runtime)
        self.assertEqual(device_memory.vendor_of(["gomp", "stdc++"]), "")


_SPIN = """\
double spin(int n) {
  double s = 0;
  for (int k = 0; k < n; k++)
    for (int i = 1; i < 1000; i++) s += 1.0 / (i + k);
  return s;
}
"""
_MAIN = """\
#include <stdio.h>
#include <stdlib.h>
double spin(int n);
int main(int argc, char **argv) { printf("%f\\n", spin(atoi(argv[1]))); return argc > 2 ? 3 : 0; }
"""


class CpuRunTests(_Dir):
    def test_a_run_that_crashes_under_any_profiler_is_said(self) -> None:
        self.write("main.c", _MAIN)
        self.write("spin.c", _SPIN)
        subprocess.run(["gcc", "-g", "-O1", "main.c", "spin.c", "-o", "solver"], cwd=self.root, check=True)
        self.write("w.py", "s = 0\nfor i in range(3000000):\n    s += i\nraise SystemExit('broken')\n")
        script = [sys.executable, "w.py"]
        for tool, argv in (("perf", ["./solver", "100000", "x"]), ("callgrind", ["./solver", "100", "x"]),
                           ("py-spy", script), ("cprofile", [sys.executable, "w2.py"])):
            with self.subTest(tool):
                if cpu.usable(tool, describe(argv)):
                    self.skipTest(f"{tool} does not work here")
                if tool == "cprofile":
                    self.write("w2.py", "sum(i for i in range(10000))\nraise ValueError('broken')\n")
                # Started from the workspace, as a trial is: its relative paths are the workspace's.
                found = profiling.profile(argv, self.out, self.root, ["main.c", "spin.c", "w.py", "w2.py"], tool=tool,
                                          timeout=120)
                said = found.get("note", "") + found.get("unavailable", "")
                self.assertRegex(said, r"the run exited \d under " + tool, found)

    def test_perf_takes_fewer_samples_of_a_long_run(self) -> None:
        self.assertEqual([cpu.perf_hz(s) for s in (None, 2.0, 100.0, 1e6)], [499, 499, 200, 10])

    def test_a_build_without_line_tables_is_given_them(self) -> None:
        if cpu.usable("perf", describe(["./solver"])) or not shutil.which("make"):
            self.skipTest("perf and make are needed")
        self.write("src/main.c", _MAIN)
        self.write("src/spin.c", _SPIN)
        self.write("Makefile", "solver: main.o spin.o\n\tgcc -o $@ $^\n%.o: src/%.c\n\tgcc -O1 -c -o $@ $<\n")
        subprocess.run(["make"], cwd=self.root, check=True, capture_output=True)      # already up to date
        ws, code = Workspace.at(self.root), ["src/main.c", "src/spin.c"]
        cfg = BenchConfig(name="kern", code_paths=("src/",), build=Build(cmd="make"), run=Run(cmd="./solver 200000"),
                          goal=Goal("time_s", "min"))
        argv = ["./solver", "200000"]
        self.assertEqual(lines.lacking(ws, argv, code), code)
        built = lines.build(ws, cfg, self.out, os.path.join(self.root, "lab"), argv, code)
        self.assertEqual(built["status"], "ok", built)
        self.assertEqual(lines.lacking(ws, argv, code), [])
        found = profiling.profile(argv, self.out, self.root, code, timeout=60)
        self.assertRegex(next(iter(found["lines"])), r"^src/spin\.c:[34]$")


if __name__ == "__main__":
    unittest.main()
