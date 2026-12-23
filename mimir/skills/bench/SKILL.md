---
name: bench
description: Use whenever the goal is to make code faster or leaner (run time, memory, throughput, a speedup, a kernel, a profile to act on). Sets up a bench for the code if none exists, measures its baseline, then keeps a change only when a measured trial beat the best on record and still gives the right answer, here or on a scheduler's nodes.
disable-model-invocation: false
---

An optimisation without a ratchet keeps whatever was measured last, and what was measured
last is usually noise. A bench is the ratchet: nothing is kept that was not shown to be
better than the best already on record, with the outputs still matching the reference.

Four tools, and every answer is data: `verdict`, `kind`, `why`, the numbers, and `next`,
the call the server would make next. `next` is a proposal: follow it unless you have a
reason not to, and the judgement (a tradeoff worth keeping, a method to try) stays yours.
`bench_status(what='help')` gives the manual and the whole `bench.toml` schema.

## Setup: one call

`bench_status()` lists the workspace's benches. For a new one,
`bench_setup(name=..., fields={...})` writes `bench.toml`, runs the doctor, builds, runs
every case, keeps the outputs as the reference and opens a campaign, in one call:

```
fields={
  "code":  {"paths": ["src/kernels/", "src/solver.f90"]},   # the only files a trial changes
  "build": {"cmd": "make -j8 solver"},
  "run":   {"cmd": "./solver --input {case.input} --out {trial.outputs}", "repeat": 5,
            "time": {"regex": "Elapsed:\\s+([0-9.]+)", "unit": "s"}},
  "cases": [{"name": "small", "input": "data/small.in"}],
  "check": {"metrics": {"l2_rel": {"lte": 1e-6}}},
  "goal":  {"minimize": "time_s"},
}
```

- **`code.paths` is the edit's perimeter.** A trial snapshots exactly those files (a
  directory or a glob takes in a new file); a tracked file outside them that changed
  since the last run makes the trial `incomparable` (what the build itself writes there
  does not count). List the Makefile when build options
  are part of what you optimise.
- **The answer is checked by the server.** Write the fields as `.npy` or `.npz` under
  `{trial.outputs}`, or declare the raw binary files the code already writes with their
  element type (`"check": {"raw": {"*.bin": "<f8"}}`): no conversion to write. Each is
  compared with the reference's (`l2_abs`, `l2_rel`, `linf_abs`, `linf_rel`, `finite`).
  With no rule on a norm, `l2_rel` is held to 1e-10, loosened to what the reference's
  float type keeps (1e-5 for float32) and to ten times the baseline's own run-to-run
  spread (its draws against the first), so a code with atomics or a parallel
  reduction is held to itself. Bound the errors yourself in `check.metrics`
  (`{"l2_rel": {"lte": 1e-6}}`): `of_baseline` and `precision_floor = true` loosen an
  `lte` to the looser of them, and `of_baseline` alone bounds a metric the code prints by
  a factor of the baseline's (`{"peak_mb": {"of_baseline": 1.1}}`). Every draw's
  answer is checked, so one wrong now and then (a race) is refused, its draw named. A
  wrong trial is refused, however fast. Never print the error metrics from the code.
- **What the trials do not see** is checked as the campaign ends: give one or two
  `[[cases]]` with `final = true`, a size or an input the edit was not tuned on
  (`{"name": "large", "input": "data/large.in", "final": True}`), which cost no trial anything.
  When an exact solution or a trusted result exists, `check.references` names its directory
  (`<dir>/<case>/<field file>`): the setup then says how far the starting code itself is from it
  (`known_l2_rel`), and no trial may go further.
- **The time** is the run's `time.regex` when the code prints one, else the region the
  harness marks (on this machine), else the wall time. Print the solver's own timer when
  it has one: start-up and I/O are not the code. A harness marks its region with the
  helpers the commands name as `{harness.dir}`: `mimir_region.py` on `sys.path`
  (`with region(): ...`), `mimir_region.h` for C and C++ (`-I {harness.dir}` in the build),
  `mimir_region.f90` for Fortran.
- **A wrapper or a conversion the bench needs goes in `{bench.dir}`**, the bench's own
  folder in MIMIR's store (the config step's `bench_dir`), never in the project: name it
  in the commands as `{bench.dir}/run.sh`, write it there (no approval asked), then set up
  again from the doctor, which checks that the script an interpreter runs is there. A
  bench the overview marks `broken` names what its commands lost.
- A step that fails is an error naming it (`stopped_at`), with the command, its exit
  code and the end of its stderr. Fix it and call again with `from_step` as `next`
  says: the steps before are not redone.

Read the baseline before any edit: its value, its noise, the margin a trial must clear
(`max(2 %, noise)`, the noise being how much the middle half of the best's draws spreads,
per objective; it follows the best). A noisy baseline, or other processes taking cores
under the draws, is said in `warnings`: quiet the machine first. A short run whose draws
disagree is drawn up to 11 times on its own. So are the files the run
writes and nothing compares: bring into the check those that are part of the answer.

## The loop

1. Choose where the time goes, not where the code looks expensive. A code that prints the
   time of its parts gives them to every trial, beside the best's, through `run.phases`.
   Else, or inside a part:
   `lab_profile(name, level='file')`, then `function` or `line`; `counters`, `kernel`,
   `memory` and `asm` go deeper. A profile measures nothing. Read its `note` first: it
   says what was not seen (another rank, a GPU tool that was missing and what stood in for
   it), and `partial` means the run ended badly under the profiler. When its answer names an
   `admin` command (perf blocked by the kernel's setting), ask the user for it as `next`
   proposes: never run it yourself, and go on with the views available meanwhile.
   Where the trials run on a scheduler's nodes the profile is a job too: its answer names
   the call that reads it once it ends, and no trial starts meanwhile.
2. Edit the files in `code.paths`: one idea per trial, as many files as it needs.
3. `bench_try(name, note='<what it tries>')` builds, runs every case, checks and judges. Give
   `expects`, the gain in % you count on, when you have a reason for a number: an edit that
   brings far less says your picture of the code is wrong, which is worth more than the edit.
4. Read the answer and follow `next`:
   - **accept** (`improved`): the new best. Try a further idea. Here, a gain under 25 %
     that its draws leave in doubt was measured again, the best and the trial by turns from
     copies: `again` holds both medians. A warning that it was measured once says why it
     could not be: say so with the gain.
   - **reject**: read `kind`. `regressed` or `within_margin`: profile before reverting,
     the idea may be right and the version wrong; then `bench_decide(action='revert')`.
     `not_confirmed`: a gain at first, gone once both were drawn by turns: the machine
     moved, not the code. `overlapping`: the median moved but the draws do not bear it out; raise `run.repeat`
     through `bench_setup` and try the same files again when the gain is worth it.
     `check_failed`: the answer changed beyond its bound (seen at the first draw, the
     others are not run, and its time is that draw's alone; `draw 2 of 5` alone is a code
     that does not always give the same answer). `build_failed`, `crashed`,
     `timeout`, `no_time`: `stderr_tail` and `bench_status(what='log')` say why.
   - **tradeoff**: better on one objective, worse on another. Keep it only with a reason,
     `bench_decide(action='keep', trial=n, reason=...)`; ask the user when it is close.
   - **incomparable**: not judged. `machine` (another kind of node, another host, or
     this machine's clock set otherwise than at the baseline): pin the target, put the
     clock back, or `bench_try(rebaseline=true)`; `outside` (a file outside `code.paths`
     changed): put it back, or rebaseline when the change is meant. A rebaseline measures
     the best's files again in the same campaign and becomes the base the next trials are
     judged on; one that fails its check leaves the base as it was. Rebaseline only then:
     it is no trial, and the gain is still read from where the campaign started.
   To change how the bench builds, runs or where, call `bench_setup(fields=...)` within
   the campaign: the doctor, then a rebaseline under the new settings, the old
   `bench.toml` back if either fails, or if the best is slower under the new build or
   command (`slower=true` keeps it when that is meant). What a faster build or command
   wins counts in the gain. What is measured or how it is judged (`code`,
   `cases`, `check`, `goal`) needs `bench_decide(action='end')` and a new campaign.
5. `bench_decide(action='apply', trial=n)` brings an earlier trial's edit onto the files
   beside what they hold, to measure two gains together.

Never keep an edit the ratchet rejected: `revert` restores every file of `code.paths` at
once, a file the best lacked removed. While a campaign is open the run program is sealed:
running it by hand is a measurement outside the ratchet. `bench_try` is the way.

## On a scheduler's nodes

`[target] scheduler = "slurm"` (or `"lsf"`, or a host reached over ssh), with the
partition, the GPUs and the rest, and a `[budget]` (`max_trials`, `max_node_hours`):
the baseline and each trial are batch jobs running a shell script, with nothing but a
shell on the node. The answer says `state: running`; end your turn, the verdict comes when
the job ends (`bench_status(what='trial')` reads it). A job holding fewer GPUs than asked
stops at once with that reason. A trial on another kind of node than the baseline's is
`incomparable`: pin `constraint`. Two nodes of one kind still differ by a few percent, and the
best was timed in another job: `pair = true` runs the best by turns with each trial, in its job,
for twice the run's time (`beside` is its value there); ask for the `wall_time` of both. Without
it, a warning says when a modest gain came from another node. An MPI run over several nodes takes
`nodes` and `ntasks`, its `run.cmd` starting the program with `srun` or `mpirun`: its peak memory
is then the code's to print. `run-on-cluster` has the rest: partitions, node kinds,
a store the nodes must see. A local target on a cluster's login node is refused by the
doctor: other users' work shares its cores. Give it a scheduler; `on_login = true` times
the login node anyway, when the user asks for it.

One timed measure at a time runs on a machine: a trial or a profile waits for another
project's or session's, and its record says how long and behind what.

## Several axes at once

Axes on different code, with trials long enough for waiting on them to cost, are worth
running in parallel: one writing sub-agent per axis, each in its copy of the repository,
all spawned in one response. Each forks the bench there first, `lab_fork(name, axis)`,
then measures the copy's start and works its axis. Commit what the copies start from: a
copy starts from the last commit. As soon as two are back with gains, merge them
yourself: the `lab-merge` skill has the protocol.

## When to stop

When ideas stop paying, summarise: the best against the baseline, what was tried and
what each gave (`bench_status(what='trials')`; `efficiency` for what they cost, `campaigns` and
`campaign=` to read an earlier one). A `[goal] bound`, the best a model of the machine allows,
gives the gain left (`left_pct`): near 0, stop. `bench_decide(action='end')` closes the
campaign with the gain and lifts the seal; `revert` first when the last trial was not kept.
It checks the best once more, on what no trial ran, and `final` holds each check: the cases
marked `final`, other thread counts, memory faults, a gain under 25 % measured again against
the start (give its `gain_pct`, not the first). Tell the user every check `failed`, and what was
`not run` and why: a best wrong at another size is not an improvement. On a scheduler the
checks are a job, read by `bench_status(what='final')`. The disk a bench
takes is `bench_status(what='usage')`; it lives under MIMIR's state, never in the project.
`action='clean'` drops its closed campaigns but the last; deleting a bench is the user's
call (`/bench delete`).
