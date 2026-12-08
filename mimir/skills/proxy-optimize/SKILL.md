---
name: proxy-optimize
description: Use whenever the goal is to make code faster or leaner — run time, memory, throughput, a speedup, a kernel, a profile to act on — even when the user does not say "proxy": sets up the proxy and its benchmark if none exists, then keeps a change only when a measured run improved the metric and broke no constraint.
disable-model-invocation: false
---

An optimization without a ratchet keeps whatever was measured last, and what was
measured last is usually noise. This is the ratchet: nothing is kept that was not shown
to be better than the best already on record.

The session **minimizes (or maximizes) a primary metric subject to the requirements as
pass/fail constraints**. A completed run that satisfies every requirement *and* improves
the primary metric past the margin is **accepted** and becomes the best; any other is
**rejected**. Every eval reply carries a `verdict`, a `recommendation` saying what it
means, and a `next_step` naming the exact next call — follow it.

The ratchet judges a **version**, never an idea. A first version that is slower can hide a
right idea written the wrong way: 32-bit indexing that still recomputes every address is
slower, while one base pointer with constant offsets is 14 % faster. A rejected run's reply
says which kind of rejection it is and what it asks for.

## Where a proxy lives

A proxy lives in a directory, its **root**: the tree it measures, with that directory's
`proxy_bench/` as its store. It is where its code is, not where you are, and it belongs to
no conversation: any session may run, judge or end an existing proxy. Every proxy tool
takes `root` (empty: this workspace); a proxy defined on another tree, a copy on
`$SCRATCH` or another project, gets `root=<that directory>` on **every** call about it.
Every op names its proxy (`proxy_name`); a reply's `next_step` is written out with both.

## Setup

1. A registered proxy (`proxy_get(op='proxies')`, else `proxy_manage(op='register', ...)`)
   and a benchmark suite (`proxy_get(op='suites')`, else `proxy_exec(op='benchmark_create',
   ...)`, which seals its reference too, or `proxy_manage(op='suite_define', ...)`).
2. `proxy_eval(op='init', ...)` with the harness (`proxy_source_path`), the code
   (`optimize_paths`, several files are fine) and what is optimized under which
   constraints — `primary_metric`/`primary_goal`/`requirements`, or a `spec` for several
   objectives, relative constraints and a bound:

   ```
   spec={
       "objectives": [{"metric": "time_s"},                          # the primary
                      {"metric": "peak_rss_mb", "tolerance": 0.1}],  # may lose 10 %
       "constraints": [{"metric": "l2_rel", "operator": "lte",
                        "of_baseline": 10, "precision_floor": True}],
       "directives": ["keep the public API"],
       "bound": 0.003, "bound_basis": "3 fields x 4 B x 512^3 per step / 2000 GB/s",
   }
   ```
3. Run once with `optimize_paths` untouched: the baseline. Read what it measured — the
   metric, its value, its spread, the margin a run must clear — before any edit.

**Write fidelity as a constraint, never as a rule to keep the original's order of
operations.** `of_baseline` bounds an error by a factor of the baseline's own error, and
`precision_floor` lets it reach what the field's type allows (1e-5 in float32). A
reordered sum, or a constant folded into a weight (w·c/DX), changes the last bits and is
not wrong; a rule like "copy the reference's order" forbids exactly the edits that pay.

**Metrics.** `proxy_eval_status(op='metrics')` lists them, what each needs and whether
anything checks the solution. The errors to a sealed reference (`l2_rel`, `linf_rel`,
`l2_abs`, `linf_abs`), `finite`, `conservation_residual`, `convergence_order`, the
measured times and peak memories are **reserved**: only the server computes them, a value
the harness prints for one is discarded, and a requirement on one that is missing means
the setup lacks something (a reference, a `conserved_metric`) — never emit it from the
harness. Put correctness on them as constraints, so a fast-but-wrong run is never
accepted. An error to a reference holds the machine that sealed it: seal it where the
session runs.

**Work out the bound before the first edit.** Count the bytes each step has to move and
the flops it has to do, divide by the machine's bandwidth and peak, and declare it (the
spec's `bound` and `bound_basis`), or register the peaks (`peak_gflops_per_s`,
`peak_bandwidth_gbytes_per_s`) and have the harness print `flops` and `bytes_moved`. Two
codes at 21 ms per step against a 3 ms memory floor are not memory-bound, however
plausible "it needs TMA" sounds. The bound says which resource to work on, and the ratchet
uses it to tell a stall from a convergence.

**Quiet the machine.** A baseline too noisy to judge on is said so; a clock that moved is
`clock_warning`. Stop other work on the machine and ask the user for the command that
fixes the clock (performance governor, turbo off) when they can run it.

**The harness is not the subject.** `proxy_source_path` runs the code and prints metrics;
`optimize_paths` is the code, which the harness **uses** — import, link or load it,
whatever the language. A self-contained script reproducing the code proves things about
the copy, not about what ships, and `init` refuses that shape. The harness belongs in
`proxy_bench/harnesses/` with the rest of the proxy (`proxy_manage(op='scaffold')` writes
one there), unless the user maintains it as a deliverable. It never changes during a
session: the measurement is pinned with the baseline, and a run measured otherwise is
refused until it is put back or the session rebaselined.

**Mark the measured region.** Starting, making inputs and checking the answer are not the
code, and unmarked they count in the time and the memory. Bracket only the call to the
code with the helper copied beside the harness from `mimir/servers/proxy/region/`
(`mimir_region.py`, `.h` for C and C++, `.f90`; each file's head shows its use, and a
mark waits for the GPU first). Any other language writes `begin` then `end` lines to the
FIFO named by `MIMIR_REGION`, each followed by reading one byte from `$MIMIR_REGION.ack`.
Do it before the baseline.

**A compiled project works the same way.** List the sources in `optimize_paths` and
declare `build_cmd` at registration: each run builds before it measures, so the binary
measured is always the one the sources make. Edit as many files as the change needs, then
run once; never rebuild by hand. Build options you mean to optimise belong in a file of
`optimize_paths` (the Makefile, the CMakeLists), since `build_cmd` is part of the
measurement.

## On the compute nodes

When the code is meant for compute nodes, the whole session runs there:
`proxy_cluster(op='eval', partition=..., constraint=...)` in place of
`proxy_eval(op='run')`, and the references sealed there too
(`proxy_cluster(op='reference')`). The session is pinned to the baseline's machine. The
`run-on-cluster` skill has the rest: the node kind, the build's placement, a workspace the
nodes do not see.

## The loop

1. **Run**: `proxy_eval(op='run', axis='<what it tries>', confirm=True)`. It builds,
   measures and **waits**, then answers with the verdict and the per-case results: there
   is nothing to poll. When a reply says the run is being watched (`background=True`, or
   a run that outlived the wait), **end your turn**: you are resumed with the results.
   Say that only when the reply says it.
2. **Read the reply** — `verdict`, `recommendation`, `best`, `where_time_goes` with how to
   read it — and follow `next_step`. Choose the next edit where the time goes, not where
   the code looks expensive. `proxy_eval(op='profile', level=...)` goes deeper; the reply
   of each level says how to read it.
3. **Edit**: read the files in `optimize_paths`, make one targeted change, run again. An
   edit whose files hold too little of the best run's time to clear the margin is refused
   before it is measured (`proxy_eval_status(op='ceiling')`); pass `beyond_ceiling` only
   when it changes more than the profile saw — another algorithm or library, the build.

The verdicts:
- **accept** — the new best. Try a further improvement.
- **reject** — read which kind: `regressed` (profile this tree before `reset_to_best`: the
  idea may be right and the version wrong), `near_miss` (kept on record; two small gains on
  independent axes combine with `apply_run`), a constraint broken, or no better. Then
  `reset_to_best` and a different edit.
- **tradeoff** — better on one objective, worse on another past its tolerance: not the
  best until you judge it with `proxy_judge(run_id=..., decision='accept' or 'reject',
  reason=...)`; ask the user when it is close.
- **stalled** — `max_stall` runs without a gain, far from the bound or with none known. It
  is not a convergence and not a stop: the picture of what limits the code is probably
  wrong.
- **converged** — `reset_to_best`, then summarize.
- **noisy**, **incomparable** — not judged: best and stall do not move; the reply says why
  and what puts it right.

A request from the code map (an `[R3]` axis) is this loop with one more rule: every variant
starts from the request's tree, `proxy_eval(op='reset_to_request', request_id=...)`. The
map-request skill has the protocol.

Axes that touch different code, with runs long enough for waiting on them to cost, are
worth working in parallel: one writing sub-agent per axis, each given a copy of the
repository, all spawned in one response (`spawn_agent(..., root=<its root>)` for a proxy
living elsewhere). Each forks your session in its copy first — `proxy_manage(op='fork',
name=<this session>, axis=<its axis>)` — then measures the copy's start and works its axis.
Commit what the copies start from first: a copy starts from the last commit. Their gains
are put together and measured with `proxy_merge`, as soon as two are back: the proxy-merge
skill has the protocol. Never assemble their files by hand.

## Invariants of the loop

- Read the file you are about to change before every modification.
- One focused change per run; never edit the harness.
- Trust the `verdict`: never keep an edit the ratchet rejected — `reset_to_best` first
  (after diagnosing a regression; `apply_run` is how a near miss comes back).
- `reset_to_best` and `reset` restore the whole `optimize_paths` set or nothing: a
  per-file revert assembles a combination never measured together.
- **A correctness fix is not judged against a wrong best.** When the best turns out to be
  fast because it was wrong (a boundary not handled, a term left out), tighten the
  constraint that catches it (`configure(spec={'constraints': ..., 'reason': ...})`): a
  best that fails it is retired, and gains are counted against correct code. When no
  metric can catch it, take the best back with `proxy_judge(run_id=<best run>,
  decision='reject', reason=...)`.
- A warning in a reply (`timing_warning`, `memory_warning`) is said to the user; never
  silence one by editing the timer.
- The loop is not finished until `proxy_eval_status(op='results')` holds a verdict. After
  an interruption or a tool timeout the run may still have completed: read `results`
  before summarizing, never a log tail.

## When to stop

Stop and summarize on `converged`, after `proxy_eval(op='reset_to_best', confirm=True)`.
`stalled` is not a stop. A summary says where the best stands against the bound; "we are
missing X" explains a gap only when the bound has been worked out. If no feasible run was
ever found, report what was tried and what remains. `proxy_eval(op='end', confirm=True)`
closes the session (code, snapshots and ledger are kept) and lifts the guard on running
the proxy directly; `proxy_manage(op='clean', ...)` discards its runs and state to start
over.
