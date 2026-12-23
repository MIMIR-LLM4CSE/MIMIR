"""Whether a GPU profile is right on a real machine: programs whose kernels, launches, time,
idle share and memory are known are profiled through a bench, and the answer compared with
what they measure of themselves. Run on a machine with a GPU, or from a login host:

    python -m mimir.evals.gpu_control
    python -m mimir.evals.gpu_control --scheduler slurm --partition <gpu partition> --work-dir <shared dir>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time

# Two kernels of the same work, one three times the other, launched as often; then the host
# sleeps as long as they took. REF is what the program times, each launch waited for.
_CUDA = """\
#include <cuda_runtime.h>
#include <chrono>
#include <cstdio>
#include <thread>
static double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
__global__ void control_heavy(float *a, int n, int rounds) {
  for (int i = blockIdx.x * blockDim.x + threadIdx.x; i < n; i += gridDim.x * blockDim.x) {
    float x = a[i]; for (int r = 0; r < rounds; r++) x = x * 0.999f + 0.001f; a[i] = x; }
}
__global__ void control_light(float *a, int n, int rounds) {
  for (int i = blockIdx.x * blockDim.x + threadIdx.x; i < n; i += gridDim.x * blockDim.x) {
    float x = a[i]; for (int r = 0; r < rounds; r++) x = x * 0.999f + 0.001f; a[i] = x; }
}
int main() {
  const int n = 1 << 26; float *a; double heavy = 0, light = 0, start = now();
  cudaMalloc(&a, n * sizeof(float)); cudaMemset(a, 0, n * sizeof(float)); cudaDeviceSynchronize();
  for (int k = 0; k < LAUNCHES; k++) {
    double t = now(); control_heavy<<<4096, 256>>>(a, n, 3 * ROUNDS); cudaDeviceSynchronize(); heavy += now() - t;
    t = now(); control_light<<<4096, 256>>>(a, n, ROUNDS); cudaDeviceSynchronize(); light += now() - t;
  }
  std::this_thread::sleep_for(std::chrono::duration<double>(heavy + light));
  cudaFree(a);
  printf("REF heavy=%f light=%f wall=%f\\n", heavy, light, now() - start);
}
"""
_ACC = """\
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + 1e-9 * t.tv_nsec; }
void control_heavy(float *a, int n, int rounds) {
  #pragma acc parallel loop present(a[0:n])
  for (int i = 0; i < n; i++) { float x = a[i]; for (int r = 0; r < rounds; r++) x = x * 0.999f + 0.001f; a[i] = x; }
}
void control_light(float *a, int n, int rounds) {
  #pragma acc parallel loop present(a[0:n])
  for (int i = 0; i < n; i++) { float x = a[i]; for (int r = 0; r < rounds; r++) x = x * 0.999f + 0.001f; a[i] = x; }
}
int main(void) {
  const int n = 1 << 26; float *a = calloc(n, sizeof(float)); double heavy = 0, light = 0, start = now();
  #pragma acc data copy(a[0:n])
  {
    for (int k = 0; k < LAUNCHES; k++) {
      double t = now(); control_heavy(a, n, 3 * ROUNDS); heavy += now() - t;
      t = now(); control_light(a, n, ROUNDS); light += now() - t;
    }
    usleep((useconds_t)(1e6 * (heavy + light)));
  }
  printf("REF heavy=%f light=%f wall=%f\\n", heavy, light, now() - start);
  return 0;
}
"""
LAUNCHES, ROUNDS = 40, 2000
_DEFINES = f"-DLAUNCHES={LAUNCHES} -DROUNDS={ROUNDS}"
MEMORY_MB = 256                     # 2^26 floats
# Each program, its source and the compilers that build it, the first found taken.
PROGRAMS = {
    "cuda": ("control.cu", _CUDA, {"nvcc": f"nvcc -O2 {_DEFINES} -o control control.cu"}),
    "hip": ("control.hip.cpp", re.sub(r"\bcuda(?=[A-Z])", "hip", _CUDA.replace("<cuda_runtime.h>", "<hip/hip_runtime.h>")),
            {"hipcc": f"hipcc -O2 {_DEFINES} -o control control.hip.cpp"}),
    "openacc": ("control.c", _ACC, {"nvc": f"nvc -acc=gpu -O2 {_DEFINES} -o control control.c"}),
}


def compare(source: str, ref: dict[str, float], gpu: dict) -> list[tuple[bool, str]]:
    """Each expectation, held or not, with what was seen: *gpu* is the profile's GPU section,
    *ref* what the program measured of itself."""
    found = []
    tool = gpu.get("tool") or "no tool"
    found.append((bool(gpu) and not gpu.get("unavailable"), f"profiled by {tool}" + (
        f": {gpu['unavailable']}" if gpu.get("unavailable") else f" ({gpu['note']})" if gpu.get("note") else "")))
    if not gpu or gpu.get("unavailable"):
        return found
    busy = (ref["heavy"] + ref["light"]) / ref["wall"]
    found.append((abs(gpu["busy"] - busy) <= 0.1, f"GPU busy {gpu['busy']:.0%}, the program says {busy:.0%}"))
    held = gpu.get("peak_device_mb")
    found.append((held is not None and MEMORY_MB * 0.95 <= held <= MEMORY_MB + 1200,
                  f"peak device memory {held} MB, {MEMORY_MB} MB allocated and the runtime's own"))
    if not gpu.get("kernels"):
        return [*found, (False, "no kernel seen: only the GPU's occupancy is known here")]
    for name in ("control_heavy", "control_light"):
        row: dict = next((v for k, v in gpu["kernels"].items() if name in k), {})
        at = next(i for i, line in enumerate(source.splitlines(), 1) if f"void {name}(" in line)
        share = ref[name.split("_")[1]] / ref["wall"]
        found.append((abs(row.get("share", 0) - share) <= 0.1 and row.get("calls") == LAUNCHES,
                      f"{name}: {row.get('share', 0):.0%} in {row.get('calls', 0)} launches, "
                      f"the program says {share:.0%} in {LAUNCHES}"))
        found.append((0 <= (row.get("line") or 0) - at <= 2, f"{name}: at line {row.get('line')} of {row.get('file')}, "
                                                           f"defined at {at}"))
    return found


def _bench(kind: str, build: str, root: str, args: argparse.Namespace) -> dict:
    """The bench of one program, its baseline settled: its answer."""
    from ..shared.bench import campaign
    from ..shared.bench.store import BenchStore
    nodes = {"scheduler": args.scheduler, "partition": args.partition, "gpus": 1, "wall_time": "00:20:00",
             "build_on": args.build_on} if args.scheduler else {"on_login": True}
    fields = {"name": f"gpu-{kind}", "code": {"paths": [PROGRAMS[kind][0]]}, "build": {"cmd": build},
              "run": {"cmd": "./control", "repeat": 1}, "target": nodes, "goal": {"minimize": "time_s"},
              "budget": {"max_trials": 1}}
    answer = campaign.setup(BenchStore.at(), root, f"gpu-{kind}", fields=fields)
    return _settled(answer, lambda: campaign.status(BenchStore.at(), f"gpu-{kind}", "trial", trial=0))


def _settled(answer: dict, again) -> dict:
    while answer.get("state") == "running":
        time.sleep(10)
        answer = again()
    if answer.get("status") != "ok":
        raise RuntimeError(json.dumps(answer, indent=1)[:3000])
    return answer


def check(kind: str, build: str, args: argparse.Namespace) -> bool:
    """Build, run and profile one program; print each expectation."""
    from ..shared.bench import campaign, profiles
    from ..shared.bench.store import BenchStore
    name, source, _ = PROGRAMS[kind]
    root = os.path.join(args.work_dir, kind)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    with open(os.path.join(root, name), "w") as fh:
        fh.write(source)
    _bench(kind, build, root, args)
    store = BenchStore.at()
    b = campaign.Bench.open(store, f"gpu-{kind}")
    with open(os.path.join(b.trial_dir(0), "logs", "default.0.log")) as fh:
        ref = {k: float(v) for k, v in re.findall(r"(\w+)=([\d.]+)", fh.read())}

    def profiled(level: str, focus: str = "") -> dict:
        got = profiles.profile(store, b.name, level, focus)
        return _settled(got, lambda: profiles.profile(store, b.name, job=got["job"]))["view"]
    rows = compare(source, ref, profiled("file").get("gpu") or {})
    if kind != "openacc":
        detail = profiled("kernel", "control_heavy")
        rows.append((not detail.get("unavailable"), f"counters of control_heavy: {detail.get('unavailable') or detail}"))
    print(f"\n{kind}")
    for held, said in rows:
        print(f"  {'ok  ' if held else 'FAIL'} {said}")
    return all(held for held, _ in rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scheduler", default="", help="slurm, lsf or a login host: profile as a job on its nodes")
    ap.add_argument("--partition", default="", help="the partition or queue with GPUs")
    ap.add_argument("--build-on", default="login", help="login, node or partition:<name>")
    ap.add_argument("--work-dir", default="", help="where to work; the nodes must see it")
    ap.add_argument("--only", choices=sorted(PROGRAMS), default="",
                    help="one program, its compiler the nodes' own when they build it")
    args = ap.parse_args(argv)
    args.work_dir = os.path.abspath(args.work_dir or tempfile.mkdtemp(prefix="gpu-control-"))
    os.environ["MIMIR_BENCH_DIR"] = os.path.join(args.work_dir, "benches")
    ran, good = 0, True
    for kind, (_name, _source, builds) in PROGRAMS.items():
        build = next((cmd for compiler, cmd in builds.items() if shutil.which(compiler)), "")
        if args.only == kind and args.build_on != "login":
            build = next(iter(builds.values()))      # a compiler of the nodes' own
        if args.only not in ("", kind) or not build:
            if not build:
                print(f"{kind}: passed over, no {' or '.join(builds)} on PATH")
            continue
        ran += 1
        try:
            good = check(kind, build, args) and good
        except Exception as exc:
            print(f"\n{kind}\n  FAIL {exc}")
            good = False
    print(f"\nfiles kept in {args.work_dir}")
    return 0 if ran and good else 1


if __name__ == "__main__":
    sys.exit(main())
