# Changelog

One version covers all of MIMIR: the Python package (`pyproject.toml`) and the
VS Code extension (`mimir/vscode-extension/package.json`). The extension talks to
the server of the same checkout, so the two always move together.

| Part of the version | Goes up when… | Example |
|---|---|---|
| Major (`X.0.0`) | an existing setup stops working without a change on the user's side: a setting, an environment variable, a CLI flag or a stored file is renamed or dropped | a `mimir.*` setting is renamed |
| Minor (`1.X.0`) | something new appears, and existing setups keep working | a new backend, tool server, or panel |
| Patch (`1.0.X`) | a fix, with nothing new to learn | a card that did not render |

How to release is in [CONTRIBUTING.md](CONTRIBUTING.md#releasing). The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [2.4.0] — 2026-12-25

### Added
- **Another program can drive a run**: `mimir.runner.live_run` runs one task in the current
  directory and leaves the agent connected to be graded, and the engine takes the tasks of
  another package by the fields they share with `BenchTask`. A task may carry the project's
  `notes`.
- **The shell takes `$(…)` when what it holds only reads**: `make -j$(nproc)`,
  `n=$(wc -l < f)`. Its commands go through the same checks as any other. It cannot make a
  path or a command name, and "always" on such a command covers that command alone.

### Changed
- **The trials of a run's benches are in every report** (`trials`), and their records go with
  the run's workspace, whatever the benchmark.
- **`nproc`, `uname`, `date`, `hostname`, `id`, `whoami`, `arch` and `seq` ask nothing** where
  they only print.
- **A command name built from an expansion is refused** (`$CMD x`): the name checked was not
  the one that ran.

### Fixed
- **A refused command sends to no tool that may be absent.** `sbatch` sent to the cluster tools
  even with their server off, absent or replaced by another; it now says to use a tool of the
  session if one submits jobs, and to leave it to the user otherwise. No refusal suggests a
  script to get round it any more. The reminders about unwatched jobs and the
  bench's messages about compute nodes follow the same rule.
- **Some commands ran unasked, or past the list of refused ones**, because bash read them
  otherwise than MIMIR: a comment holding a quote or ending with a backslash, a separator glued
  to a redirection (`;>`), `\'` inside `$'…'`, an assignment before the name
  (`A=1 bash -c …`), an `export` of a variable that loads code before a read, `uniq IN OUT`.
- **The paths of a `find -exec` are checked in the directory it runs in**, not in the one a later
  `cd` goes to.

### Removed
- **MIMIR ships no benchmark any more.** The scientific and optimisation tasks, the SWE-bench and
  SciCode adapters, the meter and the comparison with other agents (`--agent`, `--meter`, the
  `bench` extra) are a project of their own, `agent-bench`. `python -m mimir.evals run` and
  `compare` take its adapters, or any other.

## [2.3.0] — 2026-12-23

### Added
- **A modest gain is measured twice.** On this machine, a gain under 25 % that its draws leave
  in doubt is drawn again beside the best, by turns, from a copy of each version; one that does
  not hold is a reject, `not_confirmed`. The project's files are not touched meanwhile.
- **Every draw's answer is checked**, not the first and the last alone (the last alone on a
  scheduler's nodes): a code that is wrong now and then is refused, the draw named.
- **A short run whose draws disagree is drawn more**, up to 11 times.
- **The best can run beside each trial on a scheduler's nodes**: `[target] pair = true` runs both by
  turns in the trial's job, so a node slower than the best's no longer reads as a loss, nor a
  faster one as a gain. Off by default. Without it, a modest gain timed on another node says so.
- **A bench's job can span nodes**: `[target] nodes` and `ntasks`. The facts of every node are read,
  a job of mixed kinds is not compared, and its node-hours count each node.
- **The best is checked once more as its campaign ends**, on what no trial ran: the
  `[[cases]]` marked `final = true` (another size, another input), two other thread counts for a
  code with OpenMP, a build with memory checks (AddressSanitizer, Fortran bounds), and a gain under
  25 % measured again against the start. Each check says `ok`, `failed` or `not run` and why; none
  keeps the campaign open. On a scheduler they are one job, `bench_status(what='final')`.
  `check=false` skips them.
- **A known answer beside the starting code's**: `[check] references` names a directory of exact
  or trusted fields. The start's distance to it shows at the setup, and no trial may go further.
- **The trial running on this machine shows** in the bench's panel and in `bench_status`, and
  stops: `bench_decide(action='stop')`, or `/bench stop <name>`. A second trial, a revert or an
  end is refused meanwhile, where they used to mix with it.
- **A closed campaign reads back**: `bench_status(what='campaigns')` lists them, and `trials`,
  `diff`, `log` and `metrics` take `campaign`; a diff may be `against` any trial.
- **What the trials cost**: a trial's record says when it started, the seconds its build and runs
  took, its session, and the gain its author expected (`bench_try(expects=…)`).
  `bench_status(what='efficiency')` puts these costs over the gains kept.
- **`[goal] bound`**, the best value the metric can reach: the overview and the panel say the gain
  left to it.
- `python -m mimir.evals.same_code <bench>` tries the best's own files again and counts how many
  such trials a bench keeps.
- **A sub-agent's card says how long it ran**, or has been running, and, opened, what it changed in
  its copy: the files, with the lines added and removed.

### Changed
- **The latest command's IN / OUT panel is open in the chat**, and closes when the next command
  starts. A command's line says what it is for, no longer the command itself.
- Each draw starts on an empty `{trial.outputs}`, as the first always did.
- On a scheduler's nodes, the peak memory of a run started by a launcher (`srun`, `mpirun`) is no
  longer given: it was the launcher's. A bench that judges on it is stopped by the doctor.

### Fixed
- A step opened or closed by hand (a command, a reasoning block, an edited file) stays so when it
  ends, and when the turn's fold is opened again.
- A saved conversation no longer holds each turn's reasoning twice.
- Ending a campaign says when the files on disk are not the best's.
- **A chat that falls far behind keeps its rows and answers.** Past 2 000 events waiting for a window, the
  oldest were dropped for good: a tool's row or an answer could be missing until the next
  reconnect. They are read back from the session's journal, in their place.
- On a reconnect to a run at work, what it produced meanwhile no longer shows twice.
- After a replacement in a whole file, the other files that still hold the old text are listed
  even when one has the edited file's name.
- Each task of an eval has a scratchpad of its own, gone once it is graded: every task of a run
  shared the first one's, notes and scripts included.
- **A wide table in an answer scrolls sideways** again, instead of being cut at the chat's edge.
- `tree_summary` leaves out `site-packages`, `env`, `.ruff_cache` and `.eggs` again. The code
  navigation and the check after a replacement skip the same directories as the search.
- **The gain of a metric to maximise has the right sign.** A bench whose goal is a throughput
  announced a doubled one as −100 %, and merged its forks smallest gain first. `gain_pct` is
  the share of the start's time saved, whichever way the goal points.

## [2.2.0] — 2026-12-21

### Added
- **Each step says what it costs the context**, beside its time: an estimate, in tokens, of
  the call and of its result as the model reads it, split in the tooltip. While it runs, a
  step shows what it has written so far. A folded turn has
  the total. A sub-agent's steps have theirs, which fill its own context and not this one.

### Changed
- **A quieter chat.** A turn's steps are a line each on a rail, their dot coloured by what
  they do (read, think, edit, run), in place of a framed card and an emoji per call. When
  the turn ends they fold into one line ("8 steps, 1 failure retried · 4m 12s") that a click
  reopens; an unresolved failure, a verdict that is not a pass and a job still running stay
  visible. The composer is one card holding the mode, the approvals, the model, the context
  as a ring and one settings button, whose menu also has the servers and skills.
  The header is the drawer's button, the conversation's title, keeping the run alive without
  the window, disconnecting and a new one.
  The files changed are a line at the end of the chat, the plan a line above the composer.
- **A sent message keeps the colour of the mode it was sent in.** Switching modes recoloured
  every message of the conversation.

### Fixed
- **A turn cut short by its server no longer looks at work for ever.** Reconnecting after
  the server had stopped mid-turn (a lost ssh session, say) replayed a command with no end:
  it kept running on screen, moving it to the background found nothing, and stopping it said
  "Nothing to cancel" and changed nothing. The chat is now told that no turn is at work, on
  reconnecting and whenever a stop or an answer finds nothing to reach. A run that did
  survive can be moved to the background after a reconnect.
- **A duration past a minute reads in minutes**: "4m 12s", not "252.0s".

## [2.1.0] — 2026-12-21

### Added
- **A bench lives where a scheduler's nodes see it, moved from the session.** On a
  cluster whose nodes do not mount MIMIR's state, a bench's jobs died without a log, and
  the only way out was `MIMIR_BENCH_DIR`, a variable of the server's own environment. `bench_setup(name=..., store_dir=...)` now keeps the bench in
  `<store_dir>/<name>`, its trials' jobs, plans, logs and outputs with it; an existing
  bench moves once its campaign is closed. The store's index names where each bench is,
  and its directory is read without approval like the store.
- **A probe's log goes where it is told.** `cluster_probe_node(log_dir=...)` writes the
  probe's log (its results travel in it) in a directory the nodes write to. Over ssh it
  otherwise landed where the job was submitted, which the nodes may not see: the probe
  ran and left nothing. A probe over ssh now also checks, from the node, the paths a
  bench sends as they are (the workspace, the bench store, MIMIR's state), and whether
  the node compiles a two-line C program (`cc` in its profile).
- **`search_text`, a fast search of a whole tree.** ripgrep when the machine has it, else
  `git grep` over a repository's tracked files, else a walk that skips build trees,
  binaries and large files; bounded in time and matches, and saying when either cut the
  answer. `grep -rn` over a large tree on a parallel filesystem hits the shell's 60 s
  timeout.

- **A GPU profile falls back as a CPU one does.** Without Nsight Systems or rocprofv3 the
  GPU side was simply missing. The tools are now looked for in the CUDA, NVHPC and ROCm
  installs and in the site's modules too, tried before they are used, and followed by
  rocprof, then by how busy `nvidia-smi` or `rocm-smi` saw the GPU; the profile says which
  tool was passed over, why, and what is not seen. A tool loaded later is used for the GPU
  side alone, the CPU side kept.
- **A profile is taken on a scheduler's nodes.** `lab_profile` refused a bench whose trials
  run on a cluster, where its GPUs are. It is now a job under Slurm and LSF, with the tools
  and fallbacks of a local profile: the files, functions, lines, counters, kernels and the GPU
  memory at its peak. Its answer names the call that reads it once the job ends.
- **A probe says which profilers the nodes have**, and the bench's doctor repeats it before a
  job is sent.
- **`python -m mimir.evals.gpu_control` checks a GPU profile on a real machine**: CUDA, HIP
  and OpenACC programs whose kernels, time and memory are known are profiled, here or on a
  partition, and the answer compared with what they measure of themselves.
- **A trial says which part of the code its time moved in.** `[run] phases` in `bench.toml`
  reads the times a code prints of its own parts; each trial gives them beside the best's.
- **A benchmark of optimisation tasks.** `mimir.evals.benchmarks.optimisation:Optimisation`
  gives an agent five codes to make faster, two of them traps, and times what it leaves
  outside MIMIR: a gain claimed and not found fails as a false one. `compare` tables the
  outcomes and what became of the bench's trials: kept, rejected by cause, swept.

### Changed
- **A wrong trial stops at its first draw.** The answer was checked once every draw of every
  case had run; here it is now checked as soon as a case's first draw is in, and a wrong one
  pays for no other.
- **The code map of a Python project is read two and a half times faster**, from its
  statements alone.
- **A profile names the hot lines of a build without `-g`.** Its build asks GCC and Clang,
  behind MPI wrappers too, for line tables, which change no generated code, and compiles
  again the sources that had none.
- **A GPU kernel is counted in the middle of the run**, not at its first launch, often a
  warm-up, and is given with the line that defines it.
- **perf samples a long run less often**: about 20,000 samples at most, where a run of ten
  minutes on eight cores took two million.
- **A build or a command the best is slower under is put back.** Changing `[build]` or
  `run.cmd` in an open campaign measured the best again and took whatever came out as the
  new base. One the best is worse under, beyond the margin, is now refused and
  `bench.toml` comes back; `bench_setup(..., slower=true)` keeps it when that is meant.
- **The ledger and the drawer say what a rebaseline changed.** Its note gives each key and
  its new value (`run.cmd = '...'`), and the curve and the code map tell a new
  configuration from the same one measured again.
- **The baseline names what nothing compares.** Files the run writes that are no field, no
  raw file `[check]` types and nothing the check command reads are listed: a trial that
  breaks only those is accepted.
- **A job that ran to its end without its log is filed as evidence.** The directory it
  was to write in, and the filesystem it is on, are recorded as unseen by that
  partition's nodes: the next job there (`cluster_submit`, over ssh too) and the next
  bench setup's doctor are refused before they wait in a queue, with what to move and
  how. A job cancelled in its queue proves nothing and files nothing; a log that does
  appear there later lifts the refusal. Over ssh, whether the log is there is asked on
  that host (a relative path, resolved on the far side, is no longer reported missing).
- **A batch job's wake says how it ended.** It said "read its state with
  cluster_job_status", and the model did, then read the log: the wake now carries the
  scheduler's word, the log and its last lines (or that it is missing).
- **A check-in on runs still in their queue starts no turn.** Six turns of "the job is
  pending, nothing to act on" in one session; its start, an alert or a line of output
  makes the next bulletin worth one, and its end wakes the conversation anyway. A
  check-in answered in a line, with no tool call, no longer carries the verification
  ledger of the whole task.
- **A question nobody answered in time goes on with the option the agent recommends**,
  not with whichever it listed first. The five-minute wall is unchanged.
- **Plan mode may look at a cluster's login host.** `ssh <one of the workspace's
  schedulers> '<command>'` is read-only when the command only looks (`ls`, `which`,
  `module avail`, `df`, a `grep`, `head` or `tail` filtering a pipe), asks the host or
  its scheduler (`hostname`, `uname`, `nvidia-smi`'s queries, `bjobs`, `lsload`,
  `sinfo`, `scontrol show`, a tool's `--version`), or loads a module for that one
  command, and ssh's options are inert (`-o BatchMode`, `ConnectTimeout`, ...). A file
  read there, a redirection that writes, a setter, a forward, `-F` or any other `-o` is
  still a run.
- **The bench doctor refuses a build on nodes a probe found unable to compile** (the
  system headers missing, as on a minimal container image), before the job queues.
- **A run the agent stopped itself is not woken as a crash.** A job it cancelled with
  `cluster_cancel` (any watched run's own stop) woke it as "crashed", and it had to say
  the crashes were its own cancellations: such an ending now takes no turn, and a
  sub-agent is told the run "ended after you stopped it". The panel's Cancel still
  wakes the conversation, which did not ask for it.

### Fixed
- **A fork keeps its gain through a rebaseline.** Measured again on a slower machine, the
  edit a merge orders by its gain was compared with the start's own time and read as a loss.
- **The `bench_stencil` evaluation task can be passed.** It asks for a gain a bench measured,
  and the agent was connected without the bench server. A task now names its servers, and
  the benches of a run leave the store with its workspace: the next run of a task no longer
  finds the last one's.
- **A profile is of the code on disk.** Every edit not tried yet shared one profile: the
  second was shown the first's. A profile is now kept with a digest of the code, its build
  and its command, and taken again when one of them changed.
- **A profile knows what the trial's run learnt.** The run's time, the runtimes it loaded
  and its marked region never reached the profiler: perf did not take over from a py-spy
  that saw nothing, a GPU reached through a library was missed, and the region was not
  recorded alone. A profiled run also starts in the workspace, as a trial does.
- **A profile's build is no edit of the next trial.** A binary git tracks, built again for
  the profile, made the next trial incomparable.
- **An AMD profile is of one run and of one kernel.** A second trace in the same place added
  to the first (a kernel's 25% read 50%), and a kernel's counters were averaged with
  those of the others.
- **OpenACC and OpenMP offload are profiled on the GPU**, and a compiled CPU program is not
  because its job was given one.
- **A run that crashes under a profiler says so**, on the CPU as on the GPU: the profile is
  marked partial, with how the run ended.
- **The gain counts what another build or command wins.** Each rebaseline rescaled the
  campaign as if the machine had changed: a command eight times faster left the gain
  where it was, and so did one ten times slower. Another target, time source or machine
  still moves the scale and not the gain.
- **A trial refused because its draws overlap the best's says so.** It read "within the
  margin" with a median well past it; its kind is now `overlapping`, and the reason
  proposes more draws.
- **A stopped or abandoned change of configuration leaves `bench.toml` as it was**, and a
  stopped rebaseline no longer spends a trial of the budget.
- **A call waiting for approval no longer looks finished.** Its row froze with a duration
  and "(no output)" while the command had not run. The row now stays running until the
  result, or the end of the turn, settles it.
- **The bench's curve starts at the baseline.** A campaign that lists its baseline was
  labelled "#-1", under a time axis that went below zero.
- **The panel's small display faults.** A sub-agent's count ("3 tools") is no longer cut in
  a narrow panel, the buttons of the plan card use the panel's font, an edited file's row
  has its margins, and the glow beside the drawer's title is no longer clipped to a square.
- **A finished bench trial no longer reads as running for a week.** A trial's jobs on a
  scheduler are filed among the conversation's submissions, and a submission reads as
  running until its directory records how it ended. Only `cluster_job_status` wrote
  that, and the bench's watcher never calls it. So every trial run on a cluster stayed
  "still going" for the week-long horizon. In that time a conversation opened on "N runs
  still going here, untracked", its rebuilt agent re-armed watchers on closed campaigns
  (check-ins listing them as running or unreadable), and the server never went idle.
  The bench now records each job's ending when it sees it end, when it cancels it, and
  when a settled trial is read again. A submission whose wake was handed to a turn also
  counts as over. The "untracked" card leaves out the runs a watcher holds.
- **A trial is read in its own campaign.** The op a trial's watcher polls named the
  trial's number but not its campaign. Re-armed after that campaign closed, it read the
  trial of the same number in the campaign open since, or nothing at all.
  `bench_status(what='trial')` takes `campaign`, and the watcher names it. Two
  campaigns started within the same second no longer share one directory.
- **A wait is refused only when it waits on a watched run.** With any run watched,
  `sleep N`, alone or followed by a read, was refused as "already being watched", even
  when it waited for something else (a server started a moment earlier, say). It is
  now refused only when what follows the sleep reads a watched run: its key, its
  directory, its job id or its log, as the descriptor and the run's status answers name
  them.
- **A bench trial on LSF that ran was settled as a GPU preflight stop.** LSF copies the
  job's script into its log, the preflight's `echo "[mimir] gpu preflight: ..."` line
  with it, and the bench read that line as the job's own: a baseline that ran both cases
  on its GPU failed with "1 GPU(s) asked, $_mimir_gpus allocated". Only a line the
  preflight printed counts, and only when the plan never started.
- **An LSF `constraint` written for LSF is taken as it is.** `select[ncpus=64]` became
  `select[select[ncpus=64]]`, which bsub refused, and `ncpus>=64&&ngpus>0` was refused
  as "a Slurm feature expression"; `<`, `>` and an `&&` are accepted.
- **`target.scheduler = "lsf"` on a host running Slurm is refused with the reason.** It
  was read as "this host's scheduler", whatever it is, and the bench went through
  `sbatch`, whose refusal ("Please provide a valid comment") named nothing of the cause.
  The answer names the registered host that runs the kind asked for.
- The bench doctor's refusal of a scheduler target kept its hint.
- **The drawer's Bench section kept its curve only while a campaign was open.** Once a
  campaign ended, or a new setup's baseline failed (GPUs busy on the node) or was still
  measured, the section lost the curve and said no more than the target, "no campaign" and
  the disk. Until a campaign holds a trial, `mimir.bench/1` now carries the last campaign
  that did (`previous`: its status, end, baseline, best, gain and trials, with its curve
  in `points`) and, when the latest setup failed, where and why (`setup_failed`); the
  section draws that curve under a "last campaign" line, says "setup failed at the run"
  with its cause and the run's last error lines, "measuring the baseline" or "baseline
  running", and an open campaign's trials against its budget.

## [2.0.0] — 2026-12-14

### Added
- **A search in the chat history.** The History tab filters the conversations as you type,
  and groups them by the day each was last touched (Today, Yesterday, Earlier).
- **A bench server: measure a piece of code and keep only what makes it better.** Four
  tools. `bench_setup` writes `bench.toml` (the files a trial may change, the build, the
  run with its cases, the check, the goal), checks the machine and measures the baseline
  in one call, its outputs kept as the reference. `bench_try` measures the files as they
  are now and judges them against the best: accepted, rejected, a tradeoff, or not
  comparable when the machine or a file outside the bench changed, with the reason.
  `bench_decide` reverts, keeps, applies a trial's edit or ends; `bench_status` reads it
  all back. Everything a bench keeps lives under MIMIR's state (`MIMIR_STATE_HOME`, or
  `MIMIR_BENCH_DIR` to put it elsewhere), never in the project. It runs on this machine
  or on a scheduler's nodes: there the baseline and every trial are jobs, the verdict
  comes when the job ends, a job that holds fewer GPUs than asked stops at once with that
  reason, nothing but a shell runs on the node, and a `[budget]` (trials, node-hours) is
  required. It replaces the proxy server (see *Removed*).
- **A lab server around the bench.** `lab_profile` says where the time goes in the code
  as it stands, without measuring it; a counters profile gives its memory traffic as a
  share of `[target] peak_bandwidth_gbytes_per_s`, and a profile asked of another
  sampler runs again rather than answering with the one on file. `lab_map` keeps the requests put to the agent, and a
  trial whose note starts with a request's tag (`[R3]`) belongs to it. `lab_fork` sets a
  bench up again in a sub-agent's copy for one axis, and `lab_merge` brings the forks'
  kept edits back one at a time, each merged into the files and measured as a trial; a
  conflict waits for its resolution, and a fork whose gain is lost in the merge is named.
  The code map draws it: the files two forks both change, the conflicts and how they
  were resolved, each fork's gain in the merge beside its gain alone; and a rejected
  trial as a near miss or a regression against the best it was measured on.
- **The bench in the chat and the drawer.** `/bench list`, `/bench status <name>`,
  `/bench usage`, `/bench end <name>`, `/bench clean <name>` (the closed campaigns but
  the last), `/bench delete <name>` and `/bench doctor <name>` read, check, close and
  clear benches without asking the model. The drawer has a Bench section: the bench followed (a pick when there are
  several), its target, a trial running, the curve of its trials against the
  baseline, and the disk it takes. `@bench:<name>` and `@trial:<name>/<n>` attach a bench or one of its trials
  to a message.
- **Skills for the bench.** `bench` (set one up and keep only what beats the best),
  `lab-merge` (merge the forks' gains, each measured) and `lab-map` (a request studied or
  tried, its trials tagged). A sub-agent working an axis forks the bench in its copy
  (`lab_fork`), and the lead merges the forks with `lab_merge`. A new optimisation starts
  on a bench; `run-on-cluster` and `parallelize-kernel` say how. The scientific eval has a
  task kept by a bench, whose answer must give the gain the bench measured.
- **A bench guards what it measures.** One timed measure runs at a time on a machine,
  whichever project or session asks: a trial or a profile waits its turn, and says how
  long and behind what (`MIMIR_MEASURE_LOCK_DIR` places the queue). The doctor refuses
  to time a local target on a cluster's login node unless `[target] on_login = true`.
  A trial whose goal is a time is not comparable once the machine's power state changed
  since the baseline. A trial must beat the best by more than the best's own draws move,
  each objective on its own: from four draws, the spread of their middle half, so one
  draw slowed by another process does not widen the margin, which follows the best as
  trials are kept. What the bench's build or run writes outside `code.paths` (objects or
  a binary git tracks) is compared with what the last run left, so it does not make the
  next trial incomparable. Each draw records the cores the run and the other processes
  kept busy, among those the run may use; the answer gives the clock's settings with
  the machine. Answers warn about other processes taking cores under the draws, a clock
  that moved under the draws, an accepted
  gain that costs a quarter more memory (every MPI rank counted, the harness's regions
  first), a build that costs more than the measure, and reference outputs over 2 GB.
  With no rule on a norm, a trial's fields are held to `l2_rel` 1e-10, loosened to what
  their float type keeps and to ten times the baseline's own run-to-run spread, measured
  by checking its last draw against its first; `of_baseline` and `precision_floor`
  loosen an upper bound in the same way. `[check] raw = { "*.bin" = "<f8" }` declares
  the raw binary fields a code writes, compared as `.npy` fields are.
  A bench's commands may name `{bench.dir}`, its own folder in MIMIR's store, where a
  wrapper or a conversion it runs is written without approval and never in the project
  (a fork takes its parent's). The doctor checks the script an interpreter runs, and the
  overview marks a bench whose commands lost what they name `broken`; a build naming
  `{harness.dir}` no longer fails it. A goal names what a trial records (`time_s`,
  `wall_s`, the peaks of memory), and a `convergence_order` or `conservation_residual` the
  code prints is kept as its own metric: the bench computes neither, so it no longer
  discards them.
  A rebaseline is a trial of the open campaign, `bench_try(rebaseline=true)`, not a new
  campaign: the best's files measured again on another machine, with the clock or the
  files outside the bench as they are now, checked against the campaign's reference,
  become the base the next trials are judged on, and spend no trial of the budget; one
  that fails its check leaves the base as it was. The gain, the curve and the code map
  read every value on the scale where the campaign started, so the gain over a campaign
  that moved machines is the product of each stretch's; the drawer's curve marks a
  rebaseline with a dashed line. A rebaseline has the profile of the files it measured
  again until it is profiled itself, so Amdahl's ceiling of an edit still reads one. `bench_setup(fields=...)` in an open campaign changes
  how the bench builds, runs or where (the doctor, then a rebaseline, `bench.toml` put
  back if either fails), its budget and what it keeps; what is measured or how it is
  judged still needs a campaign of its own.
  A scaling profile runs up to the physical cores, then once on every hardware thread,
  and names the fastest count: a time that rises again past it is said oversubscribed,
  Amdahl's fit no longer reads the counts past it, and its speedup cap is never below the
  one measured. A run command that sets its own threads with `env` is given each count,
  and one that keeps several cores busy at one thread is said to set its threads itself.
  A measured run's wall time ends when the run ends, not when the memory sampler stops.
  When perf is blocked by the kernel's setting, `lab_profile` names the admin command
  that lifts it and proposes asking the user for it.
  A trial's fields are compared a block at a time, a `.npy` mapped rather than read, so
  a field of several GB never sits whole in memory. A job that left no log is said
  to have run where the nodes most likely do not see the trial.
- **A GPU job that holds no GPU says so at once.** `cluster_submit` with `gpus` starts by
  checking that the job holds them, as a bench's trials do, and stops with the reason in
  its log when it holds fewer. The check no longer takes the GPUs `nvidia-smi` lists on
  the node for the job's, nor Slurm's `NoDevFiles` for a device, and it reads AMD devices.
  Where the scheduler states no allocation at all, the job goes on, and its log and the
  bench's answer say it is not verified. A `gpu_note` says when a request and its
  partition disagree, and that the GPUs of a node profile are the node's.
- **The connect form asks for an API key when a vLLM or Ray Serve address needs one.** A
  401 or 403 from the address opens an **API key** field under it, and the model list
  fills once the key is accepted; a key refused is said to be. Any other answer without a
  model list (an empty one, a 404, a sign-in page) opens it too, since some gateways turn
  a request away without saying why. **Remember this address** remembers its key too, in
  VS Code's secret storage, and the next window reconnects with it; unticking it and
  connecting forgets both. A key is sent to the address it was given for and no other.
  Without one typed or kept, an exported `VLLM_API_KEY` or `RAY_API_KEY` is tried once
  the address has refused: the form used to report that refusal although the server would
  have connected.

### Changed
- **One drawer beside the chat, which never squeezes it.** The chat history, the
  sub-agents and the scientific-computing panel are the tabs of one drawer: opening a
  second one swaps the tab instead of adding a column. The drawer sits beside the chat
  while the chat keeps 420 px, and over it otherwise, so the window no longer has to be
  resized to read the conversation; a click beside it or Escape closes it. Its width is
  kept, from 240 px.
- **A new look across the panel and the code map.** Cards with a lit edge in their colour,
  states as tinted pills, rounder corners, lifted menus that open with a short rise, line
  icons on the status bar, and the user's messages and the send button in the mode's
  colour; the code map's MIMIR skin takes the night page of the harness map. The
  Science tab shows each section with a glyph and a summary line under its title, a
  cluster's partitions as bars filled by their busy nodes, and a running job's progress
  on its badge; an opened sub-agent shows how far its checklist got and its steps as a
  timeline. Everything follows VS Code's light or dark theme, and stops moving for whoever
  asked for reduced motion.
- **Editing a sent message shows the message.** The bubble opens as a card the width of the
  chat, the text at the chat's size and as tall as it is (it was a two-line box that cut
  it), with the keys that send or cancel under it; what follows the message is dimmed, since
  sending removes it, and the confirmation of what going back undoes takes the same card.
- **The model and backend pickers match the rest.** They were the system's own drop-down
  lists; they are now menus drawn like the others, with the model's full name under its
  short one and a filter once an endpoint serves more than eight.
- **A sub-agent is named by a short title, not by its brief.** The panel used the first
  line of the task, which is the whole prompt the sub-agent was given; it now names it by
  the sentence the agent wrote about the call that started it (the one the call's row
  shows), kept on the sub-agent's card, and falls back to the task's first sentence.
- **A sub-agent's task and handoff read as cards.** Opened in the drawer, a sub-agent shows
  what it was asked and what it handed back as Markdown, folded to a few lines with **Show
  all**; an opened sub-agent, in the drawer as under its call in the chat, scrolls past a
  height instead of taking the whole place.
- The agent is told to write in your language throughout, to answer a message you send
  while it works before its next call, and to say a departure from a plan you approved
  before making it.
- A file whose last edit failed is brought up once at the end of a turn, not twice, and
  the reminder no longer calls one failure "repeated" nor assumes the change is missing.
- **`auto` asks about nothing inside the workspace, `auto_all` about nothing at all.** A
  command that made a link and went on, and a write under `.git/`, `.mimir/` or
  `.vscode/`, were still asked about in `auto`. Leaving the workspace asks as before, and
  `git config --global` or `--system`, which writes a file outside it, now counts as that.
- "Always" on `pkill` or `killall` covers that exact command, not every one of them.
- **One way to submit a batch job.** `cluster_submit`, the node probes and the bench
  submit through the same code, which checks the paths against what the nodes were
  seen to reach and files the job where the client finds it.
- **MIMIR's calls to a remote scheduler share one ssh connection per host.** A tool
  reading a cluster behind `ssh` makes several round trips, each paying the whole
  handshake (seconds, to a login node behind a gateway). A connection is now
  kept open per host, ten minutes past its last use, and the calls go through it.
  Commands the model runs over `ssh` are unchanged. `MIMIR_SSH_MULTIPLEX=0` turns it off.
- **A batch job's log is `job-<id>.log`.** It was `slurm-<id>.log` whatever the
  scheduler, LSF included.
- **MIMIR installs for vLLM only; every other backend is an extra.** vLLM is the default
  backend and the base install carries what it needs. The `ollama` package leaves the
  base install for an `ollama` extra, and `install.sh` no longer adds the `anthropic`
  extra by default: name them in `MIMIR_EXTRAS` (`MIMIR_EXTRAS="vllm,ollama,anthropic"
  ./install.sh`) or `pip install ".[ollama]"` / `".[anthropic]"`. An install that serves
  Ollama or Claude adds its extra when it reinstalls: without it, the backend says which
  extra is missing, and the call is no longer retried. `mimir/requirements.txt` lists the
  base install, the other backends' packages commented out.
- **MIMIR's state is published as data, and the frontend draws it.** What a server has to
  show is a resource `mimir://<name>` of a versioned schema, with no word for the screen;
  the harness carries it unread and the VS Code extension words, orders and draws it, a
  schema it does not know shown by its fields. A message cannot attach one. The Machine
  section is the first: `platform_panel_report` is gone from the model's tools, replaced
  by `mimir://machine` (`mimir.machine/1`). Then the code: `code_map_panel_report` is
  replaced by `mimir://architecture`, and the map tab reads `mimir://code_map` rather than
  calling the model's `code_map` tool; the `CODE_MAP` capability is gone. Then the
  benches: `mimir://bench` (each bench, its campaign and its curve, the one followed) and
  `mimir://bench.map` (what the map tab draws), and `CODE_MAP_STEPS` is gone. The
  reader's pick of bench travels as the state's `pick`. Then the cluster:
  `hpc_panel_report` is replaced by `mimir://cluster` (`mimir.cluster/1`: the user's jobs
  by state, each scheduler with its room, partitions and node kinds). What a state offers
  to do is an action (`forget`, a call the client runs only if offered; `probe`, a request
  to the model), and the extension places the runs on the machines they run on. The
  panel is now states only: the `PANEL_REPORT` capability and its `panel` spec are gone,
  and a server that has something to show publishes a state.
- **VS Code shows what the agent tells you.** A reply cut at the output limit, a model
  call retried or given up, a call blocked by the mode or refused as a repeated failure,
  a turn that ended early and what it left behind, the plan's phases, what a context
  pass did, an attachment: the engine and the harness now say these as notices (an id
  and its facts), which the thread draws as a quiet rule or a warning. They used to be
  terminal lines the extension dropped. The terminal keeps its sentences, and a
  sub-agent's activity shows the same notices.
- **The code map's requests are worded by the lab server.** Profile, Merge, a request
  from the form, Try it and Drop used to be messages the tab wrote, tool calls included.
  The lab server now publishes them as MCP prompts (`profile_bench`,
  `merge_benches`, `open_request`, `try_request`, `drop_request`) and its map state offers
  them; the tab sends what the reader chose, the harness asks only what was offered, and
  the chat sends the server's text as before. A button the server does not offer is not
  drawn.
- **A state says when it changed.** A bench or lab tool that settles a trial, takes a
  profile, records a request or moves a merge now tells the client which states it
  changed (MCP's `notifications/resources/updated`); the map tab maps the code again and
  an open drawer reads its sections again, the drawer no longer waiting for its next
  timer. The `CODE_MAP_MOVES` capability and its `map_moves_when` are gone: a server that
  declared them announces through `shared.state.announces` instead.
- **An approval card says what the call is about as the tool says it.** A tool names
  the argument a person reads to judge it with the `subject` arg role
  (`tool_caps(arg_roles={"subject": [...]})`), which the card carries; the bench's and
  lab's gated tools declare theirs, and the extension no longer lists their argument names. A
  refused shell command is quoted by the call's declared family, no longer by a guess on
  the tool's name.
### Removed
- **The proxy server, replaced by `bench` and `lab`.** Its nine tools (`proxy_get`,
  `proxy_eval_status`, `proxy_manage`, `proxy_exec`, `proxy_eval`, `proxy_cluster`,
  `proxy_judge`, `proxy_request`, `proxy_merge`), the `/proxy` command, the states
  `mimir://optimisation` and `mimir://optimisation.steps`, the resources `run://` and
  `proxy://`, the skills `proxy-optimize`, `proxy-merge` and `map-request`, and
  `MIMIR_PROXY_BENCH_DIR` are gone. A project's `proxy_bench/` is left as it is:
  `/bench import` (or `bench_status(what='import')`) says what each proxy becomes as a
  bench, and `bench_setup(from_proxy=...)` sets it up, copies its sessions' records into
  the bench's `lab/history` and measures its baseline; once the directory is deleted, the
  line MIMIR added to the repository's `.git/info/exclude` goes at the next setup. A
  bench keeps nothing in the project, and the code map no longer reads a `proxy_bench/`
  left in it. The region helpers a harness marks its measured
  region with are reached from a bench's commands as `{harness.dir}` rather than copied
  into the project, the spec's secondary objectives are `[goal] also`, and Amdahl's
  ceiling of an edit is a warning on the trial rather than a refusal before it. Compute
  nodes no longer need a Python for an optimisation: a trial on a node is a shell script.

### Fixed
- **The SWE-bench adapter works where git refuses a bare repository it finds.** With
  `safe.bareRepository = explicit`, which hardened setups and some editors set, every
  checkout failed at its mirror (`fatal: not in a git directory`): the mirror is now named
  by `--git-dir`.
- **A quoted or escaped shell operator is a word.** `grep ';' f` read as two commands,
  `grep` and `f`, and `echo '>' out` as a write to `out`: the parser now tells an operator
  the shell acts on from one it reads as text. `find … -exec … ;` with the `;` unquoted is
  refused, as bash ends the command there and runs what follows on its own; `\;` or `';'`
  ends the payload.
- **A `sleep` that opens a command is refused only while a run is watched.** With nothing
  watched it is the only way to wait, and the refusal said a run was watched that was not.
- **The scratchpad the system prompt names is there.** It was made by the first write
  into it, so a `cd` or an `ls` there failed before.
- **The built-in check reads one branch of an `#if`.** Two branches that each open the
  same block (`void f(int a) {` under `#ifdef`, `void f() {` under `#else`) read as a
  brace never closed, and an `#if 0` body was checked as code.
- **`install.sh` no longer installs modules deleted from the checkout.** setuptools
  builds the wheel from `build/lib`, which it only adds to, so every module ever removed
  from the source (the old `query_engine/backends`, `ws_server.py`, `event_sink.py`…) was
  installed again by each run. `install.sh` now empties `build/` before installing.
- **A node probe sent over `ssh` brings its result back when the node does not share
  the login node's home.** It wrote its files under `$HOME` as the node sees it and
  read them back under `$HOME` as the login node sees it, and its log path held a
  variable the scheduler does not expand. It now works in a directory of the node's own
  and hands its results back in its log, which the scheduler places where the job was
  submitted. The profile also says which Python ran it and what the others lacked.
- **A node probe finds a Python on the compute node.** It tried a fixed list of
  interpreters, so on a node where none of them was 3.10 or later it stopped at once
  ("no Python >= 3.10"). It now also tries the site's environment modules that provide a
  Python, and when none fits, the log lists each candidate and what it lacked.
- **A job whose command reads a file the nodes do not have is refused before it queues.**
  Only its working directory was checked: a script left in the scratchpad or in `/tmp`,
  each node having its own, was found missing once the job started. The node probe checks
  the scratchpad too, and a path on this host's temporary disk nobody checked is noted.
- **The transcript records what you answered to a card**: the option chosen or the text
  written, for a question, a plan or an approval. It only said that the tool had run.
- **A turn that ends to wait for a run is no longer sent back to its checklist.** The
  agent was told to end its turn while a job was watched, then told its checklist had open
  steps, twice, and its answer was reported as incomplete. The open steps are looked at
  again in the turn the job's end opens. A file that fails its check still sends the answer
  back. With no run left, the open steps are said once, not twice.
- In plan mode, the reminder to write the plan came the turn after the first file read
  and said the exploration was "already done", just after another reminder had asked to
  read more. It waits now, and says to write the plan once what was read names the files
  and symbols the change touches.
- A call naming an argument its tool does not take was run without it and answered `ok`,
  having done nothing of what that argument asked. It is refused now, with the arguments the tool takes. A refused or blocked call's notice
  also says what the call was (the command, the path), in the terminal and in VS Code.
- A check-in held back while the agent worked was delivered as it stood when held: it
  left out the runs started meanwhile. It is read again from the live runs when it goes out.
- The end-of-run reminder about jobs nothing watches named every job of the user's queue
  without a record in this workspace, another project's campaign included, and asked the
  model to adopt it. It names only the jobs a command of this session submitted.
- A `pass` naming a run that did not complete, or one already judged, credited another
  run: an older one its scope also matched, or the newest outstanding one. It credits
  nothing now, and a notice names the run and why.
- A search ending a command and finding nothing was read as a failure when something
  printed before it (`./build.sh | tail -3; ldd bin/x | grep cuda`) or when it ran over
  `ssh host "…"`: the run stood as "did not complete" and the model re-ran a variant to
  get exit 0. Its exit 1 is the search's "nothing found" there too; after `&&` it may be
  the earlier command's, and only an empty output settles it.
- A call refused before it ran (a watched run's state asked again, a repeated failure, a
  call cut at the output limit) opened a tool row that never received its result and
  stayed "running". It is said by its notice alone.
- A node probe (`cluster_probe_node`) was reported as a job nothing watches, while its
  own watcher held it, and asking its state was refused as "already watched": the probe
  never filed its job id. It does now, like every submission.
- In plan and ask modes, every `spawn_agent` call was refused as a command that runs code:
  the tool was still marked dual-use, with no read-only form since the `role` argument went
  away. It now runs there. A caller in those modes has nothing writing or running to hand
  over, the shell included, so its sub-agents only explore. A delegation is no longer sent
  again when its server dies, because that would start a second sub-agent.
- A tool parameter documented over several lines lost its description to the next line
  when that line read `word: ...`: a parameter took the end of the one before it.
  The `Args:` reader now takes a line deeper than the entries for a continuation.
- The chat's list of changed files named a file from the server's cwd, as written: a path
  through a link to the workspace (a `/home` linked to the shared file system) read
  `../../home/…`. The list, the edit diffs, the previews and the rewind name a file
  relative to the session's work root, links resolved, and an outside file by its
  absolute path; keeping or reverting one file takes that name back.
- Rejoining the server a workspace already has forgot the remembered address when nothing
  had been connected in that window before.
- A server started on an endpoint that refuses its API key said the endpoint did not
  answer. It says access was refused, and which variable holds the key.
- **`mimir --mode plan` is refused instead of choosing a model named `plan`.** The option
  does not exist, SETUP documented it, and the terminal client read it as a short form of
  `--model`. Options are now spelled in full; the mode is chosen at the prompt with
  `/mode plan`.

## [1.30.0] — 2026-12-07

### Added
- **Everything MIMIR does on Slurm, it does on LSF.** The partitions (an LSF scheduler's
  queues, from `bqueues -l`, kept to those whose `USERS` take you, user and host groups
  expanded), the node inventory (`lshosts`, `bhosts`, `lshosts -gpu`: architecture,
  cores, memory, GPUs, resources, and what is free), the queue (`bjobs`, array tasks as
  `1234[5]`) and its load per queue, the Cluster drawer, the node profiles and their
  probe job (a `#BSUB` script), and the interactive allocation (`bsub -I`). An LSF host's
  state reads in the words a Slurm node's does (`IDLE`, `MIXED`, `ALLOCATED`, `DRAIN`,
  `DOWN`), its own `bhosts` status beside it. `cluster_cancel` and `cluster_watch` take
  an LSF array task. The Machine profile names the local scheduler and its version
  (`lsid` under LSF).

### Changed
- **The cluster tools are named for the cluster, not for Slurm:** `cluster_schedulers`,
  `cluster_partitions`, `cluster_nodes`, `cluster_queue`, `cluster_submit` (was
  `sbatch_submit`), `cluster_allocate` (was `salloc_submit`), `cluster_job_status`,
  `cluster_watch`, `cluster_cancel`, `cluster_probe_node` and `cluster_node_profile`;
  their activity rows carry the `cluster` family, and a submitted job's run reads
  "Batch job". Nothing stored changes: the state files keep their names, and a node
  profile read before keeps its freshness.

### Fixed
- **A job on a compute node runs MIMIR's portable Python again.** The node looked for
  the `.venv-<os>-<arch>` that `install.sh` makes in the `mimir` package rather than
  beside `install.sh`, so it never found it and fell back to the server's interpreter
  or a `python3` on the node's PATH, which may not start there. The node-Python test no
  longer depends on the machine it runs on: a deployed checkout's venv or a system
  `python3.12`/`3.13` made it fail on a cluster.
- **The tests pass on a cluster's login node, Slurm or LSF.** The proxy fixture takes
  the host for a workstation, since a login node refuses a measured run (`on_login`),
  which a test now covers; the tests of Slurm's job states and of a fake `sbatch` pin a
  local Slurm, so a host with LSF no longer sends them to `bsub`.
- **An optimisation tradeoff is sent to `proxy_judge`.** The proxy-optimize skill,
  `proxy_eval`'s manual and the fallback next step of `results` still said to judge a
  tradeoff with `report_verdict`, the shell's tool, which settles nothing in the
  ratchet, so the run stayed unjudged. The cluster ops of `proxy_cluster` are named for
  the cluster (`_CLUSTER_OPS`), and SERVERS_DETAILED counts the proxy's twelve tools.

## [1.29.0] — 2026-12-07

### Added
- **A proxy is found from anywhere.** The stores a proxy was written in are remembered
  under the global state, so a proxy living in another tree (a copy on `$WORK`, another
  project) is offered wherever proxies are: the Optimisation drawer lists it with its
  root, `@proxy:<name>` and `@run:` find it (every match with its root when two trees
  have a namesake), and the code map's picker lists the other trees, a click moving the
  map there, its code and its proxies; it watches that tree's store while it draws it.
- **Parallel axes of a proxy living elsewhere.** `spawn_agent(root=<tree>)` gives a
  writing sub-agent a copy of the repository holding that tree, where it works at the
  tree's place and shares that tree's proxy store, so `proxy_manage(op='fork')` finds the
  session there; `proxy_merge(op='plan')` proposes the sub-agents with that root.
- **Work where the compute nodes see it.** When the nodes do not mount the workspace
  (an automount only the login nodes have), the work is still possible, and the
  `run-on-cluster` skill says how: where the nodes see it (`paths_seen`, `$WORK`,
  `$SCRATCH`, the new `mimir.hpc.sharedDir`) and with what room, a git clone on a branch
  of its own carrying the uncommitted changes and untracked files, the proxy defined in
  the copy with `root=` from the same session, other work in a new session opened there
  with a `MIMIR.md` saying what it continues, and the branch pushed back to the original
  for the user to merge, after each kept best on a directory the site purges. The
  refusals that say the nodes do not see the workspace point to it.
- **`MIMIR.md`.** A workspace's `MIMIR.md` is read into the prompt at start: what the
  project, or a session that worked on it elsewhere, wants whoever works there to know.
- **What the nodes see.** `slurm_probe_node` also records whether the workspace, the
  proxy store, MIMIR itself and the usual shared directories are there on the node;
  `slurm_node_profile` reports it (`paths_seen`).

### Changed
- **MIMIR: Stop Server asks the server first.** When the window is connected to the
  server, an idle server stops without a dialog, and a working one says what still runs
  (a turn, a run, a card waiting) before the user stops it anyway. A window not connected
  to it still confirms and signals it, as before.
- **A proxy lives where its code is, not where the agent is.** Every proxy tool takes
  `root`, the directory the proxy lives in: its tree, with that directory's own
  `proxy_bench/` as its store. From any session in any workspace, the agent defines, runs
  (locally or as a batch job, which works in that directory) and ends a proxy on another
  tree, a copy on `$SCRATCH` or another project, exactly as an agent opened there would;
  an agent opened there later finds it as its own; its build starts in that tree. Empty,
  `root` is the workspace, as before. When the nodes do not see the workspace, the
  refusal now says to define the proxy in a copy with `root=`.
- **A proxy belongs to no session.** No pointer says which proxy a conversation drives
  any more: each call names its proxy (`proxy_name`; an op without it is refused instead
  of resolved), and the calls a reply proposes are written out with the name, and the root
  when the proxy lives elsewhere. Any session may use, run or end an existing proxy. Its
  seal (running its harness or binary by hand is refused while its optimisation is open)
  holds in every session and is lifted by whichever calls `end`; it was the session's
  that opened it. The Optimisation panel and the code map show the proxy picked, else the
  only one, else the one that moved last.
- The proxy server's store is an explicit object (`_lib/store.Store`) passed to every
  operation, the runner and the job worker (`--root`, `--store`); `_lib/layout.py` goes.
  `shared/exec_seals` seals by key in the global state, read by every session.
- **The code map's new look.** The MIMIR skin is black, each part keyed to a colour of the
  logo's ribbon, and each tier's components to one of them; the panels, buttons and chips
  are rounded, the header stays in view as the page scrolls, and a lit dependency flows
  from the module that depends to the one it depends on. The session's chart shades the
  area under its best value. The tab opens light in a light theme until a skin is chosen.
  Motion stops for whoever asks for reduced motion.
- A conversation compacted between queries and one compacted inside a query ask for the
  same handoff note, defined once (`served_compaction_instruction`).
- A batch submission whose directory a probe saw missing on the node is refused before
  it spends a queue wait; one under an automount nobody probed says so. A proxy run that
  ended without writing its log says the nodes most likely do not see its directory.
- A sub-agent's proxy store is its caller's, the one the caller's servers were given:
  a workspace below the repository's root no longer sends the child to the wrong store.
- **Facts in the loop, judgement with the model.** The harness states what it observed
  and refuses only on evidence; what to make of it is the model's call, with the practice
  in the system prompt.
  - A command failing again and again is said once, at three failures, as a fact: the
    command, the count, what the failures reported. It no longer forbids editing a target.
  - A cluster job is held only while a file written this session fails the built-in
    check, the findings named; unchecked but sound code goes ahead.
  - `sleep` is refused only when the turn would just wait: `sleep 2 && curl …` waits for
    work of its own.
  - Deleting a file needs it known to exist, not its directory listed.
  - A refusal of one action no longer stops other actions from being asked: only the
    same action refused twice, or a run stopped at the prompt, settles the question.
  - A refusal reports what blocked it, without a suggested next tool or a list of
    missing evidence.
  - Plan mode asks for one file read before the plan, whatever the request says; the
    turn budget still unlocks the plan when there is nothing to read.
  - The thinking budget the user chose applies at every step.
  - A suite run (`pytest`, `pytest tests/`) counts the test files it covered as run.
- A turn is held to its checklist once it has started on it, not to the file names its
  prose mentions.

- Each model call is fitted to the window once, before the call; the second pass after
  every dispatch is gone. On vLLM the answer is sized from the per-message counts the
  budget already holds, not from a tokenization of the whole prompt at every call, and the
  count cache evicts the least recently used text instead of emptying itself at once.
- The git and file reads that report a shell command's effect run off the event loop, and
  the repository after the command is read once instead of three times.

- A skill the user invokes with `/<name>` is joined to the query that named it rather than
  to the system message for that query alone: it stays in the conversation for the
  follow-ups of the same task.
- One summariser serves every compaction; the CLI's `/compact` now fits its request to
  the window as the in-query compaction does, where a long history came back with no
  summary.
- What the model reads says what is so: a `key=value` line is no longer said to be
  "recorded" (it is the output stating the number; `check=fail` or a non-zero `failed=`
  marks the run failing), "if the same error occurs twice, stop" goes (it contradicted the
  repair budget), the missing-module reminder names the check that exists rather than a
  removed one, `proxy_eval_status` no longer asks to be polled while a watched run resumes
  the turn, and the rule on compute allocations matches the hold: no launch over code a
  local check rejected.

- **A third prose variant to measure.** `lean_gates` drops from the prompt what a gate or
  a tool result already says at the moment it applies: the refusal readings (the refusal's
  hint carries them), the rules the gates enforce (approval, repeated refusals, the
  compute hold), absolute paths, a memory scope having no default, the question card's
  mechanics, the check's own description, and the parallel-call rule restated by
  Sub-agents. Every shipped variant now keeps the prompt counterpart of each nudge,
  which a test checks: `lean_validation` and `lean_doctrine` had dropped some of them.
- The Skills section says a `/name` skill comes joined to the user's message, where it
  now is.

- One definition each, shared by every reader: a write (`capabilities.is_write`), a
  check's retry budget spent and "nothing left to repair" (`workflow.state`), the required
  steps left unticked (`workflow.commitments`). The ladder no longer waited on a file that
  cannot be read as text before concluding, as the nudges and the completion gate already
  did not.
- The check's reminder states its findings and how often each file failed, with no advice
  on how to repair.
- A context window is cached per endpoint and model, once (a vLLM server and a Ray router
  may give one model name two windows); the prompt-cache log reads the same on both
  backends (`cached=`, `prompt_total=`, `hit_rate=`, `output=`, `tools=`).
- The tool list a query sees is the mode's advertised list, with no per-query filter
  between them.

- An approval card no longer freezes the agent while it waits. In VS Code and in a
  sub-agent, the step's other calls and the run watchers go on until the user answers;
  the terminal still asks in place, its prompt owning the screen.
- The execution context's `workspace_root` goes: only the removed declared-edit
  tracker read it; the gates read the agent's.

### Removed
- The proxy's resume notice (code changed since a session's last run, when another
  session or none was driving it): with no session owning a proxy, a resumption cannot
  be told from the next iteration.
- The guidance nudges `doc`, `blast_radius`, `creation` and `todo`, the `denial` nudge,
  the mid-loop "tick the step off" and "moving test" reminders, and the annotations
  suggesting a fork or a probe's placement. Their practice stays in the system prompt.
- The edit lock on a file past its retry budget: the workflow concludes, and whether
  another edit is worth it is the model's call.
- The keyword lists over the user's request (`context/signals.py`), last read by the plan
  mode, and the bookkeeping only the removed nudges read.
- Code nothing reached: the empty per-query tool filter, a search-match summariser, a
  text truncator, a duplicate attachment formatter, the wrappers over `exercise_route` and
  the read-only exemption, and the counters reset for nudges that no longer exist.

### Fixed
- A `shutdown` from a client was always refused: the client asking counted as an
  attachment, one of the reasons a server stays up.
- The webview's toggle panel lists the nudges of the extension packs and switches them on
  and off, as `/nudges` does; the server sent them, the panel never showed them.
- Four proxy hints named the wrong tool: the verdict on a run, the diff of the last two
  and the ratchet view are `proxy_eval_status`'s, the profile `proxy_eval`'s.
- Copies of two repositories with the same name (a project and its clone elsewhere)
  shared one directory, and sweeping one's abandoned copies could delete a copy of the
  other that had no marker. Each repository's copies now have a directory of their own.
- A sub-agent's copy of a workspace that is a sub-directory of its repository worked at
  the repository's top, so a fork moved its paths to the wrong place; it now works at the
  workspace's place in the copy.
- A proxy defined with `root=` elsewhere ran its command, harness and profilers locally in
  the agent's workspace, while its batch job ran them in its root: a path either spelled
  relative named a different file on each. Everything a proxy runs now starts in its root.
- A proxy batch run (`proxy_cluster`) no longer needs the compute nodes to see MIMIR's
  installation. Its job ran the runner, the measuring launcher and the post-run step from
  there, so on a site whose nodes mount only the scratch area it died at once, and copying
  the project, which the refusal advised, did not help. Each submission now runs a copy of
  MIMIR's node-side code staged in the proxy store (`.mimir-runtime/`, about ten
  megabytes, once per content of the package), and the node's Python is looked for on the
  job's `PATH` too (`python3.X`, `python3`, 3.10 or later). A queued job keeps the code it
  was submitted with when MIMIR is updated meanwhile.
- Two waits on the user overlapping in one loop and ending out of order could leave the
  human-time count stuck, and the next tool budget read crashed; the pause is now counted.
- A compaction inside a query kept "the last four messages": after a step of four calls
  or more that tail held only results, whose assistant turn went into the summary, and the
  pairing repair then deleted them, the newest evidence of the run. The kept tail now
  starts at a pair boundary, and the query's own message is never summarised.
- An identical call that had failed three times was refused for the rest of the query,
  so the test run after a fix could not be made. A successful write, file or shell, makes
  it a new attempt; it also clears the "will not return anything else" count, and a
  write that failed is no longer refused as "already applied".
- A file only read was kept for `/undo`, which then wrote it back over any later change
  made outside the turn; only writes are snapshotted now.
- "Not installed" was decided by this process's PATH, so `module load gcc && gcc …` or a
  virtualenv's `pytest` read as missing and their failures were never charged. It is read
  from the run's own shell: exit 127, or `name: command not found`.
- `cannot import name` (a circular import, a moved API) was reported as a missing module.
- The mandatory check rejected valid Rust (`fn f<'a>(x: &'a str)`) and C macros
  (`#define OPEN (`); preprocessor lines past the first line of a file were never skipped.
- Three mid-loop reminders carried their "automated reminder" tag twice; the ledger
  handed back before a conclusion could be an empty list.
- The cross-file grep after a rename named `bash_run` instead of the shell tool, and was
  credited to the model as its own search.
- An annotated failed call kept its arguments in the window; with Anthropic, arguments
  and text the budget had cut were still sent whole, while the budget counted them cut.

## [1.28.0] — 2026-12-03

### Added
- **A memory says when the files it names are gone or changed.** A memory records the
  files its text names, with their digest; `memory_search` and `memory_list_all` give
  each its `drift` (missing, changed), and the memory index in the prompt marks a memory
  whose file is gone. `memory_update` records the files afresh.
- **A sub-agent inherits the session's "always".** A grant the user gave for a tool a
  child may be granted holds in the child: an axis worked in a copy no longer asks again
  for `proxy_eval`, and a child that cannot ask is no longer refused it.
- **The cost of a small change is measured.** Three small-change tasks join the
  `scientific` benchmark (a docstring, a rename, a loop bound); every task names its
  `level`, and `python -m mimir.evals compare` tables the cost per level. Two prose
  variants to measure ship in `mimir/evals/variants/` (`lean_validation`,
  `lean_doctrine`).

### Fixed
- Two prompt bullets (Discovery's last, Thinking's last) ran on the line before them.

## [1.27.0] — 2026-12-03

### Added
- **`proxy_eval(op='profile', tool=...)`** profiles with the sampler named (`py-spy`,
  `perf`, `callgrind`, `cprofile`) in place of the one chosen for what the run loads,
  for when that one missed the code; a profiler that cannot run here says why.
- **Amdahl's ceiling of an edit.** Before a run is measured, the files it changed since
  the best run are weighed against that run's profile: when even removing every stack
  through them (and through the files built with them, what the profile cannot place
  and its sampling error) could not gain `min_improvement`, `proxy_eval(op='run')`
  refuses it, unless `beyond_ceiling` says what the edit changes past the profile. A gain
  past the ceiling is said (`ceiling_note`); `proxy_eval_status(op='ceiling')` gives it
  for the files as they stand. Profiles keep each file's inclusive share (`reach`).

### Fixed
- `proxy_cluster(op='eval')` records the run's `axis` in the ledger, as `proxy_eval` does.
- A baseline's `build_note` reaches the run's results, not only the ledger.

## [1.26.0] — 2026-12-03

### Added
- **The baseline says what an edit will cost to build.** When the build is long, the
  dependencies the build tools wrote (ninja's log, make-format `.d` files, CMake's
  `depend.make`) say which files an edit of a file optimised compiles again, and a header
  everything includes is named before the first variant pays for it (`build_note`).
- **`proxy_manage(op='fork', name, axis)`** sets an optimisation session up again in a
  sub-agent's copy of the repository, as `<session>-<axis>`: its registration with the
  paths moved to the copy, its suite, references and spec. The copy's brief tells a
  sub-agent working an axis to fork rather than register a proxy by hand.

## [1.25.0] — 2026-12-03

### Added
- **An image a tool returns is shown to the model.** Claude reads it in the tool result,
  a model served elsewhere with `MIMIR_SEES_IMAGES=1`; the result's text keeps a note in
  its place, never its base64, and an image is counted as a picture.
- **`@run:<proxy>/<run id>` and `@proxy:<name>` attach a run or a session.** A server's
  resource templates are read at connection, and a mention of one of their instances is
  read from that server.
- **The connect form lists the Claude models your key may use**, from the Models API
  (the key typed, else `ANTHROPIC_API_KEY`); the list in settings is the fallback, and
  its default now names the current models.

### Changed
- **`proxy_eval_status(op='runs')` lists the newest 20 runs and the best**, with how many
  it leaves out; **`op='graph'` shows at most 40 runs a session**: the kept ones and the
  near misses, then the newest.

### Fixed
- **An image in a tool's result no longer fills the context with its base64.**
- **An accepted run hangs under the best it beat** in the attempt graph, the code map
  and `axes_tried` (its independent axes were never found): each read the best after
  the run settled, which for an accepted run is itself.

## [1.24.0] — 2026-11-30

### Added
- **A machine's peaks are measured where none are registered.** The memory bandwidth
  (a STREAM triad on every core, else a NumPy copy) and the double-precision compute (a
  DGEMM) of the machine a session runs on, once per machine; the hardware bound a stall
  is judged against uses them, saying where they come from.
- **`proxy_eval(op='profile', level='scaling')`**: the longest case timed at 1, 2, 4…
  threads up to the cores here, with speedup, efficiency, the Karp–Flatt fraction and
  Amdahl's serial fraction and the speedup it caps.
- **`proxy_eval_status(op='efficiency')`**: what a session cost (its runs by verdict;
  the time spent building, measuring and on the rest, idle stretches set apart) and the
  gain its best holds over its baseline, per hour of work.
- **`proxy_eval_status(op='patch', run_a=...)`**: the code a run changed, as unified
  diffs, against the run it was measured on (or `run_b`), on either snapshot backend.

### Changed
- **Without git, a writing sub-agent or a merge is told how to get it**: ask the user,
  `git init`, the proxy store and build outputs ignored, a first commit; it used to be
  sent around the work.

### Fixed
- **`apply_run` of an accepted run applies its edit.** It took the run's own tree as the
  one it was measured against, and applied nothing. Each ledger row now records the best
  it was judged against (`incumbent_run_id`).

## [1.23.0] — 2026-11-30

### Added
- **A timing gain is judged on its draws.** Each case keeps its replicates, and a gain
  on the primary counts only when the run's draws rank below the best's (one-sided
  Mann–Whitney, p ≤ 0.05) as well as clearing `min_improvement`: a few slow draws no
  longer hide a real gain, and a lucky median no longer passes for one. A near miss the
  test alone refused is advised to be drawn again with nine replicates.
- **Clock settings are part of a timing.** A run under another governor, turbo or
  frequency bounds than its baseline is `incomparable`; a case whose clock moved while
  its draws disagreed comes with a `clock_warning`.
- **One timed measure at a time on a machine.** Runs and profiles of every session
  take turns (`queued` while they wait); `configure(measure='concurrent')` opts out.
- **`configure` takes `repeat` and `min_improvement`.**
- **`proxy_judge(run_id, decision, reason)`** judges a tradeoff or takes back the best.
  `report_verdict` no longer does: it judges what a run's output showed.

### Changed
- **A baseline too noisy to be a reference is not recorded** (`noisy`, its draws spread
  past half their median); the reply says how to quiet the machine.
- **From five replicates, a case's spread is its interquartile range.**
- **`proxy_eval(op='run')` is refused on a cluster's login node**, pointing at
  `proxy_cluster(op='eval')`; `on_login=True` measures there anyway.
- **`rebaseline` adopts a run that measured the tree as it stands**, when there is one
  quiet enough, instead of leaving the session to measure it again.
- **A build that costs more than the measure, by far, is said** (`build_warning`).

## [1.22.0] — 2026-11-30

### Changed
- **The checklist no longer costs the prompt cache between turns.** It leaves the system
  message, which every tick rewrote, along with everything a provider had cached after
  it; it is said in the conversation before the user's message, only when it changed.
  A finished checklist is said as finished, not as the plan for what follows.
- **A plan proposed is not a plan owed.** A turn that writes a checklist, ticks nothing
  and edits nothing may stop to ask; it was nudged to carry the plan out and its answer
  reported the steps as incomplete.
- **A call to Claude without thinking runs without it.** Omitting the parameter left Opus
  5 and 5.5, Sonnet 5 and 5.5, Haiku 5.5 and Fable thinking at every step (a sub-agent's
  included); each is now asked its own way (`disabled`, `between_tools`, or `low` effort
  where thinking cannot be turned off).
- **The Claude API gets no guidance nudges**, whatever name a proxy or an alias serves the
  model under: each was a billed step more. Verification is unchanged.
- **A tool result is one line of JSON**, and a diff is bounded (a line at 1,000
  characters, the whole at 40,000): a data file written on one line no longer puts its
  whole content into every later request.

## [1.21.0] — 2026-11-30

### Added
- **A site's CA is trusted.** `MIMIR_CA_BUNDLE` (else `SSL_CERT_FILE`) names a CA file
  trusted beside the usual roots by the model endpoint, the embedder, the Anthropic client
  and the web and GitHub tools. **Before, `SSL_CERT_FILE` was ignored by the vLLM client:
  a private CA left only `VLLM_VERIFY_SSL=0`.**
- **Locks hold on NFS and Lustre.** Where the filesystem refuses `flock`, the server's
  claim on its workspace and the proxy store's locks are a directory naming their holder;
  the server no longer refuses to start there.
- **A fetch that reached no server says retrying will not help**, as on a compute node
  without network.

### Changed
- **Stop ends the shell command the turn waits on**, and the sub-agents it waits on with
  their own commands.
- **`list_directory` lists the first 500 entries** of a directory and says how many there
  are.
- **The proxy store is left out of what a shell command changed.**

### Fixed
- **An "always" given in VS Code is honoured.** The panel recorded it and asked again at
  the next call; the policy gate now reads every grant, whatever front-end gave it.
- **The edit tools keep a file's mode.** A rewritten script stayed `0600` and lost its
  executable bit; a new file now gets what the umask gives.
- **`ctags` output in another encoding** no longer fails the symbol outline.

### Security
- **`python3 -m X` is its own family for "always".** All modules shared one scope, so
  *always* on `python3 -m pytest` covered `python3 -m pip install …`.
- **The symbolic maths tool runs no code.** An expression is read as mathematics
  (numbers, arithmetic, names, SymPy's functions) before SymPy parses it; `sympify`
  evaluated whatever it was given.
- **The shell runs only the words it checked.** A brace expansion outside quotes
  (`{a,/etc/passwd}`), the compound commands (`if`, `for`, `while`, `{ … }`) and `builtin`
  are refused; `time`, `setsid`, `!` and `env -S` are looked through; a path built from an
  expansion is refused for any command that takes paths, not only the known ones; and a
  glob such as `.*`, which matches `..` in this bash, is confined as the parent.

## [1.20.0] — 2026-11-30

### Added
- **SWE-bench and SciCode as benchmarks.** `mimir.evals.benchmarks.swebench:SWEBench` (Lite,
  Verified, full) runs the agent on the repository at the issue's base commit and grades
  its diff with SWE-bench's harness; `mimir.evals.benchmarks.scicode:SciCode` has the agent write a
  problem's sub-steps in `solution.py` and grades each against SciCode's expected values.
  `pip install -e ".[bench]"` brings what they need.
- **Batch-graded benchmarks.** A `BatchAdapter` (`collect`, then `grade` over every run at
  once) plugs into `mimir.runner` beside the run-by-run `BenchmarkAdapter`.
- **`python -m mimir.evals run`** takes `--adapter-arg KEY=VALUE` for the adapter,
  `--resume` to carry on an interrupted report, `--keep-workspaces` to leave each task's
  workspace on disk.
- **A task's `timeout_secs`** stops its run as Stop does; the workspace is graded as it
  stands and the run says `timed_out`.
- **What a run cost, in full.** Completion and prefix-cached tokens beside the prompt's,
  the prompt size of each step and its peak, side calls (a compaction) apart from the
  loop's steps, the context passes by kind, the time to the final answer. The compare
  report tables them and adds McNemar's paired test.
- **A task holds the run to a context and an approver**: `context_mode`,
  `max_context_tokens`, `compaction=False`, and `approval="refuse"`, which denies and
  records each request.
- **The meter** (`python -m mimir.evals.meter`): an OpenAI-compatible relay in front of
  the served models that records every completion request by the run that made it.
- **Other agents on the same tasks**: `--agent mini-swe-agent|opencode|copilot`, each run
  as one more condition, through the meter (`--meter`, `--meter-log`).
- **The context passes say what they did**: the `status` events of a compaction, an
  eviction (now announced), a result cut, an elision and the backstop carry a `context`
  field with their figures.

- **A server that dies is started again.** A tool call whose MCP server died restarts it
  with the same tools (three times at most); a read is sent again, any other call is told
  its effect is unknown. A server that does not answer its handshake within 60 s, or fails
  to start, is left out and the conversation starts without it, with a card saying which.
- **A turn the server died in comes back.** Its steps are kept in `turn.live.jsonl` while
  it runs; reopening the conversation puts them back with a note that the turn was
  interrupted.

### Changed
- **A model call is retried by its HTTP status.** 408, 409, 429 and 5xx are tried again,
  waiting at least what the provider's `retry-after` asks (up to a minute); other 4xx
  errors and errors of MIMIR's own code are not. The SDKs no longer retry underneath, and
  a connection is given up after 10 s.
- **A prompt the provider refuses as too long is fitted and sent once more**, to 85 % of
  what was sent, instead of ending the turn.
- **A model refusal ends the turn and says so**, instead of being retried as an empty turn.
- **A tool call cut by the output limit is not run.** The model is told why and how to
  write a large file in parts; a half-written file no longer lands on disk.
- **What a failed attempt streamed is taken off the screen** before the retry
  (`stream_reset`).
- **Stop ends a stalled model stream at once**, and a tool call the client gives up on is
  cancelled on its server.
- **A streamed request to an OpenAI-compatible server asks for its usage** whatever the log
  level, so the context bar is calibrated on the server's own count in streaming too.
- **A compaction's model call goes through the run's backend** in `mimir.runner`; a
  scripted run no longer reaches the live one when the history is compacted.
- **The benchmark adapters sit in `mimir.evals.benchmarks`**: the scientific one is now
  `--adapter mimir.evals.benchmarks.scientific:Scientific`.
- **The runner removes each task's workspace once graded**, which it left in the temp
  directory (`keep_workspaces=True` keeps them).

## [1.19.0] — 2026-11-23

### Added
- **The cache logs name the tool list.** `anthropic cache:` and `vllm prefix cache:` carry
  `tools=<digest>` of the list as sent, and each server's start-up line what its tools add
  to every request.
- **`proxy_get(op='help')`** returns a proxy tool's reference in full.
- **A tool brings the method its work follows.** `tool_caps(skill=...)` names a skill;
  the first successful reply of such a tool in a conversation comes with that skill
  joined, pinned like a loaded one, unless it is already loaded, invoked, switched off
  or the user's alone. The proxy tools bring `proxy-optimize` (`proxy_merge`
  `proxy-merge`), the cluster tools that start work `run-on-cluster`.

### Changed
- **A ticked step no longer costs the prompt cache.** The system message carries the
  checklist as the turn starts and is not rewritten within it: each tick rewrote it,
  so the whole history was processed again at every step ticked. `todo_write`,
  `todo_update` and `todo_read` reply with the list as it now stands (`checklist`,
  rendered as the system message renders it), and the latest such reply is pinned
  against the history budget.
- **Plan mode keeps one tool list for the whole turn.** During the explore phase the
  plan-document tool refuses a plan instead of being withheld, so reaching the drafting
  phase no longer rebuilds the tool list and voids the prompt cache mid-turn.
- **`spawn_agent` says what to do with its reply in the reply.** A run the approval mode
  held back brings `blocked_note`, and a committed copy's `note` asks for the axes to be
  merged; the description keeps a short account of the fields, about 2 k characters less.
- **Every tool weighs less.** The `doing` argument every tool takes is described in one
  line instead of five, about 7 k tokens less on every request with all servers on.
- **The long proxy tools are described by their contract.** `proxy_eval`,
  `proxy_cluster`, `proxy_manage` and `proxy_merge` list their operations and what each
  parameter is (`proxy_eval` in 6.2 k characters instead of 14.8 k); the whole reference,
  as it was, comes back from `proxy_get(op='help', name=<tool>)`, which needs no approval,
  and a call missing an argument says so.

## [1.18.0] — 2026-11-20

### Added
- **Several objectives, relative constraints, a bound.** `proxy_eval(op='init'|'configure',
  spec=...)` says what a session optimises and under what: objectives (the first the
  primary, a secondary with a tolerance), constraints with a threshold, a factor of the
  baseline's value (`of_baseline`) or both, `precision_floor` (an error may reach what the
  sealed field's type allows, 1e-5 in float32: a reordered sum is not a wrong one),
  directives, the program's own metrics, and the hardware's bound with how it was worked
  out. A run better on one objective and worse on another is a `tradeoff`, judged with
  `report_verdict`. `proxy_eval_status(op='metrics')` lists the metrics, the spec and its
  history.
- **A spec changes with a reason.** Once a session is measured, a change gives its reason,
  kept in `spec_history.jsonl` with what it loosened. A best that no longer meets the
  constraints is retired, and the last kept run that does is the best again, so a
  correctness fix is not judged against code that was fast because it was wrong.
  `report_verdict(verdict='rejected')` on the best takes it back when no metric can say it.
- **`level='asm'`.** The instruction mix of a GPU kernel's SASS (Nsight Compute) or a CPU
  function's machine code (`perf annotate`): opcodes by how often they ran, calls into slow
  paths, spills. The kernel view also gives the FMA, ALU and LSU pipes' use, registers and
  spilled bytes, and names the pipe that bounds it (`compute: alu`).
- **`proxy_eval(op='apply_run', run_id=...)`** puts a run's own edit back onto the files, to
  combine small gains and measure them together.

### Changed
- **`stalled` before `converged`.** After `max_stall` runs without a gain, a session
  converges only when its best is near the hardware's bound (the declared bound, else the
  roofline of the proxy's `flops` and `bytes_moved` against its peaks). Otherwise it
  reports `stalled`, asks for the bound and a profile down to the instructions, and
  converges after one more streak.
- **A rejection says what its version did.** A run more than twice the margin (or 5 %)
  slower than the best is `regressed`: it is profiled, its profile comes beside the best's,
  and the reply asks for a diagnosis before the reset. A run better by less than the margin
  is a `near_miss`, kept on record. `axes_tried` lists `near_misses`, `regressed` and
  `not_kept` apart, and says a rejection rules out a version, not an idea. The code map
  shows "not kept", "near miss" or "regressed" where it said "ruled out".

### Fixed
- **A refactor kept as neutral no longer moves the value to beat.** The faster run stays
  the reference, so neutral runs cannot let the time drift up a margin at a time.

## [1.17.0] — 2026-11-16

### Added
- **`mimir.workspace.stateHome` moves MIMIR's state.** Sessions, memory, plans and server
  logs live under `~/.mimir`; this setting (user settings only) puts them elsewhere, as
  `MIMIR_STATE_HOME` did through `mimir.server.env`. A leading `~` is expanded. Existing
  state is not moved: copy the workspace folders and `global` to keep it.

### Changed
- **The installation stays in `~/.mimir`.** `install.sh` no longer follows
  `MIMIR_STATE_HOME`: uv, the portable Python and the launcher (`bin`, `python`,
  `python.d`, `pythons`) are always under `~/.mimir`, where the extension looks for
  them. Only sessions, memory, plans and logs move with the state home.
- **The measured region on a GPU.** Kernels run asynchronously, so a region could close
  before they finished and the time came out too short. Each mark now waits for the GPU
  first. The C, C++ and Python helpers find CUDA or HIP among the libraries the process
  has already loaded (CuPy, PyTorch, Numba, a binding, the CUDA runtime), with nothing
  extra to link. The Fortran helper waits under CUDA Fortran and OpenACC. Under CUDA the
  region is also Nsight's range: Nsight Systems traces the region alone, and its shares
  are of the region's time. Nsight Compute profiles a kernel's first launch inside the
  region. Both go back to the whole run when nothing was captured. A new
  `region_peak_device_mb` gives the GPU memory the run's own processes held during the
  region.

## [1.16.0] — 2026-11-16

### Added
- **The harness counts for nothing.** A harness can now mark the call to the code it
  measures, and the server measures that region itself: `region_time_s`,
  `region_peak_rss_mb`, `region_peak_rss_total_mb` and `region_extra_mb` (what the
  code itself allocated). When it marks one, `time_s` is that time, and a `time_s` the
  harness prints is set aside. The helpers are in `mimir/servers/proxy/region/`:
  `mimir_region.py`, `mimir_region.h` (C, C++) and `mimir_region.f90` (Fortran). Any
  other language writes two lines to the FIFO named by `MIMIR_REGION`. Outside MIMIR they
  do nothing. `proxy_manage(op='scaffold')` copies the Python helper and marks its
  harnesses. A harness that marks nothing is measured as before, and `results` says so
  (`harness_counted`).
- **Profiles set the harness apart.** What only the harness does (its inputs, its check,
  the libraries it calls for them) is reported as `harness`, and the other shares are of
  the rest. With a marked region, perf and callgrind record that region alone
  (`window: measured region`).
- **The profiler fits what runs.** It is chosen from what the measured run actually
  loaded (Python, libgfortran, libcudart…) and the language of the code. Python with
  native code is profiled by perf when py-spy is missing, with Python's frames named
  from Python 3.12. Under `mpirun`, `srun`, `mpiexec`, `aprun` or `jsrun`, rank 0 is
  profiled. Wrappers (`env`, `uv run`, `conda run`, `taskset`…) and shell scripts are
  looked through. perf is tried for real before it is chosen, and callgrind takes over
  where perf is blocked: it needs no privilege, and counts instructions rather than time.

## [1.15.0] — 2026-11-16

### Added
- **LSF, beside Slurm.** The optimization loop can now send its runs to an LSF cluster
  from a login node. `proxy_cluster` submits them with `bsub`, and a build sent to its
  own queue runs ahead of the measurement (`-w "done()"`, `-ti`). `sbatch_submit`,
  `slurm_job_status`, `slurm_watch` and `slurm_cancel` work on LSF too, through `bsub`,
  `bjobs`, `bhist` and `bkill`, and so does a script that runs `bsub` itself. The
  arguments keep Slurm's names: `partition` is the queue. A remote LSF login node is
  learned after one `ssh <host> bjobs`, or with `slurm_schedulers(add=...)`, which now
  says which scheduler it found. The partition and node listings stay Slurm-only.
- **LSF allocations are recognised.** A host with `bjobs` is a login node, and a shell
  inside a `bsub -Is` allocation is that node (`execution_context` says
  `scheduler: lsf`), where `proxy_eval(op='run')` measures on the node.

### Changed
- **`proxy_slurm` is now `proxy_cluster`**, since it submits to LSF as well.

### Security
- **`bsub` and `bkill` are refused in the shell**, like `sbatch` and `scancel`. An LSF
  job submitted from bash was neither held until a local check passed nor tracked, and
  `bkill 0` cancels every job of yours.
- **MIMIR's state is private.** `~/.mimir` followed the umask, so on a login node other
  users could read transcripts, plans and job records. The state directories are made
  `0700` when MIMIR starts, and `install.sh` creates them so.
- **A workspace can no longer redirect MIMIR.** `mimir.wsUrl` (sent the conversation and
  your token anywhere), `mimir.releaseHome` (installed an extension for every window),
  `mimir.workspace.scratchDir` (`"~"` made your home writable unasked),
  `mimir.subagents.copiesDir` and the `mimir.customization` directories are read from user
  settings only. **A value set in a workspace's `.vscode/settings.json` is now ignored:
  move it to your user settings.** No state or scratch directory may be the home itself.
- **A release anyone can write is not installed.** The update and the release interpreter
  are refused when any user of the machine could have rewritten them.
- **"Always" on a chain covers that chain.** It covered every command sharing its first
  two words, so *always* on `pytest -q && curl … | sh` approved any `pytest -q …`, and on
  one `python3 -c` every inline program. In `auto`, a command that makes a link and goes on
  is asked.
- Smaller fixes: a line break in an `#SBATCH` field is refused, `scancel` quotes its id,
  `proxy_eval(op='diff')` reads only the session's runs, the plan panel opens web links
  only and loads no remote image, nonces come from `crypto`, `MIMIR_WS_TOKEN` must be 32
  characters or more, and an API key passed as `--vllm-api-key`/`--ray-api-key` (readable
  in `/proc` by every user) prints a warning.
- **`http_get` asks once per host.** It went out unasked to any URL that did not look like
  an API, so a query string could carry a secret away, in plan mode too. *Always* covers
  that host. The address checked is now the one connected to (a name that rebinds to
  `127.0.0.1` is refused at connect), `100.64.0.0/10` and `198.18.0.0/15` are blocked,
  and headers do not follow a redirect to another host.
- **No server holds a key it does not need.** Every MCP server inherited the API keys, so
  `cat /proc/$PPID/environ` from a shell command printed them, and proxy runs and Slurm
  jobs carried them into their logs. A server now gets the environment without its
  secrets, plus its own (GitHub its token, the embedding readers the endpoint's key, the
  sub-agent server its model's). **A user server that read a key from the environment no
  longer finds it.**
- **Writing a memory asks.** A memory is read back into every later conversation that
  shares it, so a line a fetched page wrote there steered them all; `memory_add` and
  `memory_update` are `recoverable` now, and *always* covers one scope. The prompt calls
  the index notes, not instructions.
- **No tool reads the server's token.** `server.json` sits in the state directory, which
  is read without asking; a call naming it is refused.
- **TLS to vLLM and Ray Serve is verified by default.** `mimir.vllmVerifySsl` was on, but
  the server only verified when told `VLLM_VERIFY_SSL=1`: the endpoint's key and every
  prompt went to whoever answered. **An endpoint behind a private CA needs
  `VLLM_VERIFY_SSL=0` (or the setting unchecked), or `SSL_CERT_FILE` pointing at the CA.**
- **The GitHub token goes to GitHub only.** A file's raw URL comes from the API's answer;
  the token now goes to `https` GitHub hosts alone, `owner` and `repo` are quoted, and an
  answer is read up to 4 MB.
- **A command that reads no longer runs or writes unasked.** A read-only shell command is
  waived from approval in every mode, and several read while doing more: `sed -n '1e cmd'`
  and `sed 'w ~/.bashrc'`, `git -c core.fsmonitor=… status`, `git log --output=…`,
  `env GIT_EXTERNAL_DIFF=… git diff`, `find -delete`, `git branch -D`. A reading head is
  now read-only only with arguments that keep it so; the others ask like any run.
- **A scheduler name is never read as an ssh option.** `scheduler="-oProxyCommand=…"`
  ran a local command from cluster tools that ask nothing. A host is a name, an address or
  `user@host`, anything else is refused, and `--` ends ssh's options before it.
- **The extension starts the server without a shell.** The model name, taken from the
  endpoint's own list, went into a `bash -c` line: another user of a login node serving
  `/v1/models` on the default port while yours was down could run a command as you, and
  without a click on a remembered connection. Every value is now one argument; the log is
  opened `0600`.
- **Writing where code runs later asks, in every mode.** `.mimir/` (plugins and servers
  MIMIR loads), `.git/` (hooks, `core.fsmonitor`), `.vscode/` and `proxy_bench/registry.json`
  get the out-of-workspace card, tagged *runs code later*, even in `auto`. MIMIR's own git
  calls run no hook and no fsmonitor.
- **A workspace's own plugins and servers are accepted first.** In a terminal, MIMIR lists
  the `.mimir/plugins` and `.mimir/servers` files not yet accepted and asks once; accepting
  records their SHA-256, so a changed file is asked about again, and nobody at the
  terminal loads nothing new. In VS Code the folder's trust answers.
- **A connection to the server must present its token.** The server took any client that
  reached its port, whatever its origin: another user of a login node, or a page open in
  a browser on the same machine, could drive an agent that runs commands. Each server now
  generates a token, kept in its `server.json` (mode `0600`), and refuses a handshake
  without `Authorization: Bearer <token>` with a 401; a browser cannot send that header on
  a WebSocket. The extension does this on its own for a server of the workspace. **A
  server on another host needs a change:** set `MIMIR_WS_TOKEN` there and the new
  `mimir.wsToken` setting here. A non-loopback bind prints a warning, and `install.sh` no
  longer suggests `--host 0.0.0.0`: `ws://` is not encrypted, so use an SSH tunnel.
  An extension older than the server is refused too: reload the window when offered.
- **Opening a folder runs nothing of it.** The extension started `python -m` from the
  workspace, which puts that folder first on `sys.path`: a project's `argparse.py` ran as
  the server started, before any approval. The server now starts from the extension's
  directory and moves to the workspace with `--cwd`. MIMIR also needs a trusted folder:
  in VS Code's Restricted Mode it stays off, since a workspace's `.mimir/plugins`,
  `.mimir/servers` and `mimir.pythonPath` run code by design. Started by hand, prefer
  `mimir-server`, which is safe from any directory.

### Fixed
- **`MIMIR_STATE_HOME` set through `mimir.server.env` works.** The server published its
  address in that directory while the extension looked in the default one, so it waited
  120 s and gave up. The extension reads the registry from the server's own environment.

## [1.14.0] — 2026-11-06

### Added
- **A code map request targets any file, or whole tiers.** The form searches the
  workspace's files as the chat's "@" does, with the same list and ranking (arrows and
  Enter, or a click), a file off the map included. A **Tier** button takes in all the
  components of a tier, and a second press takes them off; Shift+click adds a band's
  component. A file target's message gives the file's share of the time, not its module's,
  and a target off the map opens instead of failing to show on it.
- **The Cluster section says where every job runs, sub-agents' included.** A badge names
  the partition and the node (`gpu · gpu007`; a queued job, its partition and id):
  `slurm_job_status` and the proxy's run status now report `partitions` from the same
  `squeue` call. The runs of a sub-agent still working show beside the conversation's,
  written by its watcher to `runs.json` in its session, and each badge is coloured by
  whoever launched it (blue for the conversation, purple for a sub-agent). A folded
  section counts its runs on its title, one pill per origin.
- **Proxies can be merged with git, and the whole measured.** Each proxy kept its gain
  measured against its own baseline, in a sub-agent's copy or in this session, and
  putting them together was left to the orchestrator by hand, with nothing to say whether
  the gains added up. `proxy_merge` picks each proxy's kept patch (baseline to best
  accepted tree, from the snapshot store, no branch needed) as a git commit in a
  sub-agent's copy, a three-way merge from that proxy's own baseline. A conflict stops
  the merge with both sides and what each proxy was doing: the agent resolves a trivial
  one and asks the user about a choice of method (`resolved`, `pause`). The merged code
  is then a new proxy over every source's own cases, so proxies of different suites
  merge: each kernel is judged against its gain alone and the whole is the total time
  (`total_time_s`, a new run-level metric). A kernel that lost its gain is put to the
  user, who may `drop` its proxy; nothing is set aside on its own. Work already committed on
  the branch is taken out before the copy is measured untouched, so its kernel is not
  judged against itself. Two proxies that ran at the same time in one tree, on a file
  both change, are flagged in the plan, the report and the map: each one's patch and gain
  alone may hold the other's work. A merge leaves its
  branch and its proxy, whose suite and per-source entries go with its `clean`. The
  proxy-merge skill has the protocol.
- **The code map's proxy picker is a list.** The plain dropdown gave a name and nothing
  else. Each proxy now has a line: its branch, its runs, its gain so far, whether it is
  active, a merge or frozen, and a click anywhere on it shows that proxy. Proxies ticked together are drawn together, with what
  merging them promises and the conflicts to resolve, and **Merge**, in the list or on the
  forecast, asks the agent to merge them as soon as two are ticked. A merge session draws its
  proxies, its conflicts (resolved or not), where it stands, each proxy's kernels in the merge
  against alone, and the whole.
- **The optimisation graph outlives its proxy.** `proxy_manage(op='clean')` took the
  ledger and the snapshots the code map draws from, so a clean at the end of a campaign
  erased its whole curve; `rebaseline` moved the ledger aside, where the map no longer
  read it. Both now freeze the session as the map draws it (steps, files changed,
  dependencies, profiles) into `proxy_bench/history/<proxy>@<stamp>.json` first, and
  refuse if it cannot be written. A frozen session is offered beside the live proxies,
  drawn alone or in the combined curve, and a request keeps the runs it had.
- **A sub-agent can be stopped.** `subagent_stop(job_key)` ends a run the orchestrator
  no longer needs (an axis dropped, a task overtaken), which otherwise spent its whole
  budget and held a slot. It stops at its next step; its result says it was stopped,
  not that its budget ran out, and its copy stays for `continue_from`.
- **A sub-agent's prompt can be read in the Sub-agents drawer.** An opened card shows,
  under "Prompt", what the orchestrator sent: its context, then the task. The card keeps
  the context (`subagent.json`); the list leaves it out and the detail view serves it.
- **A sub-agent can carry on where another stopped.** `spawn_agent(continue_from="sub-…")`
  puts the new one on the earlier one's branch, in its copy while it stands (build tree
  and unfinished changes included), else in a fresh copy of that branch, with its task,
  handoff and checklist. One axis stays one branch, so there is nothing to merge between
  the two. It is refused while the earlier one still runs or is already being continued,
  and when it changed nothing. The drawer says which sub-agent continues which, and a
  stopped run's result now points at `continue_from`.
- **The run cards at the bottom of the chat can be hidden.** While a job, a build or a
  sub-agent ran, its card stayed under the thread for as long as the run lasted.
  **Hide** folds them to one line that counts the runs, and a click on it shows them
  again.

### Changed
- **A skill named with `/name` anywhere in a message is loaded, every time.** Only a
  `/name` opening the message was; one further in was left to the model's judgement. Now
  each `/name` naming a skill, at the start or after a space, folds that skill in before
  the first step (several per message), and the trace says `⊙ Skill invoked`. The `/`
  dropdown opens mid-message too, offering skills alone, and an invoked skill is tinted
  purple in the input and drawn as a purple chip in the sent message, apart from the
  blue `@`-attachments.
- **A skill can be loaded again, and as many as needed.** The model was refused a skill
  already loaded and any past the third. It may now reload one whose instructions are out
  of view (the pin moves to the new copy) and load any number.
- **The agent merges and measures its proxies itself, in its own workspace.** Once two or
  more optimisation axes are back with accepted gains, the main agent plans and starts the
  merge unasked (the system prompt, the proxy-merge and proxy-optimize skills,
  `spawn_agent`'s answer say so); the user still decides a choice of method in a conflict
  and a kernel that lost its gain. `proxy_merge(op='start')` no longer needs a sub-agent's
  copy: in the workspace it checks out a branch of its own, `mimir/merge-<stamp>`, and the
  workspace goes back to the user's branch, with the session active before, once the
  merge is measured or paused; `next` and `drop` take it to the merge's branch again. It
  refuses a tree with changes git tracks, a run under way on its files, a proxy store git
  tracks, and another merge on the workspace; while a merge holds it, the other sessions'
  runs, profiles and resets are refused. Sub-agents merge only when several combinations
  are compared at once, one copy each. The code map's **Merge** says so.
- **A profile reads at a glance on the code map.** "Where time goes" holds the profile
  once, no longer repeated in the step's card: whose profile it is (tool, samples, case),
  then each list with a bar under each row on its largest — files, functions (their file
  under them when they span several), GPU kernels, the heap at its peak. The GPU's time is
  one stacked bar of kernels, copies and idle; the hardware counters are tiles, the DRAM's
  bandwidth a gauge that turns amber past 70 % of its peak; one kernel's compute, memory
  and occupancy are gauges beside what bounds it. On the map, a bar's figure has a column
  of its own, so it never runs into the bar; a box with a CPU and a GPU bar grows to hold
  both; and the requests' pills ride the box's top edge beside the steps', no longer
  covering its figures or its functions.
- **A cluster can be forgotten from the Cluster drawer, and one that never answered is not
  listed.** Each remote scheduler's row offers **Forget this cluster**, which, once
  confirmed, drops it from the workspace's schedulers with its cached hardware and its node
  profiles (`slurm_schedulers(forget=…)` now clears both); it comes back the next time a
  Slurm command succeeds over ssh to it. A scheduler whose hardware could not be read gets
  no row instead of a "did not answer" one, and the drawer no longer lists the registry's
  names before the agent is up. A panel group may now carry a `call`, a server's tool and
  arguments the client runs only as the last report offered them.
- **The Optimisation drawer draws the session's curve.** The section opens on the best
  value, its change over the baseline (`−34% · 1.51×`, green when it is a gain) and how
  many runs were tried and kept; below, every run in the order it settled — kept, not
  kept, failed, or taken on another machine — with the best so far stepping from the
  dashed baseline and the room won shaded. Hovering a run reads out its number, axis,
  value and verdict. The `metric`, `best so far` and `steps` lines give way to it once a
  step has settled. A panel section may now carry a `chart`, passed through unread.
- **The Cluster drawer shows where a job can actually go, and how much room is there.**
  Only the partitions the user can submit to are described — the ones `sinfo` lists,
  up, not root-only and open to one of the user's accounts — and only the nodes in them:
  login and service nodes in no partition are gone, and a node down, drained, reserved
  or not responding is counted rather than offered. Each scheduler's row says what is
  free now and opens onto a table, one row per partition: idle nodes, free CPUs and
  GPUs (the spare cores of partly used nodes included) and the jobs already waiting for
  it, crossed with `squeue` over every user. A `hidden` line says what was left out and
  why, and the kinds of node follow under a `Machine types` heading, named by where and
  what they are (`gpu — 4× a100 · 64 CPUs · 503 GB`) rather than by a list of node names. The
  room is read again every 30 s; the section's top-level partition lines are gone.
  A panel group may now carry a `table` (`{columns, rows}`), which the drawer draws as
  is, for any server.
- **The agent's cluster tools follow the same rule.** `slurm_nodes`, `slurm_node_profile`
  and `slurm_partitions` describe only what the user can submit to and count the rest in
  `left_out` (`all_nodes=True` / `all_partitions=True` list everything; a named node is
  always described); a partition left out says why when asked for. `slurm_partitions`
  also returns what already waits on each partition, from `squeue`. Where
  `PrivateData=jobs` hides other users' jobs, the drawer, `slurm_partitions` and
  `slurm_queue(user_only=False)` say that only the user's own jobs are visible.

### Fixed
- **A job started by a `.sh` is tracked as the cluster job it is.** A script run through
  `bash_run` read as a local process with a PID, or as finished once its `sbatch`
  returned. Its jobs are now found from the ids it prints, or, for a script naming
  `sbatch`, `srun` or `salloc` or running one, from what entered the queue during its run:
  an `exec ssh "$FRONTEND" "srun …"` is read in the run's own processes, which give the
  host a script keeps in a variable, and that scheduler is learned. A detached run
  stays open until they end, sits on the cluster's row with its job, node and partition,
  ends on their verdict, and stopping it cancels them; a blocking run hands them over to
  be watched. They are the session's own, for `slurm_cancel` and the unwatched-jobs
  reminder.
- **An opened run keeps a build's line inside its card.** The phase held the line of the
  bar and could not shrink, so a compilation's `[ 42%] Building CXX object …` ran past the
  card and the drawer. The bar and its percentage keep their line, and the phase wraps
  under them.
- **A merge is measured against the machine's noise.** `total_time_s`, its metric, and
  `best_time_s` counted as reproducible: each case of a merge ran once against gains taken
  on a median of three, no noise floor was ever set, so `flagged` stood on the first
  source's configured margin, and no machine was pinned. Both are timing metrics now,
  three replicates by default with their spread read on the cases' `time_s`, and a merged
  run taken on another machine is named again rather than reported.
- **A run that measured nothing is no baseline.** It opened the launch gate, so the next
  edit was accepted with nothing to compare it to, and a merge went on past a tree that
  never ran. Without a value of the metric the gate stays closed, a feasible run is not
  kept as the best and counts no stall, and a merge measures its tree again. A measured
  baseline that fails its requirements is now profiled, as every baseline is.
- **The code map leaves out the runs' outputs.** `proxy_bench/`'s runs, optimisation
  state, references, suites and history were scanned, so a Slurm run's `postrun.py` was
  drawn as code. The harnesses stay, and no longer weigh on where the code starts.
- **The scientific-computing drawer remembers the sections you folded.** Each opening
  of the drawer opened every section again; the folded ones are now kept in the
  webview's storage, across openings and reloads of the window.
- **The Optimisation section shows the proxy you pin.** It showed only this
  conversation's active proxy, which a run launched by name on another proxy does not
  move, so the section stayed on the earlier one with no way to look at the other. With
  several sessions in the workspace, a selector at the head of the section pins any proxy
  by name, or *the agent's active proxy* (moved by `init`, a re-baseline or a merge,
  never by a run, the agent's or a sub-agent's). The pin is kept across the drawer's
  refreshes and the window's reloads. Any section may offer such a pick: a `choice` in
  its answer, passed back as the argument its `panel` spec names (`choice_arg`).
- **A profile sees the code a harness starts, not the harness waiting on it.** py-spy
  followed only the harness: one that runs its code in a child process put all the run's
  time on its own line, and the code map showed nothing else. py-spy now follows the
  Python processes the command starts (`--subprocesses`, with full file names); when it
  still sees less than half the run's measured time (a compiled program the harness
  starts), perf profiles it again and the profile that puts more time in the workspace is
  kept, or the profile says why perf could not. The memory view did the same: memray and
  tracemalloc trace the harness alone, so when they hold less than half the measured peak,
  heaptrack or massif, which follow child processes, trace it again. massif now keeps
  every snapshot detailed, so a heap that never shrinks still has its peak's stacks, and
  tracemalloc watches the heap every 10 ms instead of 50, so a short peak is not missed.
- **Compiled code is profiled whatever binds it to the harness, with or without `-g`.**
  A native frame without a source line (a Fortran program the harness starts, an f2py,
  pybind11, nanobind, ctypes or cffi module it loads) fell back on the harness,
  so a Python bench script driving Fortran held all the time and memory, and the map's
  boxes no function. Each symbol now lands on the workspace file that defines it, opened
  at its definition: `module::procedure` for gfortran and Intel, external and `bind(c)`
  procedures, C++ methods by their class. A py-spy profile that still leaves more than
  half the run on the harness's own script is taken again by perf, and the memory view
  likewise by heaptrack or massif.
- **The code map's Functions toggle no longer grows empty boxes.** The boxes grew for
  three functions whenever the profile had any, even when none was in the module's files;
  they grow by the rows the fullest module needs, and when no function of the map's files
  took time the legend names the files the time went to.
- **A skill invoked with `/name` no longer bars it for the rest of the session.** Its
  instructions lasted one message, but it stayed recorded as loaded, so on the next
  message the model was refused it with nothing in view.
- **Two merges started in the same second no longer collide.** Both took
  `merge-<stamp>` and the second failed as already registered; a merge without a name
  now takes `-2`, `-3`… when its stamp is taken.
- **The code map stays where you are looking.** A refresh (⟳, a re-map after a run, a
  pick) threw the page back to the top; the page, the map and the charts sideways and
  the side pane's lists now keep their scroll. The session strip and the merge graph were
  cut in a narrow tab; they scroll sideways. Ticking a proxy moved the list under the
  cursor (the button's label grew with the ticks, the Functions toggle came and went
  beside it, the list lost its scroll); the button keeps one width at the header's end.
  A merge proxy picked showed nothing of itself until the whole was measured: the map now
  outlines the files of the proxies merged so far, the picker's line and button and the
  graph's title name what it merges, and a box ticks every proxy, or a group's, at once.
- **A Slurm job's badge lands on its node kind again.** The hpc server upper-cased all of
  `squeue`'s output to read the state words, node names included, so `GPU007` never
  matched the `gpu007` the tree lists and a job showed on its cluster's row only. Only
  the state words are upper-cased now.
- **Editing a sent message keeps the context as it was.** Once a compaction or a trim had
  rewritten the window since that message, the rewind rebuilt it from the whole untrimmed
  record: the context bar jumped past the limit and the next query compacted it all over
  again. Each checkpoint keeps its window (the summaries, then where the record takes
  over), and the rewind puts it back.
- **The code map answers while the agent thinks.** A pick, a tick or a refresh waited for
  the model call under way to end: the call streamed synchronously on the loop the map is
  built on, and the editor's connection read nothing else while a map was on its way. The
  model call and the history's compaction run in a thread, and the map is served beside
  the connection's read loop.
- **A proxy's patch holds only its own files.** Sub-agents work in copies of their own but
  keep one snapshot store, whose single index every snapshot committed whole: a proxy's
  best tree carried the files another proxy had staged from its copy, and the merge
  forecast drew conflicts between proxies whose commits never touched the same file.
  Each snapshot now has an index of its own, and two copies no longer race on one; a
  patch read from an older snapshot keeps only the files under its proxy's
  `optimize_paths`.
- **No handshake traceback at startup, and a server is told from a stranger on its port.**
  The extension and the server checked that a server was up by connecting to its port and
  hanging up; websockets logged each check as "opening handshake failed", with three chained
  tracebacks, and any process holding the port passed. The server answers `GET /alive` with
  its pid, as plain HTTP before any handshake, and both ends ask that. A server started
  before this answers 426 and is still taken as alive. websockets 14 or later is required.
- **Starting MIMIR shows, and the first code map comes sooner.** Opening the drawer before
  the first query builds the agent (the model backend and every MCP server), and nothing
  said so: the "Starting MIMIR" line showed only during a turn, and the context bar stayed
  grey, provisional, until a query. The line now shows whatever starts the agent, and the
  bar is filled as soon as it is up. **Open map** opens its tab at once, saying it is
  mapping the code, instead of nothing until the answer. The proxy server reads each
  snapshot's files in one git call rather than one per file, and builds the map's
  optimisation steps in the background as it starts, so the first open does not wait on
  them.
- **The code map answers at once.** A click that only selects (a module, a component,
  a file, a request) restyled nothing and drew the whole map again, measuring each box's
  name and functions by laying the page out at every letter cut; widening the tab did the
  same at every frame and rebuilt the side pane too. A selection now restyles the map
  drawn, names are fitted on a canvas once, a rule break's mark sits on its edge's
  computed middle, and a resize draws the map alone.
- **A sub-agent's optimisation session no longer takes its parent's.** The proxy pointer
  of a session sat at `opt_runs/active_session.<id>`, and a sub-agent's id runs under its
  parent's (`<id>/subagents/<child>`), so whichever wrote first turned the other's pointer
  into a directory ("Is a directory") and the parent could not open a session until the
  folder was removed by hand. Pointers now live at `opt_runs/active_sessions/<id>/proxy`,
  and a cleared one takes its empty directories with it. A session open across the update
  is opened again with `proxy_eval(op='init')`; old `active_session.*` entries can be
  deleted.
- **The code map shows the optimisation steps when only sub-agents measured.** Without an
  active session of its own, the map drew nothing; it now draws the proxy whose ledger
  moved last, and the picker still offers the others and every proxy at once.
- **The code map follows the runs sub-agents settle.** It re-mapped only on this window's
  own calls; the open tab now also watches the proxy bench's ledgers, profiles and
  requests, so the curve grows as each agent's run lands, detached or not.
- **Following a working sub-agent no longer sends the drawer back to the top.** Each
  re-read of the opened card emptied it until the answer landed; it now stays on screen.
- **A sub-agent killed mid-run no longer leaves its copy of the repository behind.** Its
  card names the copy from the start, so the next reclaim commits what it held on its
  branch and removes it, and the panel and the orchestrator see where that work is.
- **The code map no longer hangs on a workspace that is itself a Python package.** An
  `__init__.py` at the root sent the module naming into an endless climb.
- **An R&D request no longer stays "trying" on the map after its runs.** A run tagged
  `[R3.k]` settled with the ratchet's next step ("reset to the best, edit, run again"), so
  the agent went on optimising and never closed the request. Its results now carry
  `request_progress` and the request's own next step: the next variant to measure, or,
  once every variant is measured, `reset_to_best` then
  `proxy_request(op='update', status='done', conclusion=…)`.
- **The code map no longer re-maps at every status poll.** While a run went, the agent's
  `proxy_eval_status` polls each told an open map tab to map the code again, so it
  flickered every ~20 s. A tool declaring `CODE_MAP_MOVES` now names the ops that write
  with `map_moves_when`: `proxy_eval_status` moves the map only for `results`,
  `proxy_request` only for `open` and `update`.
- **The code map shows every metric a profile took.** A profile taken with
  `proxy_eval(op='profile')` after its run's verdict did not reach the map: the session was
  cached on the ledger's mtime alone, which the profile leaves as it was; it is now also
  cached on the runs' profiles. When the CPU side could not be sampled (perf not allowed
  on a cluster), the GPU trace and the heap were dropped with it; they now reach the step's
  card, and the map draws the GPU's bars alone. The hardware counters (IPC, miss rates,
  DRAM traffic against its peak) and one kernel's throughput and what bounds it
  (`level='counters'` and `'kernel'`) were never sent; they now show in the step's card
  and under "Where time goes".

## [1.13.0] — 2026-11-03

### Added
- **R&D requests from the code map.** A module, file, function, component or the whole
  code can be given a request for the agent: a numerical method, an algorithm, external
  code to bring in, parallelism, data layout, precision, or an analysis and refactor of
  the architecture (the form lists the cycles, rule breaks and coupling the map finds
  there). **Study** has the agent read and propose without editing; **Try** has it
  implement each variant from the same starting code and measure it through the
  session's ratchet, where a refactor step is kept when it costs no time beyond the
  noise. Requests are numbered (R1, R2…), kept in `proxy_bench/requests.json`, shown on
  the modules they target and in a Requests list with their variants side by side, and
  the tab follows them on its own. New: the `proxy_request` tool, `proxy_eval(op='reset_to_request')`
  and the `map-request` skill.
- **The code map shows the time per function.** The profile's costliest functions, by their
  own time, are listed in the side pane over the whole code and for the module or file
  selected; the header's **Functions** toggle also lists each module's three costliest in
  its box. A function opens at its line: the costliest sampled one, or where cProfile found
  it defined.

### Changed
- **The optimisation strip is a chart.** The metric's axis, the baseline dashed, the best
  value as a step line and one dot per run (green when kept, hollow when ruled out), with
  a chip per run under it to pick it by.
- **The code map fills its tab.** Its columns follow the window's width, so a wide tab
  leaves no gap beside the side pane.
- **A file in the code map's lists opens with a double-click** (or Ctrl/Cmd-click); a click
  still shows it on the map. The ↗ beside each is gone.

### Fixed
- **A state directory MIMIR cannot write is named, not hidden.** When `~/.mimir` (or
  `MIMIR_STATE_HOME`) is not writable, the extension used to fail silently, with no
  log, since the log lives there too. It now says which directory and why, and the
  server stops at once with the same advice, instead of waiting a minute and then
  blaming another server for the lock. The server's output is unbuffered, so a server
  stuck or killed at startup no longer leaves an empty log.
- **`npm run deploy` updates the code map too.** Updating an installed extension in place
  copied the chat's bundles but not the code map's (`codemap.js`), so the map tab kept
  its old page after an update. It now copies the whole build.
- **The code map's request form stays inside its pane.** A long path or name (a target,
  a function, a refactor's findings) widened the whole form past the side pane; a target
  is now cut at its start, keeping the file and function that tell it apart, and paths
  wrap.
- **"Analyse the architecture" and "New request…" show what they opened.** The form
  opened at the top of the side pane, out of sight when the tab is narrow (the pane then
  sits under the map), so the button looked dead. The form is now scrolled into view
  when it is not, pulses once, and takes the cursor; the header's button stays pressed
  while the analysis is open, and pressing it again goes back to it.
- **A request's study is read in the chat.** The map no longer repeats the agent's
  summary: a request links to its conversation (**See the study in the chat**), which the
  chat switches to and scrolls to the agent's answer, marked a moment. A message from the
  map always goes out in agent mode, a study included. A request continued in the chat
  ("go ahead with the second variant") still shows its runs on the map: the agent tags
  them, can attach one launched without the tag, and is reminded of the open requests
  when a run names none.
- **The code map follows the optimisation session on its own.** A run that settles, a
  background run's results read, a request recorded: the map tab, when open, maps the
  code again by itself, without taking the focus, its header saying so as for ⟳. It goes
  by those events (the tools that move the map declare `CODE_MAP_MOVES`), not by a timer:
  nothing is scanned while nothing happens, and a hidden tab catches up once it is seen.
  The 20 s polling for R&D requests is gone.
- **The code map's ⟳ says what it is doing.** It scans the workspace again (files,
  dependencies, the optimisation steps; no model call), and when nothing changed the map
  came back the same, so the click looked lost. The button now turns while the scan runs,
  the header then says when the code was mapped, and a server with no map to give (no
  agent connected) or no answer within a minute is said instead of nothing.

## [1.12.0] — 2026-11-02

### Added
- **A sent message can be edited, and the conversation goes back to it.** Double-clicking
  a message you sent reopens it (it takes a deeper tint on hover), also while the agent
  is working; sending the edit shows what going back undoes and, once
  confirmed, removes everything after that message, puts back the files the agent wrote
  since (edit tools and shell commands alike; a file someone else changed since is left
  and named), stops the runs it started since, restores its checklist and carried context,
  and sends the edited message. A note in the conversation says what was done.
- **The code map switches between proxies, or shows them all.** With sessions on more
  than one proxy, the map tab's header has a picker: the active session, any other
  proxy's, or **Every proxy (cumulative)**, which lays every proxy's steps out in the
  order they settled, each value as a multiple of its own proxy's baseline, with a total
  per proxy; **Since baseline** then marks every proxy's kept changes together. The
  choice stays with the tab, and choosing never changes the agent's active session.

## [1.11.1] — 2026-10-23

### Fixed
- **A component clicked in the drawer's Architecture map opens the code map on it.**
  The map tab used to open on the whole code; it now selects the component, brings out
  its modules and their links, and shows what it is made of and what it depends on.
  Clicking a band of the map does the same.

## [1.11.0] — 2026-10-23

### Added
- **A code map of the workspace.** The Scientific computing drawer has an
  **Architecture** section (files, languages, rule breaks, module cycles, bindings across
  languages, and a small map of the components stacked by tier) and an **Open map** button that draws the code in an editor tab: its modules
  in bands by component, stacked by the links the build declares, every dependency
  coloured by kind. Python, C/C++ and Fortran are read alike, and the edges between them
  too (pybind11, nanobind, Cython, f2py, f90wrap, ctypes/cffi, `bind(c)`, embedded
  Python), each marked exact or by name only. The agent can ask for the same map with the
  `code_map` tool.
- **The optimisation session on the code map.** With a session open, the map tab shows
  its steps across the top (the best value as it went, each run kept or ruled out with
  its axis and its metric against the incumbent) and marks on the map what a step
  changed: the files it touched, the dependencies it added or removed, alone or for
  every kept step since the baseline. Each step is read back from the proxy's own
  snapshots, so a run that was ruled out still shows what it tried.

- **Where the time goes.** The baseline and every kept run of an optimisation session
  are profiled after their verdict (py-spy or cProfile for Python, perf for compiled
  code), and the time is given to the workspace's files: the code map shows a time bar
  per module, a step's card lists where its time went, the drawer names the hottest file,
  and the agent reads `where_time_goes` in its results. `proxy_eval(op="profile")`
  profiles the code as it stands, and the map's **Profile** button asks for it. A profile
  is never part of the measurement. When no profiler can run (perf blocked by the
  kernel's settings, say), the profile says why.

### Changed
- **The Optimisation section of the drawer** says the session in one line (steps tried,
  kept, change since baseline) and opens the code map for the rest, instead of listing
  the axes tried, ruled out and independent.

## [1.10.0] — 2026-10-23

### Changed
- **MIMIR's notifications leave the screen after 5 seconds** of the window having
  focus, instead of staying until closed. They move to the notification centre (the
  bell), buttons included. `mimir.notifications.duration` sets the time; 0 keeps the
  old behaviour.

### Fixed
- **A server that cannot start because the disk quota is exceeded, or the disk is
  full, now says so.** An error notification, also written to the "MIMIR Server"
  output, names the directory it could not write to. Before, the server exited with
  an empty log and only its exit code was shown.
- **Skills can be run from the "/" menu again.** The menu listed only the session
  commands until the "Servers & skills" panel had been opened once. It now shows
  both kinds under their own headings, each row tagged `command` or `skill`, a
  switched-off skill dimmed.

## [1.9.0] — 2026-10-23

### Added
- **Sub-agents can submit Slurm jobs** at the "build & run" level. The orchestrator may
  grant them `sbatch_submit`, `salloc_submit` and the proxy's cluster runs. Each
  submission is still an approval card, badged with the sub-agent it comes from, and a
  job still running when the sub-agent ends is handed to the conversation. At
  "explore", no submitter is ever granted.
- **`mimir.subagents.copiesDir`** (`MIMIR_SUBAGENT_COPIES_DIR`) chooses where working
  sub-agents get their copy of the repository. One copy per sub-agent, each on its own
  `sub-xxxxxxxx` branch.

### Changed
- **Sub-agent copies go under `$SCRATCH` when it is set**, instead of `/tmp`, so the
  compute nodes see them. Without it, they stay in the local temp dir, and a sub-agent
  allowed to submit is told its jobs cannot read its copy. A copy is no longer
  reclaimed while a Slurm job submitted from it may still be running.
- **Sub-agent copies are private to their user.** Their directory is made `0700`, and
  one already there that is a symlink or someone else's is refused, as the scratchpad's
  already was. On a shared `/tmp` or project scratch, another user could otherwise read
  a copy or change the code it builds.
- **The agent's scratchpad goes under `$SCRATCH` when it is set**, instead of `/tmp`,
  so a Slurm job can run a test script the agent wrote there. Without it, it stays in
  the temp dir. **`mimir.workspace.scratchDir`** (`MIMIR_SCRATCH_DIR`) chooses another
  place.

## [1.8.0] — 2026-10-20

### Added
- **Stop a run from the scientific panel.** Open a run's badge and press Cancel: after a
  confirmation, MIMIR stops it with the call its own server provides (`bash_job_stop`,
  `slurm_cancel`, the proxy's `cancel`/`stop`), and the conversation is told at once
  rather than at the next poll. A sub-agent, or a process MIMIR only watches, has no
  button: nothing outside the conversation can stop it safely.
- **A dependency map for contributors**: [docs/dependency-map](docs/dependency-map/README.md)
  draws every unit of the code and every import between them, with the import
  statements behind each edge and ARCHITECTURE.md's rules checked on the way. It is
  generated from the code, and the test suite fails when it falls behind.
- **Measure a wording before changing it.** `python -m mimir.evals` runs a benchmark under
  the code's prompt and under prose variants — JSON files rewording the prompt's sections
  and the constant reminders by id — and compares them with intervals, saying when a gap is
  not measurable. A first-party scientific benchmark (`mimir.evals.scientific`) checks what
  a generic coding benchmark does not: an invariant kept, a tolerance respected, a
  speed-up claimed no higher than measured. See CONTRIBUTING.md.
- **A sub-agent hears how its runs are going**, as a conversation does: progress
  check-ins while a run it launched is going, and at once when its log turns bad.
- **A server can seal files the model must run only through its tools**
  (`mimir.shared.exec_seals`): running one directly is refused in the server's own words.
  The proxy server seals the proxy under optimisation this way.
- **`/diag nudges`** counts the reminders that reached the model, in this conversation or
  (`/diag nudges all`) in every conversation of the workspace, sub-agents included.
- **A sub-agent keeps its session journal** (`transcript.jsonl`) as a conversation does:
  its task, every event of its run, its answer.
- **The server's environment variables are VS Code settings.** Embeddings, Claude
  effort and thinking, Ollama's context window, session and server timeouts, sub-agent
  concurrency, the customization directories, extra read roots and the HPC budgets each
  have a setting that names the variable it sets, and `mimir.server.env` takes any
  other. The settings are grouped in sections (Connection, Model, Embeddings, Sessions
  and Server, Customization, HPC, Installation, Notifications, Advanced). A setting left
  at its default sets nothing, so a variable exported in the shell still applies;
  changing one offers to stop the running server, which keeps its old values.
- **An `anthropic` extra** with the Claude SDK, which `install.sh` installs by default.

### Changed
- **The reference docs live in `docs/`**: [ARCHITECTURE.md](docs/ARCHITECTURE.md),
  [SETUP.md](docs/SETUP.md), [POLICY.md](docs/POLICY.md) and the four `*_DETAILED.md`.
  README, CHANGELOG, CONTRIBUTING and LICENSE stay at the root.
- **The first query says MIMIR is starting** (the model backend, then the MCP servers)
  instead of looking like the model thinking.
- **No message can be sent while a plan or a question waits for an answer.** The input
  is hidden until the card is answered or expires; its "Other" field is the way to say
  something else.
- **The scientific panel shows only the sections that have something in them**, and
  each one folds. An opened run reads better: its kind and state, a progress bar, the
  whole command, where it runs and who launched it.
- **Sub-agents run longer**: up to an hour for reconnaissance and eight hours for a
  sub-agent that builds and measures, a hard cap at which it stops and hands back where it
  got to. A call waits on its sub-agent for up to about 19 minutes; one still working
  then carries on in the background, and the caller is resumed with its answer.
- **One set of slash commands for the terminal and the panel.** `/think`, `/thinking`
  and `/thinking-depth` are one command, as are `/stream` and `/streaming`, and both
  front-ends parse them the same way. `/modules` and `/backend` now work in the panel
  too; `/subagents` accepts the rung's former name (`parallel`) there as it did in the
  terminal.
- **The client is reorganised** (`mimir/client/`): settings, commands and
  conversations each have one home shared by both front-ends, and the WebSocket server
  no longer polls — an idle window costs nothing. See [ARCHITECTURE.md](docs/ARCHITECTURE.md).
- **The WebSocket server module moved.** Launching it by hand is now
  `python -m mimir.client.ui.ws.server.main` (it was `…ui.ws.ws_server`); the
  `mimir-server` command and the VS Code extension are unchanged for the user.
- **Bundled servers start through `servers/_launch.py`**, as modules of the
  `mimir.servers` package (`python servers/_launch.py mimir.servers.<domain>.<server>`
  to run one by hand). A server of `.mimir/servers/` still starts by its path.
- **Fewer reminders that cannot help.** The `state` reminder is gone (it could only fire
  in a narrow case after a validation reminder), the missing-module reminder speaks only
  right after the failing call, and the end of the refusal ladder is said once instead of
  sending a finished answer back.
- **Extension packs belong to their workspace.** The policies, nudges and post-tool
  hooks of `.mimir/plugins/` apply to the agents of that workspace only, instead of to
  every agent of the process. A pack registered from code (an embedding application)
  still applies to all of them.

### Fixed
- **`install.sh` no longer fails its smoke test** on a module that moved, and skips the
  extension with a clear message when Node.js is older than 20 instead of failing
  at the packaging step.
- ***MIMIR: Start Server* passes the same settings as a connect from the panel**; it
  dropped the TLS and `/tokenize` switches.
- **A run on no machine of the panel is shown.** A local shell run, with no scheduler
  row to sit on, appeared nowhere in the scientific panel; such runs are now listed
  under "Runs".
- **A job started with `ssh <host> … srun` shows as a job on that host**, not as a
  process of the local machine.
- **A window reopened while the server is stopping waits for the new one** instead of
  attaching to the server going away and failing on its first message.
- **`slurm_cancel` cancels a job this conversation submitted through a launcher or a
  script**, and still never another conversation's.
- **The extension writes to one "MIMIR Server" output channel** instead of opening a new
  one per message.
- **A `find -exec … > file` redirection is confined.** An operator inside the `-exec`
  payload was read as part of the nested command, so a redirection there could write outside
  the workspace without approval; any other operator there is refused.
- **Background runs come back whole after a reload.** A shell run re-armed from disk wakes
  with its output summary, a Slurm run keeps its kind, a run killed by a signal reads as
  `unknown` everywhere, and a sub-agent's run handed to its parent is polled in the right
  session and marked reported where later scans look.
- **Proxy runs on Slurm end.** They are read with the scheduler's accounting (and job
  arrays) like any Slurm job and recorded as finished, so a finished run no longer keeps the
  server from stopping; a watch on a proxy whose runs are gone ends instead of polling.
- **Deleting a conversation is no longer held up** by a killed or scratch shell job.
- **A sub-agent that fails to start gives its slot back.**
- **`mimir-server --cwd` takes effect.** The workspace root was resolved before the
  flag was applied, so `.mimir/` and the state directory followed the directory the
  server was launched from.
- **A setting chosen before the first query is checked at once.** An invalid value
  was accepted, recorded, and failed silently when the agent was built.
- **Every server or skill switched off before the first query stays off.** Only the
  last switch of each kind was replayed onto the agent built afterwards.
- **A sub-agent's question with a deadline reaches the user.** The relay to the
  delegating conversation accepted only the questions, and a deadline made it fail.
- **A cancelled turn is written down whether or not a window is open.** With none, the
  question stood unanswered in the history and the next turn was sent two in a row.
- **Starting a conversation's agent no longer waits for another one to close.**
- **The terminal sizes a full-context window by the model's own window**, not by a
  fixed 120 000 tokens.
- **Dropping MIMIR's co-author line covers the pull request too.** The default has
  always applied to both, but the sentence offering to leave it out named only the
  commit — which read as if the pull request, the published half, kept the line
  anyway. Either can be dropped, in any query, for one of them or for the rest of the
  conversation.
- **A refused cancellation says which refusal it is.** `proxy_eval(op='stop')` and
  `proxy_exec(op='cancel')` answered "not submitted by this conversation" to three
  different situations: a run of another conversation, a run that recorded no owner at
  all, and a job of this conversation submitted on two schedulers. Each now says what
  it found, and the last one names the schedulers to choose between.
- **A finished run's progress card leaves the thread.** The card for a detached run
  was settled on the first row that carried its job key, which is not always the row
  waiting on it: a status call the agent made about the same run matched first, and
  the launch row stayed marked as running, mid-"compiling", for the rest of the
  session. Every row waiting on the run is now settled, and only those — a status
  call that merely asked about it keeps its own result.
- **The progress card no longer covers the last lines of the conversation.** It sat
  over the bottom of the thread; it now takes its own strip under it.
- **A conversation can no longer cancel another conversation's jobs.** `slurm_cancel`
  only checked that the job belonged to the same Unix user, and the proxy's
  `cancel`/`stop` acted on any run directory of the workspace — including the shared
  `active` run of another conversation. Both now cancel only Slurm jobs submitted by
  the calling conversation or its sub-agents, on the scheduler they were submitted
  to, and stop only local runs it started. A sub-agent cannot cancel its parent's or
  a sibling's jobs, and jobs adopted with `slurm_watch` are never cancelled.
- **A new conversation no longer shows "waiting for the LLM backend".** Each
  conversation's agent probed the backend again, although the server had already seen
  it answer, and a conversation with no agent yet was shown as starting. The probe
  now runs once per server, and switching to a conversation reports whether its own
  agent is ready.
- **A sealed reference keeps its field.** `proxy_exec(op='reference')` and
  `op='benchmark_create'` stored the field only when the solver echoed
  `output_file=` in its metrics block, so a proxy writing to `{output_file}` got
  `output_stored: null` and no field comparison, silently. The field is now taken from
  `{output_file}` too, and a reference with no field at all says so.
- **Long baselines can be created with `proxy_exec`.** `reference`, `suite` and
  `benchmark_create` were cut off at the 120s tool limit and held the proxy server
  for the whole run. They now run as a job: the call waits for the result, and hands
  the job to the background watcher with `background=True`, when moved to the
  background, or after ~18 min.
- **The scientific-computing panel keeps itself current without `⟳`.** The cluster tree
  was held for five minutes whatever happened, so a node profiled or a scheduler
  recorded during a turn only appeared after a manual refresh. It is now rebuilt as soon
  as the registry or a node profile changes, and a cluster that did not answer is asked
  again after 30s rather than 5 minutes. The panel is also filled the moment the agent a
  drawer started is up, re-asked every 10s instead of 20s, and served off the socket's
  read loop, so a slow `sinfo` no longer holds back your messages or stacks up reports.
- **The panel's first read after start-up is quick and no longer stalls the agent.** The
  Machine section built the full host profile (modules, conda, `-march`…) to show four
  lines; it now reads only those, in ~2s instead of ~15s. Both panel reads run off their
  server's loop, so the agent's own calls to those servers no longer wait behind a cold
  `sinfo`. A report taken while the agent was coming up could also blank the drawer
  until `⟳`; the drawer now shows a read in progress until the real one lands.

## [1.7.0] — 2026-10-14

### Added
- **A sub-agent watches its own detached runs, and answers for them.** In `parallel` mode
  a child can start a build; nothing was watching it. The hook a watcher is registered
  through is installed on the agent the editor's own session owns, and a child's agent is
  built inside the delegation server, so every detached launch inside a child fell back to
  waiting the run out in-turn — on the child's own clock, inside its time budget. For the
  rung whose whole point is working in parallel that meant sitting on a step until a build
  finished instead of preparing the next one, and a run that outlived the budget outlived
  the only thing watching it. A child now registers its runs with a watcher of its own,
  ends its step, and is told the result at its next one, through the same channel a
  message you type mid-turn reaches the agent by. Whatever is still in flight when the
  child ends — out of time, or simply finished first — is handed to the conversation that
  delegated it, and the client adopts it before handing the answer back, so "nothing is
  left unwatched" is a guarantee rather than an instruction a model may skip. A child
  killed outright hands nothing over, and is picked up instead by the scan that reads runs
  off the disk, which now looks inside sub-agent sessions. Their wakes land in the
  conversation you are watching: nothing can open a sub-session as a conversation, so
  whose run it is and who hears about it are two different answers.
- **The scientific-computing panel shows the clusters you have registered, as a tree you
  open.** Every scheduler the workspace reaches, the kinds of machine on each, and what a
  probe read on one of them — CPU model, vector ISA, the name `-march=native` resolves to
  there, OS and glibc, GPU compute capability. A scheduler that did not answer is listed
  as unknown rather than as a cluster with no machines; the two are not the same thing,
  and only one is worth waiting for. Everything starts collapsed. A kind of node nothing
  has been profiled on offers the request that would fix it, written by the server that
  knows the scheduler and the partition — the click confirms and then asks, as a turn of
  yours, so the probe goes through the approval an irreversible call already requires.
  Panel sections can now carry a nested shape as well as a flat one, so this needed no new
  message and a plugin server can answer with a tree of its own.
- **The runs in flight appear on the machines running them.** A badge on a cluster's row
  and on its node's, which opens in place onto the job id or pid, the command, its state
  and phase, how long it has been going — and **which agent launched it**, named with its
  task when it was a sub-agent's. A detached shell command has no scheduler to name, which
  is what places it on this machine. This is the only place runs appear: the flat list
  under the sections is gone (see Removed).
- **MIMIR credits itself as co-author of the commits and pull requests it writes.** By
  default each one ends with a `Co-authored-by: MIMIR (<model>)` line naming the model the
  session runs on, filled in by the client rather than recalled by the model. It is a
  default, not a rule: ask in a query to leave it out, once or for the rest of the
  conversation.
- **A check-in reads the run's last lines, and stays quiet when there is nothing new.**
  The status of a running bash, Slurm or proxy job now carries its last five lines, and
  the watcher scans them for the signs of a run going wrong — non-finite values, an
  overflow, a traceback, a fatal signal, running out of memory. A sign not seen before on
  that job triggers a check-in at once, once per kind; a scheduled check-in that would say
  exactly what the last one said is skipped.

### Changed
- **The sub-agent rung moved to the settings popover.** How far a sub-agent may go is an
  agent setting — set once, read by every delegation — not a fact about the machine, so it
  sits beside thinking depth and enforcement rather than in the scientific-computing
  drawer. That drawer is now what the servers fill; the sub-agents at work still have
  their own drawer under the session that spawned them.
- **The `parallel` rung is now `build`** ("build & run" in the UI), named for what it
  grants. The old name is still accepted from stored preferences and `/subagents`.
- **The side drawers are as wide as you make them.** Drag the edge of the session list,
  the sub-agents or the scientific-computing panel — or focus it and use the arrow keys —
  and the width is remembered per drawer. At a fixed 220px a node kind's feature list, a
  CPU model and a sub-agent's task were all cropped, and an ellipsis is a fact no amount
  of widening gave back. Text is now never cut mid-word: a narrow drawer shows one line
  with the full text on hover, and past 360px values and titles wrap at word boundaries,
  up to two lines.
- **The panel's `⟳` reads past the servers' caches, and the drawer keeps itself current.**
  Every section is served from a cache so that refreshing on a timer stays cheap — one of
  them, the per-host cluster digest, for the life of the server — so pressing refresh
  handed back the page just read, and a cluster that was unreachable at startup stayed
  invisible. A tool that caches now names the argument that bypasses it, and only the
  reader's own press sets it. The drawer also re-asks every 20s while it is open: a queue
  moves and a job ends outside any turn, which is the one time nothing else was asking.
  Sections are asked concurrently, and every scheduler's digest is built concurrently.
- **The scientific-computing panel reads nearest first, and a node kind is named by its
  nodes.** The machine first, then the clusters, the optimisation last. The cluster digest
  kept only hardware fields, so node names never reached the panel and a probed node's
  profile was never found: each kind is now labelled by its nodes and opens onto one spec
  per line — arch, CPUs, GPU, memory, partitions, features, node count. `mem` is split
  into `cpu mem` and `gpu mem`, the latter per GPU from a probe, and said to be unknown
  until one runs, since Slurm's gres never carries it. Node kinds lose the "not profiled"
  badge, and the drawer's text is larger.
- **The interface wears one quiet style.** Drawers, chat, cards, composer and popovers
  share one shell: a one-pixel brand ribbon, section cards with an accent bar, tinted
  state pills, uniform radii. Colour emojis are replaced by monochrome line icons; a
  high-risk approval is an accent rail and a faint tint rather than a red frame; two- and
  three-way choices are segmented controls and on/off choices are switches.
- **Long sessions stay fast.** The thread renders the last 120 messages and grows by 120
  when you reach the top, anchored so nothing jumps. The end-of-turn transcript is sent
  whole once, then as deltas; a server that no longer holds the revision answers with the
  whole of it. Finding the last user message was a scan per message — quadratic in the
  history, and paid on every click, panel report and streamed chunk — and is now one
  pass. A drawer drag sizes the element once per frame and commits on release.
- **The verification ledger stays with the model, and leaves the chat.** It is still
  appended to the answer the model's history keeps; the bubble no longer shows it.
- **Node profiles are filed under the scheduler they were read on.** Slurm's node names
  are chosen per site, so two clusters each with a `node01` are two unrelated machines —
  and one flat directory had the second overwrite the first. `slurm_probe_node` and
  `slurm_node_profile` now take `scheduler=` like the eight cluster tools around them, so
  the nodes of a cluster behind `ssh` can be profiled at all: the probe script goes over
  on stdin and writes on the far side, and its result comes back in one round trip. A
  profile filed before this is read for no scheduler, since it records none and guessing
  would be the mistake the keying prevents; nothing breaks, and the node re-profiles when
  it is next asked about.
- **`bash_job` reads a run by its directory as well as by its handle.** A job directory is
  derived from the session, and a sub-agent's session is stored under its parent's, so a
  run handed over did not resolve from the handle alone — and resolved against the wrong
  session it read as "no such job", which is a *terminal* state, so the conversation would
  have been told a healthy build was lost seconds after taking it on. Admitted by
  containment: a directory inside the reading session's own state directory, which is
  exactly its own runs and its children's.

### Removed
- **The "previous session plan — resume or start fresh" card.** It was raised from the
  session load, and a session is loaded on every connect, so a dropped connection mid-turn
  put the question in the middle of the very work it was asking about. Neither answer was
  right there either: the plan of record is the checklist on disk, which the agent reads
  either way, so "start fresh" discarded a live plan while the turn that wrote it was
  still running. A checklist with work left on it is simply restored and shown.
- **The "Runs outside this turn" section of the scientific-computing panel.** The runs in
  flight are badges on the machines running them; a flat list under the sections said
  only where a run was not.

### Fixed
- **The scientific-computing panel fills itself on opening, instead of after the first
  question.** Its sections come from MCP servers, a conversation holds no agent until its
  first query, and the drawer asked a conversation that had none — so the clusters only
  ever appeared once something had been asked of the model. Opening it now starts that
  conversation's agent, without waiting on it. Until the servers answer, the drawer names
  the clusters the workspace has recorded on disk, and the rows you opened survive the
  swap. Typing is never blocked by it.
- **A run already reported no longer wakes its conversation again.** A second
  announcement of the same finished run — from the reconnect scan, the worker-build scan
  or the watcher — arriving after the first was delivered started another turn; both
  consumers now check the on-disk "reported" marker first. A sub-agent's run was marked
  under the parent session but looked for under the child's, so it was re-announced at
  every reconnection; the marker is now written and read where the run lives.
- **A wake read inside a running turn is settled.** A finished job steered into a turn in
  flight was dropped from the pending wakes without being marked reported, so every later
  scan — an agent rebuild, an attach — announced it again, restarting the step it gated
  and its approval card.
- **A reloaded session's last message no longer sticks below the live turn.** The counter
  that orders messages restarted at 1 after a window reload, so new rows sorted before the
  last stored message, which stayed pinned at the bottom while new work streamed above.
- **A job the queue reports as COMPLETED, FAILED or CANCELLED stops being followed.** Only
  `RUNNING` and `COMPLETING` counted as going, and `PENDING`, `CONFIGURING` and `REQUEUED`
  as waiting; anything else in the queue fell through to "a state I do not recognise, so
  presumably still running". On a site that runs Slurm accounting the next read caught it a
  moment later. On a site that does not there was nothing to catch it, and a cancelled job
  was polled for as long as the process lived. A terminal answer from the queue now settles
  the job there, which also saves a second read for every job that finishes. An array is
  unchanged: the worst outcome among its tasks wins, and one task still going keeps the job
  live.
- **A watcher's entry always leaves the table.** It was removed at each of three exits,
  which left one uncovered: a watch whose task raised stayed listed as holding a run. Every
  reader already ignored a finished task, so nothing misbehaved — but the table said
  something that was not true.

## [1.6.0] — 2026-10-12

### Added
- **The "@" menu lists the workspace's files.** Attaching a file meant typing its path
  from memory: the dropdown offered the MCP resources a server exposes and nothing else,
  so `@src/solver.py:40-80` worked only if you already knew the path, and a typo attached
  nothing at all (an unresolved `@token` is left as prose, by design). The files now sit
  under the resources, matched the way Quick Open matches — the typed letters in order,
  so `apcx` finds `webview/src/App.tsx`, and a hit in the file name outranks one in the
  directory. The list comes from the extension host, which is the only side that can see
  the workspace: one scan per window, kept until a file appears or disappears, with the
  dependency and cache trees (`node_modules`, `__pycache__`, `.venv`, …) left out.
- **Slurm schedulers behind `ssh`, found on their own — and more than one at a time.** On a
  login node where `sbatch` is not installed, every cluster tool answered "not available"
  and the work went out through a hand-written `ssh host "sbatch …"` instead — which is
  where the untracked submissions came from in the first place. MIMIR now notices a host
  the first time one of your own `ssh host "squeue …"` calls succeeds. Nothing to
  configure: the call that teaches it is the one you were already making, and it is read
  from the shell validator's own parse plus the exit status rather than from the text of
  the command. ssh's own settings stay in `~/.ssh/config`, where they belong.
- **`slurm_schedulers()` — every scheduler the workspace can submit to, and a choice made
  per job.** A login node reaches its own scheduler and whatever `ssh` gets to, and one
  conversation uses several: a reference run on the local scheduler while a sweep goes out
  to another cluster. The inventory belongs to the workspace rather than to the
  conversation: a cluster one session proved reachable is one the next can submit to
  without proving it again, which matches how a job's own record already works — any
  session can find a job another submitted, and it needs that job's scheduler to poll it
  on. So every cluster tool now takes `scheduler=` (`'local'`, or a
  hostname), learning a host *adds* a destination instead of replacing one, and a job
  submitted to any of them is watched and wakes you the same way. With two reachable, a
  submission that names none is refused with both listed rather than sent to one by
  default: which cluster a job belongs on follows the partitions and GPUs it needs and the
  filesystem holding its inputs, and that is a decision to make or to ask about, not to
  make silently. `slurm_schedulers(add=…)` records a host after checking `sbatch` answers
  there; `forget=` drops one.
- **Each scheduler says what its machines are.** Picking a cluster is half a question
  about hardware — the architectures, the GPUs, the partitions — and asking it of a
  scheduler behind `ssh` cost a round trip per candidate, so it tended not to be asked:
  the usual result is a binary built on the login node and submitted to nodes of another
  architecture, which dies on an illegal instruction after the queue wait. Every entry in
  `slurm_schedulers()` now carries that summary, built once per host for the life of the
  server. What is *free right now* is deliberately not there — it changes between two
  reads, and `slurm_nodes(scheduler=…)` stays the live answer. A cluster that does not
  reply is listed without hardware rather than as a cluster with none, and the listing
  never becomes an error because one of them is down. The same builder describes this
  machine, so a site that restricts `scontrol` degrades to `sinfo` here as well, and a
  Slurm that arrives from a modulefile is now found locally too.
- **A proxy run on Slurm is a job of the workspace too.** It is the proxy's own state
  machine and a row in a queue at the same time, and it was filed only as the first. So
  everything that asks "is anything watching this id" — the `watched` column of
  `slurm_queue`, the reminder that fires when a turn ends with work still running — read
  it as unwatched, and the fix they offer is to adopt the id, which puts a second watcher
  on a run already being polled: one result, two wakes. Its Slurm jobs are now recorded
  where those readers look, both halves of a split build/run submission. And a window
  that closes and comes back re-arms the proxy's *own* watcher, from the handle the run
  recorded beside its id — so a run that finishes while nothing is listening still wakes
  its conversation, which until now only happened for `sbatch_submit`.
- **A job is found wherever it is running.** The scheduler a job went to is written beside
  its id, but only as a cache: a poll that has no record — a job adopted from a launcher's
  output, a watcher re-armed from disk after a window reload, which has nothing but the id
  — asks every reachable scheduler and writes down whichever knew, so the next poll is one
  call again. Descriptors are keyed by host *and* id, because two clusters number
  independently: the same number is your production run on one and somebody else's sweep on
  the other, and keyed by id alone the first vouched for the second — reported as watched
  while nothing polled it.

### Changed
- **What a message attaches is marked, in the box and once sent, and a file mention opens
  the file.** The `@`-mentions were plain prose, which is where they were hardest to find
  again — and they are the part of a turn you come back to: which file, which lines. In a
  sent message each one is now drawn as a chip, and a file one is a button that opens the
  file in an editor tab, at the attached line range when the mention named one. While you
  type, the mentions are tinted inside the input itself, and the files the message will
  attach are listed as chips above it: a click opens one, "×" takes it back out of the
  draft. A resource mention is marked the same way everywhere but is never a link — it
  addresses a server, not a path. The reading of what counts as a mention is the server's
  own, so what is marked is exactly what the agent will resolve.

## [1.5.0] — 2026-10-12

### Added
- **`slurm_watch(job_id)` — watch a job MIMIR did not submit.** Tracking a run is the
  descriptor its submission writes, not a job id somebody has read, so work submitted
  through a site launcher or a script of your own — the normal way to submit anything with
  job arrays and dependencies — was invisible: nothing polled it, no wake was owed when it
  ended, and a server left running overnight had, as far as it could tell, nothing to do.
  This records the descriptor after the fact and returns the same handle `sbatch_submit`
  does, so the watcher arms and the wake path is unchanged. An array's base id covers every
  task. An id no reachable scheduler has heard of is refused rather than recorded, naming
  the ones that were asked.
- **`bash_watch(pid)` — watch a process already running.** The sibling of the above for
  work that is not a scheduler job at all: something a script of yours backgrounded, a
  `nohup` started outside a tool call. Same silence, same cause — no record, so no watcher,
  no wake and nothing holding the server open. It records the pid with its `/proc` start
  time, so a recycled pid cannot be mistaken for it, and says plainly what it cannot give
  you: an adopted process never had the exit-code trap, so when it ends the state is
  `unknown` rather than a `done` nobody observed.
- **A reminder, before you conclude, for work nothing is watching.** Every reachable
  scheduler is asked which jobs are yours and the disk which ones have a record; the difference is named, with
  both ways to hand one over. It rests on those two facts and never on the text of a
  command — a pattern matching `sbatch` fires on a `grep sbatch` and misses every wrapper
  ever written. And it reaches the reminder through the shell as well as through the cluster
  tools: any command that just proved the scheduler answers — your own `squeue`, here or
  over `ssh` — carries the gap back with it. That is the ordinary case, because a job
  submitted by a site launcher and checked with a `squeue` a second later never touches a
  typed tool at all. `slurm_queue` also marks each row `watched`, and a submission or an
  adoption says what is still unaccounted for.
- **Every path to Slurm goes through the same answer.** The proxy's own submissions and
  cancellations ran `sbatch`/`squeue`/`scancel` locally and in the raw, so the ratchet's
  runs stayed broken on a site whose schedulers are elsewhere; they now take the shared
  route. The platform profile still describes only the machine it runs on — it looks for no
  other host — but "no `sinfo` here" no longer reads as "no scheduler": with any known, it
  says where. And `salloc_submit` is refused outright when the scheduler it names is
  remote, rather than taking an allocation it cannot give a terminal to and handing it
  straight back.
- **A Slurm controller behind `ssh`, found on its own.** On a login node where `sbatch` is
  not installed, every cluster tool answered "not available" and the work went out through
  a hand-written `ssh host "sbatch …"` instead — which is where the untracked submissions
  came from in the first place. MIMIR now notices the host the first time one of your own
  `ssh host "squeue …"` calls succeeds, and sends its own cluster commands there from then
  on. Nothing to configure: the call that teaches it is the one you were already making,
  and it is read from the shell validator's own parse plus the exit status rather than from
  the text of the command. ssh's own settings stay in `~/.ssh/config`, where they belong.

### Fixed
- **A run taken back is now a run that ends with the window.** Reopening a workspace on a
  server that had been left running picked the conversation back up but kept the claim that
  made the process immortal — and a window that attaches to a server holds no child process
  to kill, so quitting MIMIR deliberately ended nothing: the server was simply found again
  on the next connect, after the panel had said closing the window would stop it. Attaching
  is now the take-back. The claim is dropped on arrival, the thread says so and says what
  closing the window now costs, and the window keeps the pid the registry gave it so it has
  something to signal. Leaving a run going a second time is a decision, made with the same
  button as the first time.
- **A conversation whose agent was asleep is now claimed when you detach.** An agent is
  built on a conversation's first query and released after ten minutes of idleness — and a
  conversation whose work is a job MIMIR cannot see has nothing holding its agent, so it was
  asleep at exactly the moment you left. The claim set was built from the live agents, so it
  came out empty for it; an empty claim is recorded as "not detached", and the server then
  stopped **thirty seconds** after the window closed, having just been asked to keep going.
  A claim is a conversation's request, not an agent's. Naming no conversation now also
  claims the one on screen, which a window detached before its first query claimed not at
  all. An id that names no conversation is still skipped — a claim nothing can ever take
  back would hold the process open for ever.
- **A server that stops itself now says so in the conversation.** The decision was printed
  in the process's own log, which nobody is reading, so a morning opened on a thread whose
  last line was hours old with nothing between — a night that reads as lost rather than as a
  decision taken. Both stops now write a stamped line into every conversation they were
  keeping, saying which stop it was and what the idleness consisted of.
- **Detaching no longer promises work that is not there.** "This run keeps working with this
  window closed" was never checked against what the process would actually still owe once
  the window had gone. With nothing owed, the line now says that instead — conditionally,
  since the click can land while a turn is one call away from submitting the job that would
  keep it alive — and names the trap: a job MIMIR did not submit is never watched.
- **A job array is no longer reported finished while seven of its tasks still run.** An
  array answers `squeue` and `sacct` with a line per task; only the first was read, so an
  array whose first task had completed settled the whole submission and woke its
  conversation on a run that had barely started.
- **A job's output now goes where the job runs.** It was written into MIMIR's own
  submission directory — the one directory in the arrangement that nothing guarantees a
  compute node can write. On a site whose home is not mounted on them, the job ran,
  succeeded, and its output went nowhere; an empty read looked like a job that printed
  nothing. `--chdir` and `--output` now name the same directory, which makes the output
  reachable by implication rather than by luck: a job that could not reach that directory
  could not have started in it. `sbatch_submit` takes `work_dir` for a run whose work lives
  elsewhere — a scratch filesystem, say — and the log follows it, checked for existence and
  writability before the queue wait rather than after it. No fallback is offered on
  purpose: the tempting one is somewhere always writable, which on a cluster means `/tmp`,
  and `/tmp` is the compute node's own disk — a shared directory that is not writable fails
  loudly, a node-local one fails silently. A finished job whose log is nonetheless absent
  says so, and names `work_dir` rather than a setting.
- **A batch script is piped to `sbatch` instead of handed over by path.** Nothing of
  MIMIR's then has to exist on the host running the scheduler, which is the one thing a
  scheduler behind `ssh` cannot promise.
- **An adopted job's output is no longer reported as unreadable.** It has no log of its
  own — nothing of MIMIR's opened that process's output — so reading it now says where the
  output actually goes instead of "Log unreadable", which read as output lost.
- **The test suite no longer writes into your own workspace.** Cases that concluded a turn
  journalled it through the real transcript writer with the state dir unpatched, inventing
  sessions in `~/.mimir/<workspace>/sessions/` that no conversation ever had.

## [1.4.1] — 2026-10-09

### Changed
- **Start-up no longer pays for each tool server in turn.** The twenty MCP servers were
  spawned and handshaken one after the next, and what a handshake waits for is the child
  interpreter importing the MCP SDK — about two thirds of a second, the same two thirds
  in every one of them. That was fourteen seconds between launching MIMIR and being able
  to ask it anything, which is where the wait before a first query came from. The
  processes are now started together and the handshakes awaited at once: the same
  registry connects in a little over a second. Nothing about the result changes — the
  tools are registered in registry order, as before, because that order is the prompt
  prefix the backend caches.

## [1.4.0] — 2026-10-09

### Added
- A **global memory**, beside the per-workspace one, for what belongs to the user rather
  than to one repository: their preferences, and their corrections about how to work.
  Stored under `~/.mimir/global/memory/` (override `MIMIR_GLOBAL_STATE_DIR`), in the same
  human-editable format, and shared by every workspace on the machine — so a correction
  is given once instead of once per project. Both indexes are injected into the prompt,
  the global one first. Every memory tool takes a `scope`, and `memory_add` requires one:
  the model files each fact where it belongs and asks when it could honestly be either,
  rather than a default quietly deciding. The global store refuses at its cap instead of
  aging out its oldest entry — a preference you asked to be kept must not disappear on
  its own — and a fact already stored globally blocks a workspace copy of itself, while
  one project's note never blocks a user preference. `/memory list` shows each entry's
  scope; `/memory clear` still wipes only this workspace, and says so.
- Four skills for the pipeline the acronym names, each grounded in tools that exist
  rather than in a kind of task in the abstract. `derive-model` does the algebra with
  the `symbolic` tool instead of recalling it — truncation error and order from a
  series expansion, a stability limit from a characteristic polynomial, a closed form
  verified in the direction the tool did not go. `debug-numerics` is for the run that
  produces numbers and the numbers are wrong: shrink it until one step is readable, read
  the mode of failure for the suspect it names, bisect by feeding in a solution you know
  exactly, and keep the check that failed before the fix as the evidence it is fixed.
  `parallelize-kernel` guards the two failures that stay quiet — an answer changed by a
  race that still passes a tolerance, and a speedup that was a warm cache — with a
  measured baseline, one axis at a time, a scaling sweep instead of a spot check, and
  Amdahl's ceiling as the test of the measurement rather than of the code.
  `run-on-cluster` starts from the fact that the host answering your probes is not the
  host that will run the job: size the request from the node inventory, because a
  request no node satisfies pends forever instead of failing; carry the build's modules
  into the job, because a batch shell is a fresh one; and submit a proxy's work through
  `proxy_slurm`, never by hand.

### Changed
- A tool-activity row now says **what the call is for** instead of which function ran.
  Its label was derived from the tool's name, so ten reads of ten files read as ten
  copies of "Reading file:" and none of them said why; its icon came from a table keyed
  on tool names that had decayed unnoticed — ten of its twelve keys named tools that no
  longer exist, and `evaluate` and `symbolic` both came out as a wrench. A row is built
  from two facts instead. The server declares its tool's **family of work** — one word,
  `edit`, `bash`, `proxy eval` — and the row shows that word, capitalised, and draws its
  glyph from the same word, so the two cannot disagree; a tool that declares none still
  gets a family derived from its capabilities, so a third-party server renders correctly
  having said nothing. Beside it, the model writes **one sentence about this call**,
  under fifteen words ("fixing the off-by-one bound", "submitting the job on genoa"):
  every tool now takes a `doing` argument the client adds to its schema and the
  dispatcher strips before the call runs, so no server declares it and none receives it.
  Last on the line, the call's **salient argument** — the url it is reaching, the job id
  it is cancelling, the verdict it is recording, the file it is reading. Every one of
  those used to arrive through the server's label template ("Slurm cancel {job_id}",
  "Verdict: {verdict}") and would have left the screen with it; they are read off the
  call's own arguments by name instead, so a new tool needs no entry anywhere, and shown
  unless the description already says it or the panel below carries it in full — an exec
  row's command lives in its IN pane, open or closed, and never on the line as a
  fragment. Too long for the pane, a value is cut with an ellipsis and keeps its whole
  text in its tooltip. A remote path keeps its leading segments — reduced to a basename,
  the GitHub row said
  `ci.yml` for a call on `.github/workflows/ci.yml` — while a workspace path is still
  shortened to its file name. A url shows its host and path without its query, and a
  `user:password@` in one no longer reaches the screen at all: not the row, not the
  tooltip, not the approval card, and not the stored transcript, which carried it
  through the label before this. When the model writes no description, the derived
  label takes that slot rather than leaving the family alone there — four tools answer
  to `Todo`, and a bare `Todo` row gave no way to tell a checklist being written from
  one being read. `plan` and `todo` are two families for that reason as well: a saved
  titled plan and the ordered checklist of steps are different objects, even though one
  server holds both. The label is still the row's tooltip, and the approval card for a
  call now carries the family too, so it shows the same icon as the row — as does the
  dock card for a run that has scrolled out of the thread, which described the same call
  a second way. GitHub gets its own mark, the one drawn icon in
  a set that is otherwise emoji.
- The surviving skills read as one set. `write-tests` and `explore-repo` were written in
  a register of their own — "You are writing tests.", then a flat list of rules — which
  said nothing about when the method applies and buried the part that matters:
  for `write-tests`, that a test which has only ever been green has established nothing.
  Every skill now opens on the failure it exists to prevent, is sectioned, and closes on
  what does not count as done. Their one-line descriptions were titles, and the index is
  the only thing the model sees before deciding to load one, so each now states the
  trigger instead of the subject.

### Fixed
- The enforcement dial read `strict` before anything had told it otherwise, in every
  place that had to show a level without having one: the panel's own initial state, the
  CLI's `/status` header, and the worker asked for a level before an agent exists. The
  resolved default is `light` and has been since the first release, so each of those
  announced a tier the model was not being held to — and the panel's radio sat on
  `strict` until the server's first message corrected it, which is a visible flip on
  every connect. They all fall back to `light` now, which is what `enforcement_level`
  returns when a profile declares nothing.
- A workspace that had ever submitted a Slurm job had a server that could never stop. A
  submission records a job id, an id never stops existing, and the scan that decides
  whether this workspace still has work running had no other evidence to read — so every
  past job counted as a run in flight, the idle TTL was never reached, and the process
  outlived the window, the conversation and the work by days. A poll that finds Slurm has
  let the job go now records that state in the submission's own directory, which is the
  counterpart of a detached shell job's exit-code trap; the scan reads it, and a
  submission nothing can ever settle ages out (`MIMIR_SLURM_STALE_AFTER`, a week by
  default) rather than holding the workspace open for ever. Deleting a conversation
  reports its live work from the same record, where it had been asking about every Slurm
  job that conversation ever ran.
- A watcher put back on a Slurm job polled `slurm_status`, which no server registers —
  the tool is `slurm_job_status`. It read five unreadable answers, gave the run up as
  untrackable, and left nothing behind, so the next scan re-armed it and the job's real
  ending was never reported. A test asserted the wrong name, which is why it held.

### Removed
- `fix-bug`, `refactor-code`, `analyze-only` and `prepare-pr`. Each restated what the
  system prompt already requires — make the minimum change, read before editing,
  validate what you modified, leave unrelated files alone — so each cost a line of
  every query's context to say nothing new, and loading one spent one of the three
  slots a task has on a method the model was already following. A skill earns its line
  by carrying a method the base instructions do not. Restore one as a workspace skill
  under `.mimir/skills/<name>/SKILL.md` if your own practice wants it.
- No bundled skill now sets `disable-model-invocation: true` — `prepare-pr` was the
  only one. The field is still honoured for workspace skills, and its test now declares
  one rather than leaning on a shipped skill to carry the flag.

## [1.3.1] — 2026-10-08

### Changed
- Detaching is now asked for and taken back one conversation at a time. The claim was
  a single flag for the workspace, so detaching a second conversation at `auto`
  brought the first one back under the `auto_all` of the other, and taking the claim
  back for one made every other conversation's run mortal without anyone asking for
  that. Each conversation now records its own level, and taking one back leaves the
  others running. What stays indivisible is the process: one server serves a workspace
  by construction, and the redirect that makes it survivable belongs to the process
  rather than to a conversation — so it lives for as long as any conversation claims
  it, and becomes mortal again when the last claim goes.
- A server nobody asked to keep no longer outlives the window by accident. A server
  existed in one of three states, and the third was nobody's intention: one a window
  had merely attached to, not its to kill, still writing to a pipe whose reader had
  gone — working on, unobserved, with nothing claiming it. It now stops once its last
  client has been gone for `MIMIR_DETACH_GRACE`, whoever started it, whatever it is in
  the middle of: the panel asks before the window goes, and "keep them going" is what
  claims it. The decision is the server's own, because an extension host that is dying
  has no time to end a process it does not own. A background run is not killed with
  it — it has its own process session and an exit code trap, so what ends is the
  watching, and the next agent built for its conversation picks it up again.
- The disconnect dialog is back to one sentence. It briefly described two outcomes
  depending on whether the window had started the server; with an unclaimed server
  stopping either way that distinction answers nothing, and the sentence it was
  guarding against is now simply true.
- Revising the task checklist mid-work no longer costs the progress already on it.
  Only one shape of change existed for the list's contents — resend the whole thing —
  and it opened every step unticked, so a plan corrected at step six came back with
  six finished steps to tick again, one call each, in a run that had just discovered
  it needed a seventh. A step whose wording is carried over word for word now keeps
  its tick, and the one-item update tool, which until now could only tick, takes new
  wording for the step it names: the step that changed is the only one that has to be
  sent. Inserting, dropping and reordering steps follow from the same rule, since
  rewriting the list is no longer destructive. Two identical texts are matched one for
  one, so a duplicate that was still pending stays pending; a reworded step is a
  different step and starts pending, which is the state the model should have to state
  rather than inherit.
- The notice about a run you have rejoined is no longer kept in the conversation. It
  went into the stored transcript like any other card, so it came back on every load:
  a conversation reconnected to twenty times reopened on twenty copies of it, each
  above whatever answer it happened to follow and every one of them describing a past
  attachment as if it were now. It describes the moment, so it is now rendered and not
  stored — and the copies a transcript is already carrying leave with the next one it
  sends.
- Rejoining a run that kept going is announced quietly. The panel has to say what
  level the run is under — a worker rebuilt during the absence would otherwise come up
  on the pool-wide record, and a run silently dropped from `auto_all` to `manual` parks
  at its next sensitive call with nothing said — but saying it as a warning, with a
  badge and a coloured border, read as a problem to deal with at the one moment the
  user is looking for what happened rather than for what to do. It is now a rule across
  the thread, grey and unremarkable, and it names the position the toggle is in rather
  than only what the run has been doing:
  `──── detached — this conversation kept working with no window open, under "auto_all" ────`.
  The line explaining that the switcher above the send button changes it is gone; the
  switcher is on screen.
- Flipping the detach toggle now says which way it went. The button is one glyph in
  both positions, and nothing but a tooltip distinguished "this run survives the window
  closing" from "closing the window ends it" — the toggle's whole point, read off a
  chain emoji. Each press now writes the same quiet rule to the thread, naming the
  consequence rather than the word: the autonomy a detached run may act under (or, at
  `manual`, that it parks at the first call needing an answer), and on taking it back,
  that closing the window stops the run. Transient like the rejoining notice, so no
  reload replays it.

### Fixed
- Unfolding a long plan no longer hides the conversation behind it. The step list
  expanded to whatever height its steps needed, in a bar that does not shrink, so a
  twenty-step plan took the panel and left the transcript nothing — the one thing the
  user opened the plan to read alongside. It now has a ceiling of 40% of the panel, no
  more than 320px, and scrolls within it; the step being worked on is brought into view
  when the list opens and each time it moves on, so the cap never buries it.
- Leaving while a background run is going now asks, instead of walking away in
  silence. The question — keep them going, or disconnect — was put only when a *turn*
  was in flight, and a conversation that launched a two-hour build and answered has no
  turn at all. That is the case detaching exists for, and it was the one case nothing
  asked about: the job was abandoned with no dialog, which from the outside is
  indistinguishable from MIMIR having detached itself without being asked. Each
  conversation's row now carries how many runs it still has going, and the panel reads
  that beside the live turn. The activity rows are also refreshed when a run starts and
  when one ends, so the dot beside a conversation chewing through a job no longer looks
  inert — and no longer claims a run that finished hours ago.
- Detaching now behaves like being there. A run finishing with the window shut got
  its turn, and the chain stopped at that one link: a connection does more when an
  answer lands than write it down — it puts the steering the turn never read to a new
  turn, starts a turn for every run that finished while it was busy, and delivers the
  bulletin it was holding. None of that happened with nobody attached, so "when the
  training finishes, carry on with the next step" answered the training and stopped.
  The server now carries on the same way, so a chain of steps runs through the night.
  What still differs is a choice, not a gap: under `manual` or `auto` a sensitive tool
  parks its card and waits for your return, which is what the autonomy level asked at
  detach time is for.
- A window that closes at the wrong moment no longer leaves the server deaf for the
  rest of its life. Whether to act on a finished run was decided by asking if any
  socket was subscribed — which says a socket exists, not that it will do anything
  with what it is sent. A view that ended without unsubscribing (a window shut during
  the replay of a long detached run raised mid-handshake, which skipped the cleanup)
  therefore stood in for a reader that was gone, and with it went every wake, every
  check-in and every turn written back, silently, until the server was restarted. The
  cleanup now runs on every way out, and the decision no longer guesses: each such
  event is offered, an attached panel has a moment's first refusal, and the server
  acts on whatever nobody claimed.
- An agent is no longer released at the one moment it is needed. A watcher stops
  holding its job the instant it reports it finished, which left the agent eligible
  for the ten-minute idle sweep in the gap before the wake reached it — and a
  conversation waiting on an overnight run has looked idle for hours by then, since
  idleness is counted from the last time the agent was asked for, not from anything
  the run is doing. Being owed a wake, holding unread output, or holding an event
  still to be claimed now count as work in progress like the rest. An agent rebuilt
  for any reason also resumes the context the last one had carried, which previously
  only happened when a panel reopened the conversation.
- A message typed into the last step of a run is answered instead of being left
  tagged "queued". Steering is taken in at a step boundary, and the step that writes
  the final answer has none after it, so a message typed while that answer streamed
  reached the queue once the loop had stopped draining: the run ended, nothing read
  it, and the bubble kept the tag of a turn that was over — in full-context mode the
  history lost the message too. What the loop never read now leaves with the answer
  and is answered by a turn of its own, ahead of any background-job wake, because the
  user is waiting on their own message. The bubble is placed by the same fact: while
  it is still tagged, the turn in flight has not claimed it, so the answer that ends
  that turn comes back **above** it — appended after it, the reply to the previous
  message read as a reply to one the user had not sent yet.
- A watcher whose status op stops answering now gives up instead of waiting for ever.
  Nothing beneath it had a deadline, so a wedged tool server or a scheduler that hung
  froze the watcher in place: the job was never reported, the agent was never released
  and never woken, and the check-ins kept repeating a status frozen at the moment it
  stopped — the quietest way to lose a run, since a watcher that crashes at least says
  so. A probe now has 60 seconds, a slow one counts as unreadable like any other
  unusable answer, and a run whose status cannot be read ends as `unknown` with the
  reason after a few of those. The summary call has the same deadline, where it matters
  more: the run is already over, and better a wake carrying nothing than no wake.
- Tool calls, diffs and answers appear in the chat as they happen again, instead of
  only on the next reconnect. A client's replay watermark — how far it has already
  rendered — was one number per connection, while `seq` is counted per conversation:
  one journal and one writer each. A socket that opened on a long conversation
  therefore raised the gate above every event a *shorter* one would ever produce, so a
  new chat had its tool rows, diff cards and final answers dropped on the way to the
  screen while its streamed text (never journaled, so never stamped) arrived normally.
  The journal still held everything, which is why reconnecting showed the whole run at
  once — and why nothing about the connection looked wrong. The watermark is now kept
  per conversation, like the number it compares.
- "Disconnect anyway" no longer promises something it cannot do. A workspace has one
  server, and a window either started it or attached to the one already running; only
  the first is stopped by closing the window, which the host says plainly in its log.
  The dialog described both cases as the first, so disconnecting from a server this
  window had only attached to left every run going after a choice whose stated outcome
  was ending them — indistinguishable, from the outside, from MIMIR detaching itself
  without being asked. The prompt now says which case it is in, and where
  disconnecting leaves the runs going it offers stopping the server as its own
  choice — including what that costs, since another window of the same workspace may
  be reading it.

## [1.3.0] — 2026-10-07

### Added
- MIMIR can explain and write its own extensions. Asking how to add a skill, a tool
  server, a policy, a post-tool hook, a nudge or a base prompt used to be answered from
  whatever the model remembered of MIMIR — a capability flag that no longer exists, a
  path from an older layout, a plugin signature that was never ours. All of it plausible,
  none of it checkable, and the file written from it fails silently: an extension that
  does not load says nothing at the moment it is written. The new `/mimir-api` skill
  answers from the build that is running instead. Its `mimir_api` tool reads the
  installed package at call time: the capability vocabulary with what each flag drives,
  the drop-in path *this* workspace resolves (env overrides included, reported with the
  value they are set to), the shipped template for the type, and what the workspace
  already has — which skills and packs are present, which server namespaces are taken.
  Nothing it answers is a prose copy, which is the point: the flag table in the docs had
  already drifted three flags behind the vocabulary it claimed to list.
- A skill can now be loaded in the middle of the work, by the model, when what it has
  read tells it which method the task needs. Before, a skill could only enter the prompt
  once — before the first step, chosen either by `/<name>` or by a classifier model call
  that read the query and the last few turns. That decision is made at the one moment
  nothing is known yet: at step 14, having just found that the slow request is a proxy
  problem, the agent could not go and get `proxy-optimize`. Now the system prompt carries
  the *index* — each skill's name and the one line saying when it applies — and
  `load_skill(<name>)` reads the body on demand. The split is what makes it affordable:
  the eight shipped skills are 22 KB together and the largest is 13 KB, so carrying every
  body would have spent thousands of tokens per query to apply, at most, one of them.
  At most three per task, never the same one twice.
- `disable-model-invocation` in a `SKILL.md`'s front-matter now does what it says. Eight
  shipped skills declared it and the parser dropped it, so `prepare-pr` — which declares
  `true` — was reachable by the classifier against its own file. It now keeps a skill for
  the user's `/<name>` and refuses the model's own pull.

### Changed
- A skill the model loads stays where it lands, as the tool result, pinned against
  eviction — not folded into the system message. Rewriting the system message mid-query
  voids the prompt prefix for every remaining step, and a pull happens at step 14 as
  readily as at step 1. An explicit `/<name>` is still folded in: the user decided before
  the first step, so the prefix is paid for once and binds the whole query.
- Switching a skill off in the toggle panel now hides it from `/<name>` **and** from what
  the model can load. A skill its own file reserves for the user reads as `(/name only)`
  on its row.

### Removed
- The implicit skill classifier, and with it one full model round-trip per query. The
  model is given the index and chooses for itself, at the step where the choice can
  actually be made. `/<name>` is unchanged.

### Fixed
- A background run that ends while no window is open now gets its turn there and
  then, instead of waiting for someone to come back and ask. Recording what the
  run reported already worked; starting the turn it asks for needed a panel,
  because the routing lived in the socket. So a job that finished three minutes
  after the last answer, with the window shut, was written down and never handed
  to the conversation waiting on it — and the run sat untouched until morning.
  The server now takes the wake in itself: it appends it to the conversation,
  queues the turn on that conversation's own agent, and writes the answer back,
  with no connection involved at any point. A run detached under `auto` or
  `auto_all` can therefore carry its work through the night, which is what
  detaching it was for. The hourly check-ins behave the same way.
- A wake is no longer lost when nothing is there to read it. A finished run was
  marked as reported the moment its event was queued, so a wake that reached an
  empty process was filed as delivered: every later scan skipped it, and
  reconnecting said nothing about a job that had finished hours earlier. The
  marker now records delivery — it is written where the wake enters a turn — so
  a run nothing took in is announced again on the next scan, and reopening the
  panel catches up on what happened while it was shut.
- A detached server no longer stops itself while it owes a conversation a turn.
  A finished run whose wake nothing has taken in counts as work in progress, the
  same as one still going.
## [1.2.0] — 2026-10-06

### Added
- A run keeps working when the window closes. The control is at the right-hand
  end of the toolbar that carries the mode and the settings; pressing it leaves
  the server running without this window, and reopening the workspace comes
  back to it. The autonomy it runs under while unattended is whatever the
  approval switcher above the send button already says, so there is one place
  to answer that question rather than two that can disagree — and the button's
  tooltip spells out the consequence, because at `manual` a detached run parks
  at its first sensitive call and does almost nothing overnight. Detaching does
  not disconnect: the socket stays open, the turn goes on in front of you, and
  pressing the control again gives the server back to the window.
- Coming back brings the conversation with it. The history is replayed from the
  session's journal — tool rows, diffs, and what the agent said between its
  tools — the cards a turn is parked on are put back, the level it was left
  running under is restored, and a turn still in flight carries on with a stop
  button that stops something. Reasoning is the one thing a replay does not
  keep: the deltas are hundreds per turn and are deliberately not recorded.
- Background runs that finish while nobody is attached wake their conversation
  without being asked. A run survives anything — its own process session, a
  trap that records the exit code — but the watcher that promised to report it
  does not, and re-making that promise previously needed a turn in which
  somebody asked where the job had got to.
- Disconnecting while conversations are still working asks first, naming them:
  keep them going, disconnect anyway, or neither. Dismissing the question is
  "neither", so pressing Escape cannot end a two-hour build.
- `MIMIR: Stop Detached Server` ends a server this window no longer owns. It
  signals rather than asks over the socket, because the window that wants it
  stopped may not be connected to it, and it sends `SIGTERM` — the path that
  closes each agent's MCP servers, where a `SIGKILL` would leave them behind.
- A detached server stops itself once nothing needs it: no client attached,
  every conversation having delivered a final answer, and no background run
  still going. "Not busy" is not "has finished", so the criterion is the
  answer rather than the silence. `MIMIR_SERVER_IDLE_TTL` sets the wait.
- `/diag` reports what the event chain has done — whether the pump is running
  and how much it has moved, the journal's position, each subscription's
  watermark and what it filtered, and every worker's queue. A chat that has
  gone quiet has several causes that look identical from a chat window, and
  this is what separates them.
- One server per workspace, enforced with a lock taken before anything binds. A
  second would share the sessions directory, so both would write the same
  journal and derive their sequence numbers from it — and a client attached to
  one would see nothing of the turn running in the other. A window that would
  have started one attaches to the server that already serves the workspace.
- A card nobody can answer is set aside instead of waited on for ever. The
  criterion is whether a client is *attached*, not how long the wait has been,
  so a card with somebody there still waits indefinitely — and
  `MIMIR_DETACH_GRACE` keeps a window reload from parking a question the user
  is about to answer. Answering it later resumes the turn rather than
  restarting it.

### Fixed
- Deleting a conversation that has nothing running takes one click. The
  deletion asked about work in progress based on a reading of the session's job
  directory that counted any file in it as a run still going.
- A refused deletion says so. The warning went out on the transcript's
  transient channel, which the panel drops as tool chatter, so the first click
  did nothing visible and the second deleted — the warning the refusal exists
  to give, not given.

## [1.1.2] — 2026-10-02

### Fixed
- The shared-release mode was dead for every user who had not set
  `mimir.releaseHome` by hand — which is all of them. The setting declares `""`
  as its default, so VS Code returns `""` (not *unset*) for it, and the
  resolution used `??`, which keeps an empty string as a value: the deployment's
  `site.json` was never consulted, `releaseRoot()` was always empty, and the
  interpreter fell through to `python3` from the extension host's PATH — on a
  Remote-SSH login shell, whatever python the user's profile puts there. The
  same dead root also disabled the extension's self-update, so no release ever
  reached an installed extension and reloading the window changed nothing.
  Empty and unset are now the same thing — both fall back to `site.json` — and
  an explicit setting still wins. Disabling the mode remains possible by
  pointing the setting at a path without a `current` release.
- The setting precedence lives in `resolveReleaseRoot` (release.ts), a plain
  function with regression tests — the bug sat in vscode glue that no test
  exercised, and the shipped bundle validated only against a mock whose
  `get()` returned *undefined* for an untouched setting, where the real one
  returns the declared default.

## [1.1.1] — 2026-10-02

### Fixed
- The server is started without `PYTHONHOME` and `PYTHONPATH`, in the extension
  and the CLI wrapper alike. Both travel with the user's login shell — module
  systems and setup snippets export them — and each bends the interpreter onto
  a python it was never meant to run: `PYTHONHOME` overrides the venv's own
  home, so the shared interpreter loads another installation's stdlib and
  site-packages (or refuses to start), and `PYTHONPATH` puts that
  installation's packages ahead of the venv's. On a cluster login the result
  reads as "MIMIR launched my python instead of its own", although the right
  binary was executed. Both are now dropped for the processes MIMIR starts and
  nothing else: the user's shell keeps everything it had, and commands the
  agent runs were already executing under a rebuilt minimal environment of
  their own, so nothing they do loses the variables either.
- The server says which interpreter it runs on at startup —
  `Python: <executable> (prefix <prefix>)`, on the output channel the connect
  already logs to. The binary that was *launched* was always visible there;
  these two variables made the process say otherwise at runtime, and the new
  line tells them apart from inside the process, where it cannot be mistaken.

## [1.1.0] — 2026-10-02

### Added
- How far a sub-agent may go is now the user's setting, not the model's choice:
  **explore** (read only, the default) or **parallel**. At *parallel* a sub-agent
  may also edit and run commands — always in a copy of the repository, on its own
  branch, so several of them can work at once without touching each other's
  files. It hands back a branch and a diff; nothing is merged for you. The copy
  is kept when it finishes — it holds the build the work just paid for — and the
  panel says where. The last three copies of a session are kept; older ones go
  when the next sub-agent needs the room, and copies left by a conversation you
  deleted go with them. Nothing is ever removed before what it holds is committed,
  so a sub-agent that stopped half-way leaves its work on its branch. A sub-agent
  that changed nothing leaves no branch behind. Set it with `/subagents`, or in
  the new panel.
- A **scientific-computing panel** in the extension: the sub-agent setting and
  what each one is doing, the optimisation in progress, the machine MIMIR
  detected, and the runs still going outside the current turn. Each section is
  filled by the server that owns those facts, so an extension server can add its
  own.
- A sub-agent's **approvals and questions now reach you**, on the usual card.
  They are queued — one at a time — and each says which sub-agent is asking.
- A button with a badge shows how many sub-agents are working; opening one shows
  what it is doing, step by step, including a detached one.
- The main agent works as the lead engineer: it takes the heaviest part itself,
  reports progress as the work proceeds, and brings you what is yours to decide.
- The main agent chooses the tools of each sub-agent, out of what it can use
  itself. A sub-agent given a writing or executing tool works; given none, it
  explores read-only. Planning, delegation, asking the user, writing memory and
  cluster submissions stay with the main agent.
- Each sub-agent keeps its own todo list and its own scratchpad, in a session of
  its own stored under the session that spawned it. Several sub-agents can
  therefore work in parallel, one per line of work, without colliding.
- A sub-agent can be started in the background: the main agent gets a handle
  right away, keeps working, and is woken with the answer when the sub-agent
  finishes — the same behaviour as a command sent to the background. The wake
  leads with the answer, and says where to read the rest when there is more of it
  than a wake can carry.
- The main agent sets how long a sub-agent may run (up to 19 minutes). A
  sub-agent is told its budget and is asked to hand over — what it established,
  what is left, where — before the time runs out, so a long piece of work
  continues instead of restarting.
- A "sub-agents" panel in the extension lists what the current session
  delegated, with each sub-agent's state, tools and checklist. Sub-agents never
  appear in the session list, and they are deleted with their session.
- On an endpoint that serves several models, a sub-agent can run on another one
  than the main agent's. The main model picks, from a table of the served models
  with their size, estimated speed and benchmark scores by category (reasoning,
  coding, agentic work, tools, discovery). The data lives in
  `mimir/client/config/model_catalog.json`, with a source for every number.
- MIMIR optimizes for the compute nodes, not only for the machine it runs on. A
  short Slurm job reads a node's full profile on the node: CPU model, SIMD, the
  `-march` gcc resolves there, caches, GPUs, OS and glibc, toolchains, Python
  environments. The profile is kept until Slurm's description of the node changes.
  `slurm_node_profile` says which of these differ from the login node. MIMIR tells
  apart three places it can run: no scheduler, a login node, or inside an allocation
  on the node itself, where no probe is needed.
- Batch jobs can aim at one kind of node. `sbatch_submit` and `proxy_slurm` take
  `constraint`, `nodelist`, `ntasks` and `exclusive`. A proxy optimization run on
  Slurm is exclusive by default, and picks a Python that starts on the node.
- An optimization session is pinned to the machine its baseline ran on. A timing
  taken on another kind of machine is reported as `incomparable` and moves neither
  the best nor the stall count.
- A background run now reports in while it runs: 30 s, 2 min, 10 min and 30 min
  after the first one of a conversation was launched, then once an hour for as long
  as it lasts. MIMIR answers a check-in in one line when there is nothing to say, and
  says what it is doing about it when there is — so a two-hour build that went wrong
  in its third minute is found out in its fourth rather than its hundred-and-twentieth,
  and an overnight run is still answered for at hour six. The gaps widen because the
  cost of having been wrong for that long widens too; the hourly floor is there because
  a schedule that simply ran out would go quiet exactly where the stakes are highest.
  One schedule per conversation, not per job, so jobs launched together report
  together; the bulletins cost no polling of their own, being built from what the
  watcher already saw.
  - It never interrupts. While the conversation is busy or waiting on a card, the
    bulletin is held and the next one replaces it, so a long turn ends with one
    current status line instead of a backlog of stale ones — and the answer the user
    asked for is never derailed into a report about a job. A bulletin whose runs have
    since finished is dropped: their own wakes say more.
- Asking where a run is at puts a watcher back on it. Watchers live on the agent that
  made them and do not survive it being restarted — which reloading the editor window
  is enough to cause — while the run itself carries on, indifferent. The status ops
  now answer with the tracking handle as well as the state, so one question restores
  the tracking of every run still going; opening a conversation whose runs nothing is
  watching says so in a line, and leaves the asking to you.
- Conversations run at the same time, one agent each. Leaving a conversation now
  leaves its turn running instead of cancelling it (or deferring it when it was
  parked on a question), and its output goes to its own transcript, so coming back
  shows the whole turn rather than only the answer that ended it. A card says which
  conversation is asking, and an answer carries that back. `MIMIR_MAX_LIVE_SESSIONS`
  (3) caps how many agents are alive — the constraint is processes, some nineteen MCP
  servers each — and past the cap a turn waits for a slot and is told its place in
  line. An agent is built on its conversation's first query, not when the session is
  opened, and released with its servers once idle for `MIMIR_SESSION_IDLE_TTL` (600 s)
  — never one that is busy, parked on a card, watching a background job, or on screen.
- Each conversation's server state is its own. Background-job and Slurm-job
  directories are filed per session under the state dir, so `bash_job(op='list')`
  shows this conversation's jobs rather than every conversation's, and nothing is
  written to `~/.cache` any more.
- Slurm jobs can carry a `--comment`. `proxy_slurm` (ops `run`, `suite`, `eval`),
  `sbatch_submit` and `salloc_submit` take `comment`: free text Slurm stores with
  the job and `sacct -j <id> -o Comment` reads back, so a queue full of MIMIR jobs
  says what each one was for. One suite comment labels every job of the suite, and
  a split build/run eval puts the same text on both jobs. Control characters are
  refused — a newline in a value that lands in a `#SBATCH` line would append
  directives of its own.
- `mimir.maxModelLen` sets the context window (tokens) for a vLLM or Ray Serve
  endpoint that does not report `max_model_len`, so the client no longer stays on
  its static 200K default. `0` (the default) leaves the reported window in charge.
  It forwards to `MIMIR_VLLM_MAX_MODEL_LEN` and `MIMIR_RAY_MAX_MODEL_LEN`.
- MIMIR can cancel a Slurm job. `slurm_cancel` takes one job ID of yours, pending
  or running, and asks your approval first. `scancel` stays refused in the shell,
  where `scancel -u` would cancel far more than one card shows.
- `mimir.vllmTokenize` (`MIMIR_VLLM_TOKENIZE=0`) stops every call to `/tokenize`,
  sub-agents included. A router that does not serve it, or answers it slowly, then
  costs nothing: a timeout used to be retried on every count, up to 5 s each.
- A GitHub file is read in pages. `github_get_file` takes a line range, returns at
  most 400 lines a call, and says where to resume — so the first look at a long
  source file costs a quarter of what the whole file did, and a file too large to
  inline is read through its raw URL instead of being refused outright.
- A fetch can now ask for part of a page instead of all of it. `contains=` returns
  the regions that answer it — a word matching a heading gives you that whole
  section, otherwise you get windows around the occurrences, each saying where it
  sits. `offset=` resumes a long document where the last reply stopped. Headings
  survive extraction as Markdown, so a page reads as named regions rather than one
  wall of prose. Measured across twelve sites: a 20 500-token article answers a
  targeted question in 127 tokens, a 33 700-token spec in 283.
- One install now runs on every node of a mixed cluster. `install.sh` fetches a
  portable Python 3.10 through uv, which needs only glibc 2.17 and brings its own
  OpenSSL and libcrypt. A Python compiled on a RHEL 9 node stopped on every RHEL 8
  node with `libcrypt.so.2: cannot open shared object file`. The venv is now named
  after the platform (`.venv-linux-x86_64`). A launcher, `~/.mimir/bin/python`,
  starts the venv built for the machine it runs on, so a shared home directory can
  serve several kinds of machines. `PYTHON=...` still selects your own interpreter.
  An existing install keeps working until you run `install.sh` again.

### Changed
- A finished background job's record now reads as one field per line instead of a
  single line of JSON: the key and the state the wake already named are not repeated,
  and each value is clipped on its own, so an 800-character command built out of
  absolute paths no longer fills the whole message.
- The context window the server reports now wins over the `MIMIR_VLLM_MAX_MODEL_LEN`
  / `MIMIR_RAY_MAX_MODEL_LEN` override. Those variables are the fallback for an
  endpoint that reports no `max_model_len`, not a value that supersedes one that
  does — so pinning stock `vllm` (e.g. 32768) is no longer overridden by a stale
  escape-hatch value.

### Fixed
- On a host whose locale is not English, `platform_probe` reported no CPU model and
  no SIMD at all: `lscpu` translates its field names. Probes now run in the C locale.
- `srun` from a login node started a job without the approval and the validation
  hold that `sbatch` gets. It now gets both. Inside an allocation it is unchanged.
- A finished background job no longer wakes the wrong conversation, or none at all.
  Where the job's own conversation was not the one on screen, the wake was submitted
  to the agent of whichever conversation *was* — running the turn behind that one's
  work, or, where it had no agent yet, onto a queue no loop reads, which lost the run
  silently. It is now resolved through the pool by the session that launched the job,
  the way the steer path already was.
- A wake survives the ways its delivery can fail. The flush took wakes off the pending
  map before it could know whether the turn would start, so a session deleted under
  it, a store that would not write, or an agent released out from under it each turned
  a finished run into one reported to nobody. All three now put the wake back.
- Reconnecting no longer throws away a job that finished while nothing was connected.
  The purge of a previous connection's debris emptied every idle agent's queue, and a
  completion wake sits on exactly such a queue — idle being what a conversation
  waiting for a build looks like. Jobs events are kept and put back, the rest is
  counted in the log. For the same reason the drain loop now handles one before it
  sends it: the event has already left the queue, and a socket dying on the send took
  the wake with it.
- A background watcher that dies on an exception says so, instead of surfacing hours
  later as "Task exception was never retrieved" with no sign of the run it was
  holding. A watcher's start and the wake it emits are logged too — the mechanism was
  silent end to end, and the only way to audit it was to notice a job with an exit
  code on disk and no `job_wake` in the transcript.
- A finished job's summary is parsed the way every other tool result is, so an
  annotation appended after its JSON no longer empties the wake into "it recorded no
  result of its own".
- Reopening a conversation no longer costs it history. The pre-query budget check ran
  before the agent existed, so it read the context mode off a conversation that had
  none and sized the window at compact's 32k: a resumed session showed the bar
  over-full and its first query compacted and front-trimmed a history that fit the real
  window perfectly well. The check now runs once the agent is up, and the mode is saved
  with the session so a resume has its own window to measure against before then.
- The context bar is exact as soon as the agent is up after a restart, rather than only
  once the first answer lands. The server-measured prompt overhead and the history's
  chars-per-token are kept in `<state>/token_calibration.json` and read back on the next
  run — the overhead under a fingerprint of the whole fixed part (model, mode, system
  prompt, advertised tools), so enabling a server or switching mode is a cache miss
  rather than a stale figure. The bar used to come back on a default heuristic and a
  ceiling estimate, then shift on its own once the first reply re-measured it — and with
  no `/tokenize` endpoint there is no other way back to an exact number.
- The context bar no longer claims an overflow it cannot have measured. Before a
  conversation has an agent, the system prompt and tools — tens of thousands of tokens —
  are not in the figure at all, so it now reads as a floor (`≥`, neutral colour) and
  says so, instead of drawing a red overflow from a number it knows to be incomplete.
- A command run by a tool can no longer read the server's stdin, which is that
  server's MCP protocol pipe. `ssh` without `-n` drains stdin, and `cat`/`head`
  consume it, so such a command ate the client's own JSON-RPC traffic: a request
  swallowed whole was never answered (a background-job watcher polling `bash_job`
  while an `ssh` ran, waiting for ever), and a partial steal desynchronised the
  framing until every later call on that session hung or failed with
  `ClosedResourceError` — while the server itself looked healthy. Every spawn now
  reads from `/dev/null`, so a command that reads stdin sees EOF.
- Releasing a conversation's agent now closes its MCP servers. The close ran in a
  task of its own, and `stdio_client` anchors its anyio cancel scope to the task that
  entered it, so the exit stack was left half-unwound — streams closed, subprocess
  alive: each release stranded some nineteen interpreters, and a turn still running on
  that agent failed its next tool call with `ClosedResourceError`.
- Stopping the server now closes every agent's MCP servers. Each is spawned in its own
  process group and survives this process dying, so a stop used to leave up to
  3 × ~19 orphaned interpreters behind — the ordinary path, since the VS Code
  extension kills and respawns the server on every connect.
- Deleting a conversation whose turn is still running now says so instead of cutting
  it short silently; asking a second time goes through. A turn parked on a card counts
  as work waiting to continue, not as work that has stopped.
- A tool call that fails on a dead MCP transport is no longer told to retry. Nothing
  reconnects an MCP server, so every later call to any of its tools fails the same
  way; the error now names the server that died and the other tools it took down, and
  says to report what is unfinished rather than spend the turn retrying.
- A slot freed by a turn ending is admitted at once rather than at the next sweep, so a
  conversation told it was next in line no longer waits out up to thirty seconds more.
- A Slurm job submitted through `proxy_slurm` now wakes MIMIR when it finishes.
  `sbatch` returns while the job is still queued, so the answer never carried the
  run's result — but only `op='eval'` with `background=True` handed over a job
  handle, and every other submission was left with nothing watching it: the model
  was told to monitor the job by hand, ended its turn because there was nothing
  else to do, and was never resumed when the job landed. `op='run'` and `op='eval'`
  now always return one. (`op='suite'` submits many jobs at once and still needs
  `proxy_get(op='report', ...)` afterwards.) `proxy_runs(op='status', run_id=...)`
  is the new single-run state op the watcher polls.
- Two proxy runs started in the same second no longer share one run directory. The
  directory tag is second-resolution and was reused, so the two runs overwrote each
  other's log, metrics and state, and answered to one job key — which left the
  second run unwatched and its finish unreported.
- The run timer of a proxy evaluation starts at zero on every run. A second run of
  the same proxy used to continue from the first run's card, which went on counting
  from the earlier start.
- The context bar splits a prompt the way the server does. Without `/tokenize`,
  the history was counted at a fixed 4 characters per token, and the error landed in
  the fixed overhead: on one DeepSeek session the bar showed ~48k of system prompt
  and tools where the server charged 36k. The history's ratio is now measured from
  the `prompt_tokens` the server reports, with no extra request.
- Every tool parameter was sent twice on every call: once in the schema, and again
  in the description, which still carried the docstring's `Args:` block. It now
  leaves the description once the schema carries it word for word — a fifth of the
  tools schema, 31k tokens down to 25k with every server on.
- A single step can no longer overrun the context window. Tool results are now
  bounded before they enter the history — per result, and per step together — so
  several calls returning at once cannot do what four fetches did to one session:
  take a 200k window to 215k with nothing given the chance to object. Small results
  are never cut to pay for large ones. This covers every tool, including servers
  MIMIR does not ship.
- A failed web request no longer costs more than a successful one. The error
  branches returned up to 512 KB of the error body raw, with no extraction and no
  ceiling: one paper host answering 403 cost 131 164 tokens for a request that
  returned nothing.
- A page whose text cannot be extracted — a script shell, or a body that never
  arrived behind 700 KB of inline CSS — now comes back as its own metadata and
  embedded data rather than as markup. One thesis record page went from 34 479
  tokens of CSS to about 1 400 tokens carrying its title, jury, keywords and full
  abstract.
- Guidance written for the model actually reaches it now. `hint` is a reserved key
  that is stripped from success payloads, so several tools' "fetch a more specific
  URL" and "call again with confirm=True" lines had never once been delivered.
- After a `/model` switch, sub-agents run on the new model. They kept the model
  the session started with.
- Behind an OpenAI-compatible router that does not serve vLLM's `/tokenize`,
  each turn no longer waits tens of seconds before the model is asked. The
  refusal is remembered per endpoint instead of retried for every message.
- A build launched just as another background job finished keeps its row and
  its progress bar. The finished job was handed to the running turn, but the
  panel was told a new turn had begun and cleared that turn's rows.

## [1.0.0] — 2026-09-18

First versioned release. Everything since the initial public release (0.1.0) is
in it. The main points:

### Agent
- Three modes: **agent**, **plan** (read-only, ends in a plan you approve), and
  **ask** (read-only questions). The mode applies from the next step, even mid-turn.
- Three approval modes: **manual**, **auto**, **all**. One approval card per call.
  A refusal is read as an instruction, not an error to retry.
- A verification ledger under each answer: what was checked, what was not.
- Sub-agents, which run in the user's approval mode.
- No step ceiling on a run.
- Builds go through the tool that owns them, and only as far as the change needs.

### Backends
- vLLM, Ray Serve, Ollama and the Anthropic API.
- The model list is read from the endpoint. Nothing to maintain.

### Long runs
- Any blocking tool can be moved to the background. A background job wakes the
  session that launched it when it ends.
- A run reports its phase, and a progress bar when the tool counts its own progress.
- A turn outlives its connection. Its work comes back when the panel reconnects.

### VS Code extension
- Connect form: backend, address, model. **Remember this address** reconnects the
  next window on its own. A connection error is explained in plain words.
- File names in tool rows open the file on the lines that were read or edited.
- A card in the corner for a run whose row scrolled away.
- `↑` recalls a sent message.
- Default Claude models updated to the current family.

### Install
- `install.sh` clones, installs and records the Python interpreter the extension uses.
- Each VS Code window starts its own server on a free port.

### Removed
- The fine-tuning server. The proxy server already covers its runs.
- The "keep going?" card, with the step ceiling it served.

## [0.1.0] — 2026-07-31

Initial public release.

[Unreleased]: https://github.com/MIMIR-LLM4CSE/MIMIR/commits/main
