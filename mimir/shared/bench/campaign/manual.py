"""The bench's manual: its tools and bench.toml's schema (``bench_status(what='help')``)."""

MANUAL = """\
A bench measures one piece of code and keeps only what makes it better.

bench_setup(name, fields={...} | from_file=<bench.toml>, from_step='config')
  writes bench.toml, runs the doctor, measures the baseline (trial 0, its outputs the
  reference) and opens a campaign. A failed step names itself; fix it and pass from_step.
  In an open campaign, fields may change [build], [run], [target] (the best is measured
  again under them; bench.toml comes back as it was if that fails, or if the best is slower
  under another build or command, unless slower=true), [budget] and keep_outputs; what
  another build or run.cmd wins counts in the gain, another target or time source does not; [code], [cases], [check] and [goal] need a campaign of their own.
bench_try(name, note, rebaseline?, expects?)
  snapshots code.paths, builds, runs every case, checks against the reference and judges
  against the best: verdict accept | reject | tradeoff | incomparable, with kind and why.
  rebaseline=true measures the best's files again (another machine, the clock or files
  outside code.paths changed): checked against the reference, it becomes the base the
  next trials are judged on (verdict baseline), and the gain reads on the start's scale.
  expects, the gain in % the edit should bring, is kept beside what it brought.
bench_decide(name, action, trial?, reason?, check?)
  revert (code.paths back to the best), keep (a trial becomes the best: a judgement, with
  its reason), judge (an accepted trial is not kept, with its reason), apply (a trial's edit
  merged onto the files), stop (the trial running, here or on a scheduler), end (the best checked once more, below, unless check=false,
  then the campaign closed whatever the checks say); clean (the closed campaigns but the last,
  and the blobs nothing names), delete (the bench whole, once no campaign is open).
bench_status(name?, what='overview', trial?, campaign?, against?)
  overview | campaigns (every one kept) | trial (the one running, settled once its job ends) | final (the last checks of a
  closed campaign) | trials | efficiency (what the trials cost, over the gains kept) | diff | log |
  metrics | config | usage | doctor | help.

bench.toml:
  name = "<bench>"            keep_outputs = "best" | "all" | "none"
  [code]   paths = [files, directories, globs]        the only files a trial may change
  [build]  cmd (with {workspace}, {harness.dir}, {bench.dir}), cwd, env = {...}, timeout_s
                                                        run before every trial
  [run]    cmd (with {case.<key>}, {trial.outputs}, {bench.dir}), repeat,
           time = { regex = '<one group>', unit = 's' | 'ms' | 'us' | 'min' },
           phases = { regex = '(?P<name>...) ... (?P<time>...)', unit }   the time of each part
                                                        the code prints, given beside the best's
  [[cases]] name, <key> = <value> ..., final = true: run by the best and the start only as the
           campaign ends (another size, another input); may be added while it is open
  [check]  cmd (with {trial.outputs}, {reference.outputs}),
           metrics = { l2_rel = { lte = 1e-5 }, time_s = { of_baseline = 1.0 } },
           raw = { "*.bin" = "<f8" }   raw binary fields, by name, with their element type
           references = "<dir>"   exact or trusted fields, <dir>/<case>/<file> named as the run's
  [target] scheduler = "local" (default: here) | "slurm" | "lsf" (this host's) | <host>,
           partition, gpus, nodes, ntasks, cpus_per_task, mem, constraint, exclusive, wall_time,
           pair = true: each trial's job runs the best by turns with it, twice the run's time,
           build_on = "login" | "node" | "partition:<name>",
           on_login = true to time a local target on a cluster's login node anyway,
           peak_bandwidth_gbytes_per_s: what a counters profile's DRAM traffic is a share of
  [budget] max_trials, max_node_hours
  [goal]   minimize = "time_s" | maximize = "<metric>",
           bound = <the best value the metric can reach>: the overview says the gain left to it,
           also = [{ metric, goal = "min" | "max", tolerance = 0.1 }]   tradeoffs past it
On a scheduler a trial is a job: its answer says state=running and the verdict comes
when it ends (bench_status(what='trial')). The job runs node/trial.sh, a shell script,
and stops at once when it holds fewer GPUs than asked; a [budget] is required there.
With pair the two are compared on one node, in one job (beside: the best's value there); a best
that cannot run from its copy is said, and its own record judges. nodes and ntasks are the
job's: run.cmd starts the program on them (srun, mpirun), whose peak memory is then not seen.
lab_profile is a job there too, read by the call its answer names; no trial runs beside it.
{bench.dir} is the bench's own folder in the store, for a wrapper or a conversion it runs:
write there (no approval asked), never in the project.
Here the check runs once a case's first draw is in: a wrong answer stops the trial there.
Every draw starts on an empty {trial.outputs}, and each different answer is checked.
Here a short run whose draws disagree is drawn more (up to 11), and a gain under 25 % its
draws leave in doubt is measured again, the best and the trial by turns from copies of
both: kind not_confirmed when it does not hold. A code whose command, scripts, rpath or
Python name the project by its absolute path cannot be copied: the answer says so.
As a campaign ends the best runs, from its copy, what no trial ran: the final cases, each
against the start's answer; two other OMP_NUM_THREADS for a code with OpenMP; the first case
under a build with memory checks; the best and the start by turns when the gain is under 25 %,
whose gain_pct is the one to give. Each check is ok, failed or not run, with why.
The norms against a known answer are known_l2_rel and the like; with no rule on one, a trial is
held to 1.1 times the start's own known_l2_rel.
The time is the regex's, else the region the harness marks (here only), else the wall time.
A harness marks its region with the helpers in {harness.dir}: mimir_region.py (on sys.path),
mimir_region.h (C, C++: -I {harness.dir}), mimir_region.f90 (Fortran). Fields
(.npz, .npy, and the raw files check.raw types) under {trial.outputs} are compared with the
reference's by the server itself: l2_abs, l2_rel, linf_abs, linf_rel, finite. The baseline
is checked with its draws against its first, so its norms are its run-to-run spread.
An lte gives way to the looser of of_baseline times the baseline's value (that spread for a
norm) and, with precision_floor = true, what the reference's float type keeps (float64 1e-10,
float32 1e-5, float16 1e-2). With fields compared and no rule on a norm,
l2_rel = { lte = 1e-10, of_baseline = 10, precision_floor = true }.
"""
