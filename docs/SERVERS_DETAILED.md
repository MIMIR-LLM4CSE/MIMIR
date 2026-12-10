# MIMIR Servers Reference

> **MIMIR docs** — [Overview](../README.md) · [Architecture](ARCHITECTURE.md) · [Setup](SETUP.md) · [Policy](POLICY.md) · [Client internals](CLIENT_DETAILED.md) · [Servers](SERVERS_DETAILED.md) · [Extension](EXTENSION_DETAILED.md) · [Plugins](PLUGINS_DETAILED.md)

The authoritative per-server tool catalog — every server under `mimir/servers/` and the
tools it exposes via `@mcp.tool()`. For a one-line summary of each server, see the
[Registered Servers table in the README](../README.md#registered-servers).

Servers are organized into domain-based subdirectories:

| Directory | Purpose | Servers |
|---|---|---|
| `mimir/shared/` (beside `servers/`) | What two domains or more use, and the contract with the client ([ARCHITECTURE.md](ARCHITECTURE.md#what-the-client-and-the-servers-share)) | `paths/` (`work_root.py`, `state.py`, `extensions.py`, `approved_roots.py`, `trusted_read_roots.py`, `protected.py`, `moved.py`), `cluster/` (`site.py`, `commands.py`, `submit.py`, `script.py`, `schedulers.py`, `cpu_facts.py`, `module_env.py`, `shared_roots.py`, `node_runtime.py`), `shell/` (how a command line is read), `responses.py`, `capabilities.py`, `embed.py`, `tls.py`, `locks.py`, `checklist.py`, `jobs.py`, `run_channel.py`, `build_progress.py`, `shell_activity.py`, `atomic.py`, `diff_text.py`, `clock.py`, `processes.py`, `launcher.py`, `skill_file.py` |
| `workspace/` | File & code interaction | `server_bash`, `server_files`, `server_search`, `server_code_intel` |
| `utilities/` | Stateless data helpers | `server_math`, `server_strings`, `server_datetime`, `server_symbolic_math` |
| `agent_state/` | Agent memory, planning, delegation & self-knowledge | `server_memory`, `server_todo`, `server_spawn_agent`, `server_mimir_api` |
| `interaction/` | Asking the user structured questions | `server_interaction` |
| `external/` | Network & remote APIs | `server_github`, `server_web`, `server_system` |
| `hpc/` | HPC & platform profiling | `server_hpc`, `server_platform`, `server_env` |
| `proxy/` | Scientific proxy optimization | `server_proxy` (9 tools, 8 op-dispatched: registry, refs, runs, suites, eval loop, cluster, R&D requests, merge; and `proxy_judge`; 2 states, `mimir://optimisation` and `mimir://optimisation.steps`; 5 prompts, the map's asks) |

The servers are a package, `mimir.servers`, and import `shared` and their siblings
by package (`from ..shared.responses import ok`). The client starts a bundled server
as `python servers/_launch.py mimir.servers.<domain>.<server>`
(`shared/launcher.launch_argv`); so do the helpers that run as their own process —
the proxy runner and job worker, a node's platform profile. The launcher runs the
module in its package and keeps the current directory, the user's workspace, off
`sys.path`, so no file of the project can shadow a module a server imports. A proxy
batch job runs the launcher of a copy instead (`launch_argv(..., parent=)`):
`shared/cluster/node_runtime.stage` copies the `mimir` package, the extension and the
tests left out, into `<proxy store>/.mimir-runtime/<fingerprint>/`, once per content
of the package (paths, sizes, modification times), by an atomic rename; a copy unused
for 14 days goes. The nodes need not see the installation, which a site's application
area often is not, and a queued job runs the code it was submitted with. A server
of the user's own (`.mimir/servers/`) is still started by its path.

**Which Python a job runs on the node.** The copy runs under an interpreter found on the
node itself, from what the job needs (`shared/cluster/script.node_python_lines`): Python
3.10 or later, importing the modules the proxy's job uses beyond the standard library
(`proxy/_lib/node_python.requirements`: numpy when the output is a field, `npz` or
`raw_float64`, which the run is compared and checked finite on; and the registration's
`python_requires`). The job first runs the registration's `node_setup` lines, then tries,
each candidate tested for the version and every import: the registration's
`python_executable`, the session's; the answer cached for this kind of node and these
needs (`<store>/.mimir-runtime/interpreters/<os>-<arch>-<hash>.env`, kept when old copies
are pruned); MIMIR's launcher, its `.venv-<os>-<arch>`, the server's interpreter; the
`python3.X` and `python3` on the job's `PATH`; then the site's environment modules named
for a Python (`module -t avail`: python, anaconda, miniconda, miniforge, mambaforge, conda,
intelpython; the newest first, twelve at most), each loaded in a subshell and loaded for
real in the job once one fits. Nothing names a site's paths: what the node has is
discovered there, and what it lacks is declared. The one that fits is said in the log
and written to the cache, so the next job takes it at once. When none fits, the job prints
`[mimir] no Python on this node fits the job (<needs>). Tried:` with each candidate and
what it lacked ("3.9 (needs >= 3.10)", "lacks numpy", "does not load"), and exits 78
(EX_CONFIG); a run's measured command still runs and is timed by the shell before that.
`proxy_get(op='run_status')` and a `proxy_exec` job's status read the report back from the
log (`procs.node_python_wall`): `node_python` with `needs` and `tried`, and a hint naming the
three registration fields.

### What a server's environment holds

A server is started with the client's environment minus every secret, judged by name
(`shared/secret_env`: a `KEY`, `TOKEN`, `SECRET`, `PASSWORD` or `CREDENTIALS` word), plus
the few it needs (`config.servers.SERVER_SECRETS`: GitHub its token, the embedding readers
the endpoint's key, the sub-agent server its model's). A key in the bash server's
environment was a key in every command it ran, through `/proc/$PPID/environ` if not
`env`; proxy runs inherit the proxy server's environment, so they hold none either, and
`sbatch` is run without the embedding key the hpc server keeps, since Slurm exports the
submitting environment into the job and its log. A user's own server gets no secret.

## Tool catalogue

Every `@mcp.tool` the bundled servers expose — 78 tools
across 22 servers, all registered by default. Each server has its own section
below with the arguments and the behaviour.

| Server | Tools |
|---|---|
| `workspace/server_bash.py` | `bash_run`, `bash_job`, `bash_watch`, `bash_job_stop`, `report_verdict` |
| `workspace/server_code_intel.py` | `find_definition`, `find_references`, `symbol_outline`, `hover`, `code_map` |
| `workspace/server_files.py` | `write_file`, `append_file`, `delete_file`, `replace_in_file`, `replace_lines`, `replace_all_in_file` |
| `workspace/server_search.py` | `read_file_lines`, `list_directory`, `tree_summary` |
| `agent_state/server_memory.py` | `memory_add`, `memory_search`, `memory_list_all`, `memory_update`, `memory_delete`, `memory_clear` |
| `agent_state/server_mimir_api.py` | `mimir_api`, `load_skill` |
| `agent_state/server_spawn_agent.py` | `spawn_agent`, `subagent_job` |
| `agent_state/server_todo.py` | `todo_set_plan`, `todo_read_plan`, `todo_list_plans`, `todo_delete_plan`, `todo_write`, `todo_read`, `todo_read_ready`, `todo_update` |
| `interaction/server_interaction.py` | `ask_user_question` |
| `utilities/server_datetime.py` | `date_op` |
| `utilities/server_math.py` | `evaluate` |
| `utilities/server_strings.py` | `string_op` |
| `utilities/server_symbolic_math.py` | `symbolic` |
| `external/server_github.py` | `github_repo_info`, `github_list_branches`, `github_list_issues`, `github_get_file`, `github_search_repositories` |
| `external/server_system.py` | `system` |
| `external/server_web.py` | `http_get`, `http_post`, `parse_json`, `json_extract` |
| `hpc/server_env.py` | `env_pip_install`, `env_pip_uninstall`, `env_create`, `env_delete` |
| `hpc/server_hpc.py` | `cluster_schedulers`, `cluster_partitions`, `cluster_nodes`, `cluster_queue`, `cluster_allocate`, `cluster_job_status`, `cluster_submit`, `cluster_watch`, `cluster_cancel`, `cluster_probe_node`, `cluster_node_profile` |
| `hpc/server_platform.py` | `platform_probe`, `platform_get_profile`, `platform_search`, `platform_catalogue_status` |
| `bench/server_bench.py` | `bench_setup`, `bench_try`, `bench_decide`, `bench_status` |
| `lab/server_lab.py` | `lab_profile`, `lab_map`, `lab_fork`, `lab_merge` |
| `proxy/server_proxy.py` | `proxy_get`, `proxy_eval_status`, `proxy_manage`, `proxy_exec`, `proxy_eval`, `proxy_cluster`, `proxy_judge`, `proxy_request`, `proxy_merge` |

What a tool *may do* is not listed here: capabilities are declared per tool and the
authoritative table is in
[PLUGINS_DETAILED.md](PLUGINS_DETAILED.md#tool-capabilities).

Response contract:
- success payload: `{"status": "ok", ...}`
- error payload: `{"status": "error", "error": "...", "hint"?: "..."}`

### Timeouts that stop the work (`shared/bench/proc_run.py`)

`subprocess.run(..., timeout=…)` kills the process it launched and nothing that process
forked. The bash tool runs `bash -c "<preamble><command>"`, which is compound, so bash
**forks** rather than execs — a kill aimed at bash leaves the fork running (a `find /` that
outlives its timeout by hours). Leaked processes consume the machine, and being invisible to the tool that started them they silently corrupt
every measurement taken afterwards.

`proc_run.run()` is a drop-in for `subprocess.run` (same `CompletedProcess`, same
`TimeoutExpired`) that gives the child its own process group via `start_new_session=True`
and signals the **group** on timeout — SIGTERM, then SIGKILL after a short grace. The
session leadership is the safety property: the child's pgid equals its pid and can never
be the caller's own group, so killing it cannot reach MIMIR. Used where MIMIR runs code
it did not write: `bash_exec.run_blocking` and both proxy execution paths in
`proxy/_lib/execute.py` (a solver may fork MPI ranks; left running past a timeout they
compete with the very next timing the ratchet takes). Fixed-argv callers
(`module avail`, `squeue`, the LSP) are unchanged. With `rusage=True` (output to files,
never pipes), the child is reaped by `os.wait4` in a waiting thread, and the result's
`peak_rss_kb` is its `ru_maxrss`: on Linux the child's and every descendant's it reaped,
so the largest process of the tree, not their sum. The sum is `peak_rss_total_kb`: each
process of the child's session (its pid, since it leads one; MPI ranks `mpirun` starts
carry it) has its own peak (`VmHWM`) read from `/proc` every 0.1 s, and those peaks are
added, over `processes` of them, never below `peak_rss_kb`. Linux carries the spawner's
own peak into a child's `ru_maxrss` across `exec`, so `wait4`'s figure is kept only above
the spawner's `VmHWM`; below it the samples stand, and a process smaller than the runner
that peaks in its last tenth of a second is read low. The proxy's measured runs
use it; a Slurm job gets the same through `proxy/_lib/measure.py`, which the job script
runs the solver under and which writes `returncode`, `wall_time_ms`, `peak_rss_kb`,
`peak_rss_total_kb` and `processes` beside its output (a node with no MIMIR Python falls
back to the shell's timing, without memory). Ranks `srun` starts are Slurm's step
daemons' children, on any node, so `measure.py` also reads Slurm's accounting (`sacct`:
each srun step's AveRSS times its NTasks, summed) and keeps it when larger.

**The harness's measured region.** A harness starts, makes or reads its inputs and checks
the answer; none of that is the code, so a measured run also gives it a FIFO, named in
`MIMIR_REGION` (`shared/bench/region.py`, in `/dev/shm` so a rank on another node finds
nothing and goes on). The harness writes `begin` and `end` lines to it around the call to
the code, with the helpers of `proxy/region/` (`mimir_region.py`, `region/mimir_region.h` for C
and C++, `region/mimir_region.f90` in plain Fortran 2008: `newunit=` numbers are negative, so
whether the channel is open is a flag of its own), and waits for one byte on
`<path>.ack` after each. A GPU's work being asynchronous, each mark first waits for it:
the C/C++ and Python helpers find `libcuda` or `libamdhip64` among the libraries the
process already loaded (`dlopen(RTLD_NOLOAD)`, weak in the header so nothing more is
linked) and synchronise the calling thread's context, then each *active* primary context
(kernels other threads launched; a device never used is not woken); under CUDA the region
is also the profiler's range (`cuProfilerStart`/`Stop`); the Fortran helper does the same
through `!@cuf` (CUDA Fortran) and `!$acc wait` (OpenACC). When the run maps a GPU
runtime, the region samples the GPU memory its processes hold (`device_memory.py`:
`nvidia-smi` per process, `rocm-smi` for the whole device above the opening), giving
`region_peak_device_mb`. On `begin` the server reads each session process's `VmRSS` (the
baseline) and `VmHWM`, hands the latter to the session's sampler so the run's own peak
survives, and restarts the mark (`/proc/<pid>/clear_refs` ← `5`); the clock starts as it
answers. On `end` it reads `VmHWM` again: the region's peak, largest process and summed,
and their growth over the baseline (`extra`, what the code itself allocated). Regions nest
and overlap (every rank may mark): the region is open while any is; regions in turn add
their times. The result's `region` (``Regions.summary``) becomes `region_time_s`,
`regions`, `region_peak_rss_mb`, `region_peak_rss_total_mb` and `region_extra_mb`, all
reserved, and `time_s` is then `region_time_s`, a self-reported one moving to
`time_s_ignored`; with no region nothing changes and `results` says the harness is
counted (`harness_counted`). A batch job's `measure.py` leaves the same in `region.json`.
The sampler also reads, once a second per process, its program (`/proc/<pid>/exe`) and
the runtimes it maps (libpython, libgfortran, libifcore, libgomp, libmpi, libcudart,
libamdhip64, ...): the run's fingerprint, kept beside a case as `processes.json`, from
which its profile chooses its tools.

**No child reads a server's stdin.** Every spawn redirects it from `/dev/null`:
`proc_run.run` by default (a caller that needs to feed one still passes its own), the bash
job launcher every `bash_run` goes through — blocking or detached — and the fixed-argv
callers above. A server's stdin is its MCP protocol pipe: the client's JSON-RPC requests
arrive on it, and a child inherits it unless told otherwise, while plenty of ordinary
commands read stdin — `ssh` without `-n` drains it, `cat` and `head` consume it outright.
What such a command eats is the client's traffic. A whole request swallowed is never
answered, so the call that sent it waits for ever: a background-job watcher polling
`bash_job` while an `ssh` ran is the case that turned this up. Part of a request
desynchronises the framing, and every later call on that session hangs or fails on a dead
transport. Either way the server itself looks healthy, which is why the symptom reads as
MIMIR hanging, or as `ClosedResourceError` out of nowhere. A command that does read stdin
now sees EOF — an answer rather than a wait.

Normalization is handled by `mimir/shared/responses.py`:
- `ok(...)` always preserves `status = ok`
- `err(...)` always preserves `status = error`
- reserved keys (`status`, `error`, `hint`) are protected from payload override
- error messages are whitespace-normalized
- contextual hints may be added automatically when no explicit hint is provided

### Detached runs, one contract (`shared/jobs.py`)

Every server that leaves a run going, and the client that watches it, speak through one
module:

- **the descriptor** a watcher polls: `descriptor(server, kind, job_key, status_op,
  summary_op, cancel_op, run_dir)`, with the two stock shapes `shell_descriptor` (bash; its
  directory rides in the op args, so a sub-agent's job resolves from the parent) and
  `batch_descriptor`. `job_key_of`, `is_rewatchable`. `cancel_op` is the call that stops
  the run, which the scientific panel offers as Cancel: `bash_job_stop` (none for an
  adopted process, whose group is not the server's), `cluster_cancel`, `proxy_exec`
  `op=cancel`, `proxy_eval` `op=stop`. A run without one (a sub-agent) has no button.
- **the payload keys**: `launched(payload)` reads `background_job` (this call started it,
  honoured for a `BACKGROUNDABLE` tool), `handed_over(payload)` reads `background_jobs` (still
  going, from a status answer, an adoption or a sub-agent; no capability needed).
- **the states**: `TERMINAL = {done, crashed, unknown}`; `exit_code_state` (0 done, a signal
  or nothing unknown, else crashed); `record_terminal_state` writes `slurm_state` once.
  A scheduler's own states are read into these words by `shared/cluster_site` (`job_state`,
  through the host's backend in `shared/schedulers`: squeue then sacct for Slurm, bjobs then
  bhist for LSF, arrays by their worst element; `locate_job`), for the HPC server and the
  proxy alike; the client never loads it.
- **the files** a run's directory holds: `EXIT_CODE`, `META`, `SLURM_JOB_ID`, `SLURM_STATE`,
  `WATCHER_FILE`, `REPORTED`, `WAKE_BASELINE`.

### State resources (`shared/state.py`)

What a server publishes for a frontend to show is **data, never a tool**: a resource
`mimir://<name>` of a versioned schema (the resource's meta `schema`, repeated in the
payload), read with parameters as `mimir://<name>/<args>`, where `args` is one URL-encoded
query string (a FastMCP template matches one path segment). `state.publish(mcp, name,
schema, description)` registers both forms and reads the state off the server's loop;
`refresh=1` asks it to read past its caches. The data holds no word for the screen (no
label, no line, no emphasis): how it is shown is the frontend's — the VS Code extension's
`webview/src/views/`, one adapter per schema, a schema it does not know shown by its fields.
The harness reads every state (`client/ui/ws/worker/panel.py: Panel.state`) and passes it
on unread; a message cannot attach one (`resource_context.attachable`), since a state is
for the user and is not context. A state offers what may be done on one of its entities as
`actions`: `{id, tool, args}` is a call the harness runs once the reader confirms it, and
only if the last read offered it exactly (`connection/panel_actions.offered_calls`);
`{id, ask}` is a request to the model, text the server words because it knows the
scheduler and the partition; `{id, prompt, args}` is one the reader completes, an MCP
prompt of the server's (`args` the ones it fixes), asked by the harness only as offered.
A tool that changes a state says so: `state.announces(mcp, *names, when={arg: values})`
wraps it (sync or not, as it was) so that each call that did not fail, of the writing
invocations when `when` names them, sends `notifications/resources/updated` for each
state (`state.changed`, once the call yields; nothing outside a call). No subscription is
asked: a client hears it on the session it called through. The proxy's writing tools
announce `optimisation` and `optimisation.steps` (`proxy_request` the steps only). The frontend words the button and its confirmation from the
`id`. Published so far: `mimir://machine` (`mimir.machine/1`), `mimir://cluster`
(`mimir.cluster/1`), `mimir://architecture`
(`mimir.architecture/1`), `mimir://code_map` (`mimir.code_map/1`), `mimir://optimisation`
(`mimir.optimisation/1`) and `mimir://optimisation.steps` (`mimir.optimisation.steps/1`). A frontend names
the states it draws elsewhere than with the others (`skip`: the whole map is the map
tab's), and those are not read for the drawer.

### Shared embeddings (`shared/embed.py`)

Backend-aware text embedding with a lexical fallback, used by both the memory server
(`server_memory.py`) and the client tool-ranking policy. It dispatches on the same
`LLM_BACKEND` as chat: vLLM (`POST <base>/v1/embeddings`, OpenAI-compatible, via `httpx`)
or Ollama (`ollama.embed`). Config via `MIMIR_EMBED_MODEL` / `MIMIR_EMBED_BASE_URL` /
`MIMIR_EMBED_TIMEOUT` (see [SETUP.md](SETUP.md)). Contract: `embed_texts()` returns
`None` on **any** failure (backend down, no model, timeout) so every caller falls back to
lexical scoring and the hermetic test suite stays green. Also exposes `embed_one`,
`is_available` (memoized probe), `cosine_rank`, `lexical_rank`, and `embed_model_id`. `hpc/vector_cache.py` sits on top of it with the *persistence* half of
the pattern — a `{key: {model, vec}}` JSON cache beside a corpus, vectors backfilled when
missing or embedded under a different model, `semantic_rank()` returning `None` to signal
the caller's fallback. The module catalogue uses it; `server_memory` still carries its own
copy and is the next caller to migrate.

Client-side read cache:
The following tools are cache-eligible within a single query (same `(tool, args)` returns the stored result instead of re-executing):
`read_file_lines`, `tree_summary`, `list_directory` (plus the code-intel nav tools).
Any successful write to a path invalidates cached reads for that path. Each entry is
stamped with the file's `(mtime_ns, size)`, so a write that went around the edit tools
(a `sed -i`, a script, the user's editor) drops the entry instead of being answered from
a copy that is now wrong.

## utilities/server_math.py

Purpose: safe math expression evaluation.

Tools:
- `evaluate` — safely evaluate a math expression string (`+ - * / ** % //` plus a curated
  NumPy function set). Subsumes the former one-shot wrappers (`add`/`subtract`/`multiply`/
  `divide`/`modulo`/`power`/`sqrt`), e.g. `evaluate("2 ** 10")`, `evaluate("sqrt(144)")`.

## utilities/server_symbolic_math.py

Purpose: symbolic mathematics using SymPy (algebraic manipulation, calculus, equation
solving, matrix operations).

Tools:
- `symbolic(op, ...)` — single dispatch tool; set `op` to one of: `simplify`, `expand`,
  `factor`, `differentiate`, `integrate`, `solve_equation`, `compute_limit`,
  `series_expansion`, `create_matrix`, `matrix_determinant`, `solve_system`. Relevant
  args per op: `expression`, `variable`, `point`, `n`, `equation`, `matrix_str`,
  `equations`, `variables`. Pruned from the toolset unless the query mentions symbolic /
  calculus / algebra keywords.

## utilities/server_strings.py

Purpose: text transformation and substring analysis.

Tools:
- `string_op(op, text, ...)` — single dispatch tool; set `op` to one of: `reverse`,
  `uppercase`, `lowercase`, `length`, `strip`, `replace`, `split`, `contains`,
  `count_occurrences`, `starts_with`, `ends_with`, `title_case`. Extra args per op:
  `old`/`new`/`count` (replace), `sep`/`maxsplit` (split), `chars` (strip),
  `substring`/`case_sensitive` (contains/count_occurrences), `prefix`, `suffix`.

## utilities/server_datetime.py

Purpose: date, time, timezone, and calendar utilities.

Tools:
- `date_op(op, ...)` — single dispatch tool; set `op` to one of: `current_datetime`,
  `days_between`, `add_days`, `day_of_week`, `unix_to_date`, `format_date`. Args per op:
  `tz`, `date1`/`date2`, `date_str`, `n`, `timestamp`, `input_fmt`/`output_fmt`.

## agent_state/server_memory.py

Purpose: persistent, timestamped memory — Claude-style, human-editable Markdown.

**Two scopes**, and every write chooses one — there is no default, and a missing `scope`
is an actionable error rather than a guess:

| scope | location | holds |
|---|---|---|
| `workspace` | `<STATE_DIR>/memory/` | what is true of *this project*: its decisions and their reason, its conventions and constraints |
| `global` | `<GLOBAL_STATE_DIR>/memory/` — `~/.mimir/global/memory/` | what is true of the *user* whichever repository they are in: preferences, corrections about how to work |

The layout is identical in both: each memory is its own `<slug>.md` file (frontmatter:
name / description / date / tags + body), indexed by `MEMORY.md` (one scannable line per
memory, loaded into context each session — both indexes are injected, the global one
first). See [state dir](#state-directory) below for how the two tiers resolve.

Three rules follow from the global store's reach, and they are what the scopes buy:

- **Deduplication is asymmetric.** An add is checked against its own scope always, and
  against the global store when its target is the workspace: a fact that holds everywhere
  should block a local copy of itself, while one project's note must never block a user
  preference. (Jaccard word-overlap against every stored memory, not just recent ones.)
- **The global store refuses at its cap; the workspace store prunes.** Aging out a
  project's oldest note is tolerable. Silently deleting the preference the user asked to
  be remembered is not, so a full global store returns an error naming what to update or
  delete instead.
- **Slugs are unique per scope, never across them.** The global store is written by
  workspaces that never see each other, so cross-scope uniqueness is not enforceable.
  Tools taking a name resolve a `(scope, name)` pair; a name living in both scopes is an
  error asking which was meant, rather than a guess at which file to rewrite or delete.

The **writing** tools (`memory_add`, `memory_update`, `memory_delete`, `memory_clear`)
declare `MAIN_ONLY`: the store is shared by every session of the workspace, and what is
worth keeping is decided in front of the user. `memory_search` and `memory_list_all` stay
grantable.

**The files a memory names.** A write records each path its text names that exists then,
with a digest of its content (`refs: [src/solver.py@1a2b3c4d5e, …]` in the frontmatter,
at most ten; `shared/memory_refs.py`). A workspace memory resolves relative paths
against the workspace; a global one, read by every workspace, records absolute paths
only. `memory_search` and `memory_list_all` give each such memory a `drift`
(`{"missing": […], "changed": […]}`), and the prompt's index marks a memory whose file is
gone — only gone, since a changed file is ordinary and marking it would rewrite the prompt
at every edit. `memory_update` records the files afresh, so an update with nothing changed
says the memory was checked against them. A memory with no `refs` reads as before.

**Semantic search**: `memory_search` ranks memories by embedding similarity to the
query (so reworded, synonymous, or other-language queries still match), falling back to
case-insensitive substring matching when no embedding backend is reachable. It spans both
scopes by default, each result tagged with the one it came from; scores stay comparable
because it is one model and one metric, and a backfilled vector is written to its own
scope's cache. Vectors are
cached in a parallel `embeddings.json` **per scope** (`slug → {model, vec}`, kept out of
the human-readable `.md` files; one shared file would be read-modify-written concurrently
by agents in different workspaces, and the atomic write gives replacement, not
lost-update protection): written on add/update, pruned on delete/clear/aging, and
lazily backfilled for pre-existing memories on first search. A model change invalidates
stale vectors (the model id is stored alongside each vector). The embedding backend and
model are configured via the shared `shared/embed.py` helper — see the `MIMIR_EMBED_*`
env vars in [SETUP.md](SETUP.md). The `memory://all` index injection is unchanged.

Tools (`scope` is `"workspace"` or `"global"`; `"all"` where both can be read at once):
- `memory_add(text, scope, …)` — store a fact as its own `.md` file (auto-slug, dedup).
  `scope` is **required**; the result carries the scope and path it wrote to
- `memory_search(query, …, scope="all")` — semantic top-k retrieval (`limit`, `tag`
  filters; per-result `score`, `scope` and `drift`), with substring fallback
- `memory_update(name, …, scope=None)` — edit a memory in place by slug (re-embeds on
  change, records its files afresh). Omit `scope` to resolve the name in whichever store holds it
- `memory_list_all(scope="all")` — every memory, with its `drift` when it records files
- `memory_delete(name, scope=None)` — remove one memory by slug
- `memory_clear(scope="workspace")` — wipe one scope (irreversible). No `"all"`: clearing
  both is two deliberate decisions, since a global wipe reaches every workspace

`/memory list` shows every entry with its scope. `/memory clear` wipes the **workspace**
store only and says so — the global memory is every other workspace's too, so it is not
something a bare command wipes.

## agent_state/server_todo.py

Purpose: live task checklist + named prose plans, letting the model actively manage its
execution plan instead of relying on a static system-prompt injection.

Storage is **per session** under the central state dir
(`<STATE_DIR>/sessions/<sid>/`): the checklist as a Markdown checkbox list
(`todo_list.md`) and named plans as a history under `plans/` (one `<date>-<slug>.md` per
plan, indexed by `PLANS.md`, with a `.active` pointer). Which session is resolved through
`state_paths.active_session_id()`: **`MIMIR_SESSION_ID`** first, stamped into each server's
environment at spawn. One agent owns a server for its whole life, so the session is fixed
and a frozen environment is the right carrier — and it is what makes the answer *correct*
while conversations run turns at the same time. It is also how a sub-agent gets a
checklist of its own. The `<STATE_DIR>/active_session` sidecar remains the fallback for the
ends that genuinely have one session (the CLI, standalone runs, the test suite), where "the
session on screen" is the right answer; a CLI run with no sidecar uses the `todo_list.md`
at the state-dir root.

The **plan** tools declare `MAIN_ONLY` and are never granted to a sub-agent: the plan is
what the user approved, and an axis of it has no standing to rewrite it. The **checklist**
tools are grantable, because a child writes them in its own session.

Tools:
- `todo_set_plan` — write a named plan (approach/rationale) and make it active. Declares two arg-roles so client-side consumers find its arguments without knowing its name: `plan_title` (the plan loop pins it so a revision overwrites in place) and `plan_document` (the prose body). No guard refuses a plan for its wording — see [POLICY.md](POLICY.md#why-there-is-no-plan-shape-guard) for why a verb list is the wrong instrument for a refusal
- `todo_write` — replace the entire checklist with new steps. Takes an optional `depends_on` (one list of prerequisite indices per step), so a plan whose steps are genuinely partially ordered is recorded as the DAG it is instead of being flattened into a line. Replies with `pending` and `checklist`, the whole list as it now stands
- `todo_read` — return the current checklist (index, text, done)
- `todo_read_ready` — split the open steps into `ready` and `blocked` against that DAG (a step is ready once every step it depends on is done)
- `todo_read_plan` — read the active (or a named) prose plan
- `todo_list_plans` — browse the session's plan history
- `todo_delete_plan` — delete one plan from the history
- `todo_update` — mark one item done/undone, or reword it; replies with the item, `pending` and `checklist`. No ordering is enforced here or anywhere else in the server: which step is next is the model's call, and `## Planning & todo` in the system prompt says so — independent steps have no order, a real one is declared through `depends_on`, and the list is rewritten when the work diverges from the plan

Notes:
- `todo_write`, `todo_read` and `todo_update` declare `CHECKLIST_STATE`: their reply
  carries the whole checklist, rendered by `shared/checklist.render_checklist` exactly as
  the system prompt renders it. The system message shows the checklist as the turn started
  and is not rewritten within it (that would void the prompt prefix for every later step),
  so this reply is where the model reads each change; the client pins the latest one.
  The file format, its reading and writing, and the dependency sidecar live in
  `mimir/shared/checklist.py`, shared with the client.
- None of these tools is approval-gated: they manage a markdown checklist and prose
  plans, not source files, so they must stay available without a prompt in agent mode.
- Which of them a read-only mode sees is decided by `toollist.hidden_planning_tools()`:
  **ask** hides both `TASK_PLANNING` writers (`todo_set_plan`, `todo_write`) since a
  question records nothing; **plan** hides only `todo_write` (the `plan_steps` arg-role).
  Both are also rejected at call time by `readonly_guard.filter_readonly_tool_calls`.
  Withdrawing the tool is what lets the prompts drop the matching "do not write a plan /
  a checklist" prohibitions.
- `todo_update` and the read tools are **not** hidden anywhere: the model may consult or
  tick an existing checklist in any mode.
- In plan mode the model is expected to record the prose plan document (`todo_set_plan`)
  before the turn ends — but not before it has read the code: on a repo-touching query
  the client refuses the document tool until the exploration is done (see the plan-mode
  explore phase in `CLIENT_DETAILED.md`), so the plan cannot be a plan *to* explore.
  The ordered steps are recorded only after the user approves the
  plan, at the start of the execution — a checklist written earlier tracks work nobody
  agreed to yet.
- After the plan is recorded and presented, plan mode asks the user to approve it
  (*Accept & start* / *Reject* / *Rework*, plus free-text *Other*). Accept switches to
  agent mode, where the model is asked to record the checklist before starting and then
  executes it; reject stops without executing
  anything; rework/free-text loop back to re-planning. See
  [CLIENT_DETAILED.md](CLIENT_DETAILED.md) → `plan_loop.py`.

### State directory

Every `agent_state` server (and other persistent state: the module catalogue, sessions)
resolves paths off a single per-workspace **state dir**. The client computes
`~/.mimir/<workspace-id>/` and passes it to server subprocesses via the `MIMIR_STATE_DIR`
env var (`client/integration/server_manager.py`); servers read it through
`shared/paths/state.py`. When `MIMIR_STATE_DIR` is unset (standalone runs, the
hermetic test suite), it is the in-workspace `<workspace>/.mimir`.

Above it sits the **global state dir**, `~/.mimir/global/` — what belongs to the *user*
rather than to one repository, which today is the global memory store. The client
resolves it as `global_state_dir(STATE_HOME)` and publishes it as
`MIMIR_GLOBAL_STATE_DIR`, the same way it publishes the state dir. It is a *sibling* of
the per-workspace directories, not a parent: `~/.mimir` also holds the installer's
`bin`, `python` and `pythons`, and a named tier keeps agent state out of that layout
while leaving room for other machine-wide state later. No workspace can collide with the
name, since `workspace_id()` always emits `<basename>-<sha1[:8]>`.

Resolution order is `MIMIR_GLOBAL_STATE_DIR`, then a *home* passed by the caller (the
client must pass one: `MIMIR_STATE_DIR` reaches only the server subprocesses'
environment, never the client's own), then `MIMIR_STATE_HOME`, and finally
`<state_dir()>/global`. That last fallback is chosen for what it avoids: deriving the
home from `dirname(MIMIR_STATE_DIR)` would land in `/tmp` for the tests that point the
state dir at a `mkdtemp()`, and reaching for `~` would have the hermetic suite write the
developer's real global memory. Collapsing the tier inside the workspace state dir is
hermetic, and a harmless degradation — with one workspace, global and workspace mean the
same thing.

The same module owns the agent **scratchpad**, which lives under the site's scratch rather
than the state dir: `scratch_home()` → `MIMIR_SCRATCH_DIR` if set, else
`<site_scratch()>/mimir-<uid>-<workspace-id>`, where `site_scratch()` is `$SCRATCH` when set
(seen by the compute nodes) and `TMPDIR` or `/tmp` otherwise — the root sub-agent copies
fall back to as well; `scratch_dir()` appends the session id
(from `MIMIR_SESSION_ID`, or the sidecar for a single-session end, or the caller's own
answer — the client process runs several conversations in one `os.environ`, so there the id
can only come from the agent that is acting), falling back to the home outside a session. `standing_roots()` exposes the **home** as a
standing sandbox root, one entry covering both. `server_files._safe`,
`bash_validation.is_within_workspace` and the read servers (`server_search`,
`server_code_intel`) all pass it as `extra_roots` alongside `approved_roots()`, so the
agent can write there without a user prompt and read back what it wrote. A read server
that lacked it refused a file the agent had just written, and the agent concluded the
edit tools did not work outside the workspace — see `POLICY.md` → Out-of-Workspace
Access Approval for why it is separate from the user-approval sidecar, why scratch writes
are excluded from the change ledger, and how `ensure_scratch_home()` vets a world-writable
`/tmp`. Resolution never creates directories: a sandbox check runs on every call and must
not materialise state. `workspace_id()` also lives here, not in the client's constants:
both the state dir and the scratchpad name are built from it.

### Numerical invariants (`shared/bench/numerics.py`)

`NUMERICAL_INVARIANT_METRICS` (`l2_rel`, `linf_rel`, `l2_abs`, `linf_abs`,
`convergence_order`, `conservation_residual`, `finite`) plus `wall_time_s` and
`peak_rss_mb`, `peak_rss_total_mb` and `processes` (the server's own measurements of the
run) form
`RESERVED_METRICS`, which the **proxy** server strips from anything the code under
optimization prints — a solver must not be able to satisfy its own acceptance
constraints. Hoisted here from `shared/bench/metrics.py`, which re-imports
`RESERVED_METRICS` so its behaviour is unchanged.

The client does **not** read these names as evidence: a printed `l2_rel=…` cannot be
interpreted from outside the process (a forged number is unfalsifiable — the reason the
proxy seals references server-side), so crediting it would reward a string. What a run
printed is for the model to read and report through `report_verdict`.

One client-side reading remains, and it only ever *withholds* credit:
`observed_failure_verdict(stdout)` reports a whole-line `check=fail` / `verdict=fail`,
which the client treats as a failure even on exit 0 — a check that computes its own
criteria, prints them unmet and returns 0 anyway is otherwise indistinguishable from a
clean run. Read in that direction only: a passing verdict never rescues a red exit.

This is an auxiliary carrier, not the mechanism. Judging a run's output is the model's job
(`client/guardrails/verification/verdict.py`), since no parser generalises across fields, plots, tables
and logs; a `check=fail` line only spares the model being asked about output that already
states its own answer, by pre-filling the verdict.


## agent_state/server_mimir_api.py

Purpose: MIMIR's own extension API — what a user or a developer writes against when they
add a skill, an MCP server, a policy, a post-tool hook, a nudge or a base prompt under
the workspace `.mimir/` — plus the op that loads a skill's method on demand. Two tools,
`mimir_api(topic)` and `load_skill(name)`, with the companion methodology for the first
in the bundled [`mimir-api` skill](../mimir/skills/mimir-api/SKILL.md).

Topics: `index` (every extension type, its drop-in path here, and the rules common to
all of them), one per type (`skill`, `server`, `policy`, `post_tool`, `nudge`,
`system_prompt` — contract, authoring rules, and the shipped template verbatim),
`capabilities` (the vocabulary a tool declares and a policy or nudge keys off), and
`loaded` (what this workspace already has, plus the server namespaces a user server may
not take).

Nothing it answers is a prose copy, because a copy is what goes stale — the flag count
written into [PLUGINS_DETAILED.md](PLUGINS_DETAILED.md#tool-capabilities) was three
short of the vocabulary by the time this server was written, and a model that answers
from the version it was trained on is wrong in the same way, silently. So each answer is
derived from the installed package at call time:

- the capability flags, their groups and what each one drives are **parsed out of
  `client/tools/capabilities.py`**, comments included — that file carries the note that
  says what a flag is *for*, which is what someone choosing between flags needs;
- the templates are the shipped `mimir/examples/` files, **read verbatim**;
- the drop-in paths come from the same
  [`shared/paths/extensions.py`](../mimir/shared/paths/extensions.py) the loaders
  resolve, so the path a user is handed is the one that will actually be scanned — env
  overrides included, reported with the value they are set to;
- the bundled skills are scanned off disk with their front-matter, and the reserved
  server namespaces come from the client's registry rather than from filenames (a
  filename is not a namespace: `server_spawn_agent.py` registers as `agent`). That
  registry import is guarded — a server must still run with no client on the path — and
  the answer says which of the two it used.

Both tools declare `CACHEABLE` and nothing else. They read the installed package, which
no call of the agent's can change, so one topic or one skill answers identically for a
whole query; and they deliberately do **not** declare `READ`, because nothing of the
*workspace* was read — crediting MIMIR's own documentation as the read-before-edit
evidence for a file would be exactly the wrong answer.

### `load_skill(name)`

Returns one skill's `instructions` — the body under the front-matter, **verbatim**: it is
a methodology the model is about to follow, so reflowing or trimming it would change the
instruction while appearing to serve it. The user directory is tried before the bundled
one, restating `load_skills(merge=True)`'s override rule across a process boundary; the
duplication is held level by a parity test rather than by trust.

The index of what is loadable lives in the system prompt (names and one-line descriptions
only), which is what makes the split pay: the shipped set is 22 KB together and its
largest member 13 KB, so carrying every body would spend thousands of tokens per query to
apply, at most, one of them.

Two refusals are the server's own, because they are properties of the file and a server
must run with no client on the path: a name it cannot resolve, and a skill whose
front-matter sets `disable-model-invocation: true` — which stays available to the user's
`/<name>` and refuses only the model's own pull. The answer that depends on **live** state —
the operator's toggles — is given client-side before dispatch, by the `skill_pull` gate in
`client/guardrails/policy/gates.py`, where a refusal costs one line instead of the
thousands of tokens the body would. A skill already loaded is never refused: loading it
again is how the model gets a body back once it is out of view. `name` is validated before any path join: it arrives
from the model, and this is the one path-traversal surface the server adds.

Parity is tested rather than trusted: `test_mimir_api` asserts every capability the
client publishes is reported, that every flag reported is a real constant, that the
skill drop-in path the tool hands out is the one `resolve_skills_dir()` scans, and that a
loaded body is byte-identical to what the client's own parser produces for the same file.

## workspace/server_files.py

Purpose: workspace-scoped file CRUD and surgical edit helpers.

The server resolves the path, reads, checks and writes; the editing itself — a range or an anchored span replaced, its fallbacks, every occurrence found or replaced, an edit already applied recognised, the excerpt a failed anchor shows — is `workspace/text_edits.py`, which never touches the disk.

### Absolute paths only

Every model-facing tool here requires an **absolute** `path`; a relative one is rejected by `_require_abs` at the tool boundary. The check itself is `require_absolute()` in `servers/workspace/root_paths.py`, shared with the read-only servers (see below); `_require_abs` is the file server's thin wrapper over it.

A relative path would be resolved against the server's start directory, which the model has no way to learn, so it would have to **infer** the root, and no prompt makes that inference reliable. Requiring an absolute path removes the inference: the destination is stated in the call itself.

The error is designed to be **self-correcting**: it names the path the relative form would have produced, so the model re-issues in one step, and it states the workspace root at the moment placement is being decided — which no static prompt section can do.

```
Relative path 'wave_solver_2d/solver.py' — this tool requires an absolute path.
Inside the workspace that is /…/codes/wave_solver_2d/solver.py. If you meant
somewhere else, give that absolute path instead. The workspace root is /…/codes.
```

The rule now also covers the read-only tools that name a **file**: `read_file_lines` (`server_search`), `symbol_outline` and `hover` (`server_code_intel`) call the same `require_absolute()`. A read that quietly accepts a relative path teaches the model a habit the next write will refuse, so the two sides are held to one rule. Directory and scan roots keep their tolerant default — `path="."` for `list_directory` / `tree_summary` means the workspace, which is not an inference anyone can get wrong.

Deliberately unaffected: `bash_run` (requiring absolute operands in a shell would be absurd — its cwd is pinned to the workspace root instead), the internal `list_files` helper (which is why the check sits at the tool boundary, not inside `_safe`), and `resolve_path_in_root` including its duplicate-root stripping — that becomes unreachable for file tools but still serves the read-only roots. The check runs *before* `_safe`, so the sandbox is unchanged: an absolute path outside the workspace is still refused.

Client-side storage is untouched: `normalize_workspace_path` already converts absolute → workspace-relative, so `dirty_written_files`, `validated_files` and every gate comparing them keep their existing form.

### The round-trip: paths are absolute wherever the model reads them

The rule above is only coherent if the model can **copy** paths rather than construct them. So discovery reports absolute paths too:

- `server_search` — `read_file_lines`, `list_directory` (including a `path` per entry, not just `name`) and `tree_summary` echo the *resolved* path, not the argument they were given.
- `server_code_intel` — `_out_path` returns absolute for every navigation result; the ctags `by_file` index is keyed the same way, so lookups stay consistent.

What matters just as much is the output side: hand back a relative path and the model must join the root itself, which is the inference the rule removed, reintroduced exactly where it is most likely to copy without thinking.

`tree_summary`'s root line is absolute for the same reason the system prompt states the workspace root absolutely: a bare basename root reads as a subdirectory of itself.

Tools:
- `write_file`
- `append_file`
- `delete_file`
- `replace_in_file`
- `replace_all_in_file`
- `replace_lines`

Note: directory listing is owned by the search server's `list_directory`; the
file server keeps an internal `list_files` helper only to back the `files://list`
resource (not exposed as a tool).

## workspace/server_search.py

Purpose: file reads, partial reads, directory listing, and cached tree summaries.
Text search (`grep`/`rg`) is done via the bash server — classified read-only, so it
needs no approval and feeds the same discovery signals a dedicated tool would.

Tools:
- `read_file_lines` — at most `_MAX_READ_LINES` (400) lines per call, whatever the range asks for; `end_line=0` means "to EOF, up to that cap". A window that stops short reports `truncated`, `total_lines` and `next_start_line`. Takes an **absolute** path, like the file tools. Every returned line carries its file line number as an `N: ` prefix — the same format as the search excerpts and the post-edit context window. The edit tools are addressed *by number*, so a bare block left that binding to be counted by hand across the window; the way out of a miscount the model cannot detect is to re-read ever narrower ranges until the requested range is one line and the number is asserted by the arguments rather than inferred. The prefix is not part of the file: `replace_in_file` strips it from an anchor that only matches once un-numbered, and `replace_lines` strips it from a `new_content` numbered consecutively from `start_line` (a paste-back of what was read), leaving anything else literal.
- `list_directory`
- `tree_summary` (pass `use_cache=False` to force a fresh scan)

## workspace/server_code_intel.py

Purpose: backend-abstracted code **navigation**, and the workspace's **code map** — one tool per task, with the server
picking the best available backend internally so the model never has to choose between
redundant tools.

Backend ladder, per call, best first: **LSP language server → universal-ctags index →
whole-word text scan**. Every tier is optional: with neither a language server nor
`ctags` installed, these tools return a structured error and the agent falls back to the
bash `grep`/`rg` path — the same graceful-degrade contract the compile toolchain has when
`nvcc`/`gfortran` is absent (see [SETUP.md](SETUP.md) §2b for the binaries involved).

Tools (all read-only, cacheable, none approval-gated):
- `find_definition(name)` — where a symbol is **defined**; returns each site as
  `{path, line, kind, signature}`. Prefers the language server's workspace symbol index,
  else the ctags index. Use it instead of grepping for a name when the authoritative
  definition is what you want.
- `find_references(name)` — **use** sites across the workspace, as `{path, line, text}`.
  Prefers LSP reference resolution anchored at the definition; falls back to a whole-word
  scan. `context_lines` is **off by default**: the question is where a symbol is used, and
  an excerpt per hit costs more than the answer. Raise it when the sites must be edited.
- `symbol_outline(path)` — the ordered symbol tree of one file, each entry carrying `line` **and `end_line`**. The end is what makes "read the block around line N" a single call: without it the model widens its window a few lines at a time looking for where the construct closes. It is exact when the backend reports one (LSP ranges; universal-ctags `--fields=+e`) and otherwise **derived** — a symbol runs until the next one at the same or shallower depth, the last to EOF — with `inferred_end` marking that it is an upper bound. Deriving it matters because the common ctags on HPC systems is *Exuberant* 5.8, which has no end field at all. Both LSP reply shapes are read (nested `DocumentSymbol.range` and flat `SymbolInformation.location.range`); reading only the first put every symbol of a flat server at line 1.
  (`[{name, kind, line, depth}]`), from LSP document symbols or the file's ctags entries.
- `hover(path, line, symbol="")` — type / signature / doc info at a position (`line` is
  1-based). **LSP-only**: it errors when no language server serves that file's language.

The `CODE_NAV` capability exists so the client locates these navigation tools by
capability rather than by literal name. `_out_path` returns **absolute** paths for every
result (see *The round-trip* above), and the ctags `by_file` index is keyed the same way.


### The code map

`code_map(detail)` answers the architecture of the workspace's Python, C/C++ and Fortran
code to the model, read by `shared/code_map`: by default a summary (components and their
tiers, rule breaks, module cycles, bindings by kind, the most coupled modules); with
`detail="full"` (`code_map.FULL_ARGS`) every file and edge. For a frontend the same is two
states: `mimir://code_map` (`mimir.code_map/1`, the whole map with its `root`, which the
editor's map tab draws) and `mimir://architecture` (`mimir.architecture/1`: files,
modules, languages, rule breaks and the first, cycles, bindings, references not placed,
whether the scan stopped, and the components with their links), each of another tree with
`root=` and said `unmapped` when that tree is gone. `workspace/code_map_report` keeps the
last scan 30 s, and per-file parses are kept on mtime and size, so a refresh costs a walk.
`code_map.definitions(rel, text)` gives the native functions a file defines with their
Fortran module or C++ class and line (`fortran_reader.definitions`, `c_reader.definitions`),
by which a profile places a symbol that has no source line.

- **Edges within a language**: `#include` (through compile_commands.json and CMake
  include directories, else by a unique basename; an ambiguous name is counted, not
  guessed), Python imports (absolute and relative; `TYPE_CHECKING` left out; an import
  inside a function marked `deferred` and left out of the cycles, as in
  `docs/dependency-map`), Fortran `use`, `submodule` and `include`.
- **Edges across languages** (`kind: "binding"`), from what the code and the build
  declare: extension modules (pybind11, nanobind, Boost.Python, CPython, Meson,
  setup.py), Cython `cimport`/`cdef extern`, f2py (`.pyf`, `f2py -m`), f90wrap,
  `ctypes`/`cffi` calls on `bind(c)`/`extern "C"` symbols, embedded Python (C API,
  pybind11, forpy), Fortran ↔ C through `bind(c)`. Each says `exact` or `by_name` (a
  trailing-underscore call, a library loaded by name). A standard-library name never
  matches an extension module, and a package prefix counts only when the build names it.
- **What is read**: `walk` leaves out hidden directories, build trees and what the proxy server generates under `proxy_bench/` (`runs`, `opt_runs`, `references`, `suites`, `history`, `opt.git`); the harnesses stay, since a profile reads them as the workspace's.
- **Grouping**: components are the children of the directory holding at least 80 % of
  the code (tests, examples, docs, scripts and harnesses aside), plus the top directories outside
  it; modules are cut as deep as keeps a component at 15 or fewer.
- **Rules**: an include from the code into a component its CMake target does not link
  (aliases and executables read), a file under api/ reaching its own impl/. Tiers stack on
  the declared links plus the observed ones that break no rule.

## external/server_web.py

Purpose: constrained HTTP access plus JSON parsing helpers.

Tools:
- `http_get`
- `http_post`
- `parse_json`
- `json_extract`

`http_get` is asked once per host (POLICY, *Sensitive tool approval*): a URL carries data
out as well as a body does. What it may reach is filtered twice. `_safe_url` refuses any
scheme but http(s) and any name with an internal address among its records (private,
loopback, link-local, carrier-grade NAT `100.64.0.0/10`, `198.18.0.0/15`, reserved). Then
the connection itself checks the address it connects to (`_checked_socket`), since a name
resolved twice can answer differently the second time; behind a proxy the proxy resolves
the name and only the first check applies. A redirect is checked the same way, and the
caller's headers do not follow it to another host.

Three ceilings, because a fetch can go wrong in three different ways.

| ceiling | value | what it defends |
|---|---|---|
| `_MAX_BYTES` | 2 MB | the socket read: a hostile or runaway endpoint |
| `_MAX_TEXT_CHARS` | 128 KB | what a page *with prose* may spend of the model's window |
| `_MARKUP_FALLBACK_CHARS` | 8 KB | what a page with **no** prose may spend |
| `_ERROR_BODY_READ` / `_ERROR_BODY_CHARS` | 64 KB / 2 KB | what a **failed** request may spend |

HTML is turned into text before any of them applies, since markup is what the ceiling
would otherwise spend itself on. When that extraction comes back empty the page is a
script shell, or markup the parser choked on, or a body that never arrived. Empty
extraction is the strongest evidence there is that the markup holds no prose (a record
page can be 92% inline `<style>`), so raw markup would be tens of thousands of tokens of
CSS.

So the fallback answers with what the page says about itself, under one 8 KB
budget, in order:

1. `<head>` metadata — `<title>`, `description`, `og:*`, the `citation_*` set. It is
   the first thing off the wire, so it survives a read cut long before the body.
2. Embedded structured data — `application/json` and `application/ld+json` blocks,
   largest first, each whole or absent. On a script shell this *is* the content:
   keeping only the metadata would answer a 34k-token page by dropping the one part
   of it that held the answer. Half a JSON document cannot be parsed, so a block that
   does not fit is left out rather than cut.
3. Failing both, 8 KB of markup labelled `markup_only` — a sample to show what kind of
   page this is, not a window.

A 300 KB script shell carrying a record comes back as ~120 tokens of that record.
`raw=True` bypasses all of it.

The read ceiling is set apart from what reaches the model, so a bigger read costs time and
memory, not context: at 2 MB the body of a page whose `<meta name="description">` sits
behind ~700 KB of inline CSS arrives whole, and extraction works normally. The no-prose
fallback covers the pages where even that is not enough.

### Reading part of a document

A document that does not fit is not thereby unusable: what the caller wanted is
nearly always one region of it, and `truncated` on its own left them with the first
128 KB and no way to ask for the rest.

`_TextExtractor` now keeps `h1`…`h6` as Markdown headings instead of collapsing them
to a newline, so a page comes back as named regions (`## Résumé`) rather than one
undifferentiated wall. That is what makes the rest possible.

- `contains=` — `_find_matches` runs two passes, because a document names its own
  parts. A query matching a **heading** returns that whole region: asking a thesis
  page for "résumé" should give the abstract, not six sentences containing the word.
  Only when no heading matches does it fall back to windows around the occurrences,
  merged when they overlap, ranked by `lexical_rank` (`shared/embed.py`,
  the same scorer the memory and platform searches use). Each excerpt says its offset
  and the heading it sits under — the heading is looked up at the *hit*, not at the
  window start, which opens half its width earlier and on a short document lands in
  the previous region.
- `offset=` — resumes where a truncated reply stopped, with the key names
  `read_file_lines` established (`truncated`, `total_chars`, `next_offset`), which
  the client already turns into a MORE_CONTENT hint on its own
  (`tool_execution/executor.py` `_build_continuation_hint`).

Order matters and is the whole point of `_read_body`: **extract, then target, then
fit**. Fitting before targeting cuts away the very part the caller asked for — the
first version did exactly that, cutting to 128 KB inside `_readable_body` before the
offset was applied, so page two of a long read came back empty and the resume this
ceiling exists to enable could never be taken. `next_offset` is absolute for the same
reason: it is handed straight back as the next call's `offset`.

Measured across twelve sites (arXiv, MDN, Python docs, GitHub, two JSON APIs,
a thesis registry, a 403, Nature, the WHATWG HTML spec, example.com, a raw file): every
one bounded, worst case 33 750 tokens for the 10 MB spec, and targeted reads of
127–283 tokens against pages costing 20 500 and 33 750 whole.

One related defect, found while measuring: `hint` is a reserved protocol key that
`responses.ok()` strips from success payloads. Every piece of guidance this module
wrote under it — "fetch a more specific URL", "pass raw=True" — had been addressed to
a model that never received it. Success notes now use `body_note`, and a test holds
the line. `replace_all_in_file` (`servers/workspace/server_files.py`) had the same
trap: its "call again with confirm=True" line was dropped the same way.

A **failed** request went through none of this. Both error branches read up to
`_MAX_BYTES` and returned it as `body`, raw: no extraction, no ceiling. A paper host
answering 403 with a block page therefore cost 131 164 tokens — for a request that
returned nothing. `_error_body` now gives an error the same treatment as a page, then
a much tighter ceiling: nothing downstream *uses* this text, it only has to say why
the request failed. "Access Denied" survives; the markup around it does not.

That single defect is what put a 200k window at 215k, because it did not arrive alone:
four fetches issued in one step land together, and the history budget is only checked
between steps. Capping each body is what makes the batch affordable — the same four
calls went from ~137 800 tokens to ~7 100. The aggregate remains unbounded by design:
four *legitimate* 128 KB pages would still be ~170k in one step. Worth revisiting if
it is ever seen.

## external/server_github.py

Purpose: read-only GitHub repository inspection.

`GITHUB_TOKEN` is the one secret this server is started with (`config.servers.SERVER_SECRETS`),
and it goes only to `https` GitHub hosts: a file's raw URL comes from the API's answer,
which could point anywhere. `owner` and `repo` are quoted as one path segment each, and an
API answer is read up to 4 MB.

Tools:
- `github_repo_info`
- `github_list_branches`
- `github_list_issues`
- `github_get_file`
- `github_search_repositories`

`github_get_file` reads in **line windows**, not whole files. It takes `start_line` /
`end_line`, returns at most 400 lines a call, and when it stops short says so with the
keys `read_file_lines` established — `truncated`, `total_lines`, `next_start_line`,
`line_cap` — which the client's `_build_continuation_hint` already turns into a
MORE_CONTENT hint. The first page of a 1 462-line source file costs ~4 100 tokens
instead of ~15 000 for the whole thing, and the whole thing still costs the same if
you actually want it.

A file over `_MAX_FILE_BYTES` is not refused, which would lose the file entirely to
avoid a large result: it falls back to the raw URL (bounded by `_MAX_RAW_BYTES`) and serves
the same window, with `source` saying which path answered. A 1.18 MB LAPACK source
that was unreadable comes back as 400 of its 41 864 lines for ~3 600 tokens.

## hpc/server_hpc.py

Purpose: Slurm inspection and job-submission helpers. (Environment Modules / Lmod are
not here either: *discovery* is `platform_search` on `server_platform`, which searches an
index of the site's whole module tree, and *loading* is the bash server's `module` command,
because a load mutates one subprocess's environment.)

A tool here is its contract, the check of its arguments, and a call. What runs behind
them lives beside it: a job's record, its status, its adoption, its cancellation and the
submission itself (`hpc/jobs.py`: `status`, `adopt`, `cancel`; the submission is
`shared/cluster/submit`, which the bench and the proxy use too), node profiles and probes
(`hpc/node_profiles.py`), what the tools say of a scheduler (`hpc/cli.py`: which one a call
goes to, what to do when none answered, a job's comment), the scheduler commands
(`shared/cluster/commands`: `run_bash`, `run_argv`, and `capture` for a read parsed whole,
which no answer's size limit cuts; the one seam a test replaces), and the state `mimir://cluster` (`hpc/panel.py`,
`mimir.cluster/1`: the user's jobs by state, and every scheduler the workspace reaches with
its `load` (the room on it and on each partition, what waits for each, None when the node
listing did not answer), `left_out`, `private_jobs`, `degraded` and its node `kinds`, each
with its hardware, GPUs, partitions, sample of nodes, room and what a probe found on one
(`profile`); a remote scheduler's action `forget`, an unprofiled kind's `probe`). The cluster's
reads are `hpc/cluster_reads.py`'s alone — `read_nodes`, `read_partitions`,
`read_queue_load`, `read_jobs` — which the tools call as the digest does. Each goes to
the reader of the host's kind (`_SlurmReads`: scontrol, else sinfo with `degraded`, sinfo,
squeue, sacctmgr; `_LsfReads`: lshosts, bhosts, `lshosts -gpu`, `bqueues -l`, `bmgroup`,
`bugroup`, bjobs, one login shell per read), whose pure parsing is `hpc/slurm_nodes.py`'s or
`hpc/lsf_hosts.py`'s; both fill the records of `hpc/node_records.py`, which owns the
aggregation into kinds, the access rule and the room. An LSF host is a node: its queues
(those whose `HOSTS` take it, host groups expanded) are its partitions, its `bhosts`
status is read into Slurm's state words (`ok` → `IDLE`/`MIXED`/`ALLOCATED`, `closed_Full`
→ `ALLOCATED`, `closed_Adm` → `DRAIN`, `unavail` → `DOWN`) and kept in `status`, its GPUs
are a gres string (`gpu:<model>:<n>`). The per-scheduler digest keeps only the nodes in a
partition this user can submit to — Slurm: listed by `sinfo` without `--all`, up, not
root-only, open to one of the user's accounts; LSF: an open queue whose `USERS` name the
user, user groups expanded, a group that cannot be read counting as open — and counts the
rest in `left_out`; `cluster_load` reads, unkept, what is free on those nodes and what the
queue says already waits for each partition. The
tools apply the same rule from the same digest (`_access_rule`), and an unknown access —
a digest that did not answer — filters nothing. Where `scontrol show config` says
`PrivateData=jobs`, squeue shows the user only their own jobs: the digest records it
(`private_jobs`), and `cluster_partitions`, `cluster_queue(user_only=False)` and the drawer
say so rather than read a short queue as an empty one.

Tools:
- `cluster_schedulers(add="", forget="")` — **the schedulers this workspace can submit to**, which is what the model reads before choosing one: the local scheduler when this host has one, plus every host learned or declared. `add=` verifies `sbatch` answers there before recording it (nothing is recorded on a guess: an unreachable host in the inventory is a destination that swallows submissions); `forget=` drops one, with its digest, the panel's cache of it and its node profiles (the Cluster drawer's **Forget this cluster** button calls it). Each entry carries **what its machines are** — node types, architectures, GPU models, partition count — because that is half of what the choice turns on, and a model that must spend a `cluster_nodes` call per candidate before it can choose will choose without looking. Live occupancy is deliberately not there: it changes between two reads and belongs to `cluster_nodes(scheduler=…)`. See *Which schedulers a workspace reaches* and *What a cluster is made of* below.
- `cluster_partitions(scheduler="", all_partitions=False)` — the partitions this user can submit to (the access rule below; `left_out` names the others and why), with `queue`: the queue's reading per partition over every user — `waiting` jobs in line (Slurm: pending on Resources or Priority, with the cpus and GPUs they ask; LSF: `PEND` with no dependency, with the slots they ask), `held` ones, `running`. An LSF queue's row also carries its `status` (`Open:Active`…) and `priority`.
- `cluster_nodes(partition="", states="", node="", detail=False, all_nodes=False)` — only the nodes a job of this user can land on (the access rule below, and in service: down, drained, reserved or unresponsive nodes are counted in `left_out` unless `states` asks for them; a named node is always described); **compute-node inventory**: architecture, CPU topology, memory, GPU type/count, node features, and live occupancy (allocated/free CPUs, free memory, load), read from the scheduler's own database (`scontrol show node`; LSF's `lshosts`, `bhosts` and `lshosts -gpu`), which is what actually governs placement. Read-only and instant: it allocates nothing, so it can be consulted *before* choosing where to submit, unlike running a probe on the node (that needs `srun`, i.e. a queued allocation billed against your hours). Aggregates nodes onto their hardware signature by default with a count per state, since a per-node listing of a large cluster is mostly noise; `detail=True` or `node="<name>"` gives individual nodes. Falls back to `sinfo -N` where `scontrol` is restricted, flagging in `degraded` that architecture and CPU occupancy are then unknown. The parsers live in `hpc/slurm_nodes.py` and `hpc/lsf_hosts.py`, the pipe-table reader and the signature aggregation in `hpc/node_records.py`, none of which runs a command: the digest needs the same view of the cluster's hardware for every scheduler the workspace reaches, and a second copy of either parser would drift.
  > **Architecture is the field that earns the tool.** Where a cluster mixes architectures, a binary built where the agent runs will not run on a node of a different one. What the scheduler cannot report — CPU model, SIMD, `-march`, caches, OS, toolchains — needs execution on the node: it is read there by `cluster_probe_node` and served by `cluster_node_profile`.
- `cluster_queue` — the queue, with one field the scheduler cannot supply: `watched` per row, plus the `unwatched` ids as a set, among the jobs this session submitted (`submitted_here`). Whether *this workspace* is watching a job is a fact about the descriptors on disk, and a job submitted any other way left none — so the listing answers it rather than leaving it to be worked out, and the client records the set for the conclude-phase nudge (see `CLIENT_DETAILED.md` → *A run nobody is watching*). An array is adopted or submitted under its base id and listed by task, so `_covered_by` tries the base too: read literally, every task of a watched array reads as unwatched — and the `unwatched` set is keyed by array rather than by task, because adoption is by array and eight task rows name one descriptor to write. The descriptors are read in **one** pass (`recorded_jobs`, keyed by `(host, id)`) rather than searched per row: a search answers one id and only returns early on a hit, so asking it per row had a queue of two hundred jobs re-walk every session's submissions two hundred times, with the rows that answer "no" — the interesting ones — paying the whole walk every time.
- `cluster_allocate` — synchronous **interactive** allocation. Takes the resources as arguments (partition, nodes, ntasks, cpus, mem, time, gres, constraint, account/qos) and has the scheduler build the command itself (`interactive_argv`: `salloc`, or `bsub -I` of a shell, where `gres` must be GPUs and a `qos` is refused), so the validated command is the one that runs; launched as argv, never through a shell. `confirm=False` returns the exact command as a preview instead of executing; there is no free-form command, so the validation cannot be skipped
- `cluster_submit` — non-blocking **batch** submission (`sbatch` or `bsub`) (unlike synchronous `cluster_allocate`): returns a `job_id` immediately plus a `background_job` descriptor (`BACKGROUNDABLE`), so the run is watched off the critical path and auto-resumes the agent on completion. Its own bookkeeping — the script, the id, the state a poll settles it at — goes under `session_state_dir()/hpc_jobs/<ts>/`; the **job's output does not**, see below. Takes `constraint`, `nodelist`, `nodes`, `ntasks` and `exclusive` to aim at one kind of node and to time without a neighbour, and `comment` (as `cluster_allocate` does) for the free-text `--comment` Slurm keeps with the job, refusing control characters and anything over 512 characters.
  > **Where a job's output goes, and why it is not a setting.** A job writes from the node it ran on, and nothing guarantees a compute node can write the state dir (a site's home may not be mounted there). The rule needs no configuration: `--chdir` and `--output` name the *same* directory, so the output goes where the job runs — and if the job could start at all, that directory is reachable from the node Slurm started it on, otherwise there would have been nothing to chdir into. It is an implication, not a heuristic. `work_dir` exposes it (default: where the server runs, which is where `sbatch` would have started the job anyway), so pointing a run at a scratch filesystem takes its log along. Checked for existence *and* writability before submitting, because both are knowable now and the alternative is learning them after the queue wait — and refused rather than redirected: the tempting fallback is somewhere always writable, which on a cluster means `/tmp`, and `/tmp` is the compute node's own disk. A shared directory that is not writable fails loudly; a node-local one fails silently, with an empty run that looks like a job which printed nothing. The resolved path is written into the submission's directory (`log`) rather than re-derived, so a job submitted by an older build still has its output found where that build put it.
  > The script itself is **piped to `sbatch` on stdin**, which reads it from there when given no file. So nothing of ours has to exist on the host that runs it — the one thing a remote scheduler cannot promise — and the command line is one word, with no path to quote. A copy is still written to the submission's directory for a reader asking what was actually submitted.
- `cluster_probe_node(partition, constraint="", nodelist="", account="", scheduler="", confirm=False)` — submits a job of a few seconds that runs `server_platform --profile-json` (through `_launch.py`) **on the node**, so the node gets the same profile as the host. The job picks its own Python (`.venv-<os>-<arch>`); with none, a shell fallback still reads `lscpu`, `-march`, GPU and OS, and the profile is marked `partial`. Irreversible (approval prompt) but not `CLUSTER_SUBMIT`: it runs no user code, so the local-validation hold does not apply.
  > **It reaches a scheduler behind `ssh`.** The script goes over on stdin, as `cluster_submit`'s does and for the same reason — nothing of ours can be promised to exist on the host that runs it — and a copy is still written to the submission's directory for a reader. The *result* needs the same treatment, and more: nothing says the node shares a directory with the host the job was submitted from (a node's `$HOME` can be another filesystem than the login node's). So the job works in a directory of the node's own (`mktemp -d` under `$TMPDIR`), removed when it ends, and hands its files back in its log as `==<name>` sections, `mode` last: the log is a name relative to where the job was submitted (`mimir-probe-<stamp>.log`), which the scheduler places itself (Slurm writes it there, LSF copies it back to the submission host). The harvest reads it in **one** round trip, split by the markers the fallback sections already use, and removes it once it holds `mode`; a call per file would be several ssh handshakes per probe, per panel refresh. A probe on this machine's scheduler still works in its submission's directory. The probe finds its Python as a proxy job does ("Which Python a job runs on the node") with the standard library as its only need, and records which interpreter ran and what the others lacked (`python`, kept in the profile). The submission records its host both in `probe.json` and in the descriptor's own `slurm_host`, so a probe left by an earlier call is harvested for the scheduler it was actually sent to. On a cluster that does not share this checkout there is no MIMIR Python on the node, so the profile is `partial` and says that reason rather than implying a defect in the node — though a site with a shared home gets the full profile, which is the common HPC case and why the local path stays a candidate.
- **A workspace the compute nodes do not mount.** `submit_run`, `submit_suite`, `submit_eval` and `cluster_submit` refuse a job whose directory a probe saw missing on the node (`shared_roots.submission_check`; for the proxy, the workspace and the store, MIMIR's installation not among them since the job runs the copy staged in the store), and say so when it lies under an unprobed automount; a proxy batch run that ended without its log carries `log_missing` and forgets the verdict that let it through. Both point to the `run-on-cluster` skill, which says how to move the work to a copy the nodes see; nothing in MIMIR makes the copy.
- `cluster_node_profile(partition="", node="", scheduler="")` — read-only, over the partitions this user can submit to (`left_out` counts the rest). Harvests finished probes into `state_dir()/hpc/node_profiles/<scheduler>/<node>.json`, then returns each node kind of the partition with its profile, or `profiled: false`. **Keyed by scheduler, because Slurm's node names are chosen per site:** two clusters each with a `node01` are two unrelated machines, and one flat directory had the second overwrite the first. A profile filed before the layout was per-scheduler records no host and is read for none of them — guessing `local` for it is the mistake the keying exists to prevent, and there is no TTL to respect, so the node re-profiles on demand instead. A profile is kept until Slurm's description of the node changes (no TTL). `matches_this_host` lists what differs from the host MIMIR runs on (arch, CPU model, SIMD, OS, glibc). `paths_seen` is what the probes' `paths` section found of the workspace, the proxy store, MIMIR and the usual shared directories, by partition (`shared_roots.paths_seen` over `global_state_dir()/cluster/visibility.json`); a local probe that wrote nothing points at `mimir.workspace.stateHome`. Inside an allocation, the current node is profiled on the spot, with no job.
- `cluster_job_status(job_id)` — normalized per-job state (running|pending|done|crashed|unknown), on whichever reachable scheduler is running it (see *A job is not owned by a scheduler* below), via squeue (active) + sacct (terminal); the poll target the background-job watcher uses. A running job also reports the `nodes` it got, expanded from Slurm's own hostlist and read from the same `squeue` call rather than a second one — only ever for a running job, since a pending one has no node yet and that column is the reason it is waiting instead. A queued or running job reports its `partitions` from the same call (`%P`; a pending job submitted to several lists them all), and the proxy's `run_state` carries both, with the `scheduler`, for its own runs. Node and partition names keep Slurm's case: only the state words are upper-cased, since the panel matches the names against `sinfo`'s. **A job the queue already calls finished is settled from that answer alone**, before sacct is asked: one round trip instead of two for every finished job, and the only thing that can settle one on a site with no accounting at all, where sacct answers nothing and "in the queue with a state I do not recognise" must not read as still running — for a `CANCELLED` job that would be a watcher polling, for as long as the process lives, something that will never change again. The array rule holds either way: the worst outcome among the elements wins, and one element still going keeps the job live. A terminal answer whose recorded log does not exist says so in `log_missing`: a job writes from the node it ran on, so that directory was not one that node could write — and the alternative is reading an empty `tail` as a job that printed nothing. It names `work_dir`, not a setting. A terminal answer also writes that state into the submission's own directory (`slurm_state`), for a job of any session: it is the counterpart of a detached shell job's exit-code trap, and the only thing that will ever know. Without it the directory records a job id and nothing else, which reads as a job still running for ever — see `CLIENT_DETAILED.md` → *Background jobs*. Write-once, because sacct's retention window expires and the same job then reads `unknown`.
- `cluster_watch(job_id, note="")` — **adopts a job this server did not submit**, which is the only way such a job is ever watched. Tracking is the descriptor a submission writes, not an id somebody read: work that goes through a site launcher, a submission script, or any shell path leaves none, so nothing polls it, no wake is owed when it ends, and the process stops on its idle TTL with the run still going — the failure is silent on both sides. This writes the descriptor after the fact (`slurm_job_id`, the `slurm_host` that answered, plus an `adopted` marker, no `batch_script.sh`: the job was not built here) and returns the handle the client watcher arms on under the **plural** `background_jobs` key, the one a status op answers with: singular means *this call launched it* and is read only from a tool declaring `BACKGROUNDABLE`, which an adopter does not — it launches nothing, it hands over a run already going. The plural key is read with no capability gate at all, since what registration buys is a read-only poll of a named op. Asks the disk first and the scheduler only on the path that writes something: an id already recorded returns its directory and, when the recorded job has not settled (`slurm_state`, the file the client's disk scan reads), hands the descriptor over again — recorded is not watched, a window reload takes every watcher with it, and asking again is the moment that is repairable; the client dedups on the id, so a watcher still there costs nothing and one that is gone is put back (withheld for a sibling session's job, for the reason `cluster_job_status` withholds it). The common answer when a model adopts an array task by task, and over ssh two round trips for something the directory already knows, and an id no reachable scheduler has heard of is refused before anything is written, naming the ones asked, since a descriptor for a job that does not exist holds the process open until the staleness horizon. An array's base id covers every task. All three recorders — this, `cluster_submit`, and the proxy filing a run that went to a scheduler — go through one `cluster_site.record_job_dir`, which lives beside the readers whose layout it decides, so the descriptor's shape and the id file's name have a single author, and both attach the still-unwatched ids to their answer (`add_unwatched`): those are the two moments the model is holding job ids, and a launcher prints a server job *and* a client array, of which adopting the first is the usual place to stop. Never on `cluster_job_status`, which is the watcher's poll target and would pay for a per-user queue read for the life of every run. A job already terminal is recorded (`slurm_state`) and *not* watched — a watcher on a finished job reports at its first poll, which is a wake for news the caller is holding.
- `cluster_cancel(job_id, confirm=False)` — cancels **one** job of the user's, pending or running (an array task as `1234_5`). The ID is the only input, so a card never approves a sweep: `scancel -u`, `--partition` or a list of IDs cannot be expressed. A job owned by someone else, or no longer in the queue, is refused with its state. It must also be this conversation's (or a sub-agent's): submitted through the cluster tools, or — by a launcher or a script — while one of its shell commands ran and no other conversation's did. Every `bash_run` records when it ran (`shared/shell_activity`, a detached run until its job ends), and the job's submit time, read on its scheduler, is checked against those windows; Slurm is asked only when this conversation ran a command at all. Launched as argv. It declares `IRREVERSIBLE` (approval card, blocked in plan/ask) but not `CLUSTER_SUBMIT`: stopping a job spends no allocation, so the local-validation hold does not apply. A watched job that is cancelled ends like any other (`CANCELLED` → `crashed`), and the watcher resumes the agent. `scancel` itself stays refused in `bash_run`, whose refusal points here.

> **Slurm and LSF, one backend each.** `shared/schedulers` holds everything that differs between them: the submit and cancel commands (`sbatch`/`scancel`, `bsub`/`bkill`), the script header (`sbatch_header` in `shared/job_script`, `bsub_header`), the line a submission prints its id on, the queue listings, and the reading of a job's state into the run words. `cluster_site.scheduler_for(host)` picks the backend: the local probe answers `slurm` or `lsf` (Slurm first where a site has both), and the registry keeps a learned host's kind beside it (`login2 lsf`; a line with no kind is Slurm). An `ssh` call that succeeds records the kind its command proved (`scheduler_from_ssh`), and `cluster_schedulers(add=)` asks the host which of the two answers. Every caller then speaks through the backend, so `cluster_submit`, `cluster_job_status`, `cluster_watch`, `cluster_cancel`, the proxy's `proxy_cluster` and the jobs a shell script submits work on either. The placement keeps Slurm's names and is translated for LSF: `partition` is the queue, `-n` counts tasks × CPUs on one host, `wall_time` is rounded up to whole minutes (`-W`), `mem` carries its unit (`-M 32GB`, so `LSF_UNIT_FOR_LIMITS` cannot change it), `constraint` becomes `select[]`, `nodelist` `-m`, `account` `-P`, `comment` `-Jd`, and a run behind its build waits on `-w "done(<id>)"` with `-ti`. The partition, node, queue and profile listings read either through `hpc/cluster_reads` (above), `cluster_allocate` builds `bsub -I`, and a node probe is a `#BSUB` job that names its node from `LSB_HOSTS`. On the node, `measure` reads the job's peak memory from the scheduler's accounting too: sacct's steps, or `bjobs -o max_mem`.

> **The three servers that talk to a scheduler ask one place which ones there are.** `server_hpc` through `argv_for`/`exec_argv`, the proxy's own submissions (`proxy/_lib/procs.py`: the backend's submit, state and cancel commands) through the same, and `server_platform` reads the recorded answers without probing them — its profile describes the machine it runs on and deliberately looks for no other host, but the absence of `sinfo` *here* is not reported as a verdict about the site: with schedulers known, it says so and names them. Locally the argv submitters stay shell-free, which is the property they are built as arguments for; `exec_argv` returns the argv untouched when the scheduler is this machine's. One exception, refused rather than attempted: `cluster_allocate` aimed at a remote scheduler, because an interactive allocation needs a terminal on that host — over ssh it would take the allocation, find no shell, and hand it back, reporting success at having done nothing.

> **The reminder's fact reaches it from the shell, too.** The gap between what the schedulers are running and what a descriptor covers is the work nothing is watching, and both servers compute it from one owner (`shared/cluster_site`: `submitted_here_by_host` through the same seam, `unwatched` against the descriptors on disk). Only the jobs this session submitted count: `submitted_here` keeps a queued job whose submit time falls in one of this session's commands and in none of another's (`shell_activity.submitted_by_this_session`, the evidence `bash_batch_jobs` already files a launcher's jobs by). The user's queue holds every project's runs and a terminal's; a campaign of another workspace, running for hours, is not this session's to adopt, and a reminder that asks for it is one the model can only argue with. It matters that the *bash* server does it: the ordinary failure is a job submitted by a site launcher and verified with a `squeue` a second later, and neither call reaches a typed cluster tool — so the conclude-phase reminder never got its fact. A `bash_run` whose parse shows a scheduler's command (Slurm's or LSF's), locally or anywhere in the chain an `ssh` runs (`ssh host 'cd run && srun …'`, a wrapper included), and which *succeeded*, has proved that scheduler answers; the answer is then free, and it rides back on that payload (the client's observer reads the field, not the tool name). Asked of every reachable scheduler, because work nobody is watching is not more acceptable for being on the other cluster, and a cluster that does not reply contributes nothing rather than having its jobs reported as unwatched — `None` is "unknown", and silence read as an empty queue is the whole failure this exists for. Throttled to once a minute per server process, because a turn reads the queue several times and the reminder needs it once.

> A run of that shape started with `background=True` is a process here — the `ssh` session — doing work in another host's queue. Its job records that host (`scheduler`), and its status reports it, so the panel places the run on that scheduler's row rather than on this machine, and the launch says where the job is.

> **Which schedulers a workspace reaches — learned, not configured; several, not one.** Slurm's tools are commands on a host, and not always on the host MIMIR runs on: a login node holding the editor's remote session while the scheduler lives behind `ssh` is an ordinary arrangement, and on one of those every tool here answered "sbatch is not available" — so the work got submitted by hand through a shell, where nothing writes a descriptor, nothing is watched and no wake is ever owed. A setting would be the obvious fix and the wrong one: nobody knows to set it before the first night is lost. What is already happening instead is that the model reaches a scheduler over `ssh` constantly, to read the queue or check a job — so `shared/cluster_site` records that host the first time such a call *succeeds*. The signal is the shell validator's own parse of the command (the same mechanism that refuses a bare `sbatch`) plus the exit status: a fact, not a pattern over text.
>
> It is an **inventory**, and that is load-bearing. A machine reaches its own scheduler when it has one — a probe (`bash -lc 'command -v sbatch'`, then `bsub`, memoised; through a login shell because that is how the commands themselves run, so the `PATH` asked about is the one anybody uses) — plus every host `ssh` has proved, and one conversation uses several: a reference run on the local scheduler while a sweep goes out to another cluster. So learning a host *adds* a destination and displaces nothing; the jobs already running keep being polled where they are. Filed **per workspace** (`state_dir()/slurm_hosts`), because the clusters in play are a property of the work rather than of the conversation doing it: the sessions of one workspace share a project, the filesystems its inputs are on, and therefore the schedulers that can run it. It is also what makes the two halves of `cluster/site` agree — `recorded_jobs` already reads every session's descriptors, so a job submitted in one conversation is findable from the next; scoped per session, the registry would hand that conversation a job with no scheduler in its inventory to poll it on, which is a run watched by nobody.
>
> **Choosing one is a per-call decision, and is refused rather than defaulted.** Every cluster tool takes `scheduler=` — `'local'` for this machine's own, or a hostname — and `resolve_host` answers it: with one reachable there is nothing to choose and it is used; with several the choice belongs to the work (the partitions and GPUs it needs, above all the filesystem holding its inputs and `work_dir`, since a job can only run where its files are), so the refusal names the candidates and says the user settles it when the task does not. A silent default on the local one is precisely what makes that decision invisible. `cluster_schedulers()` is what the model reads to choose, and `add=` records a host after verifying `sbatch` answers there, `forget=` drops one (never the local: a probe, not a record).
>
> Read through one seam — `argv_for` for a script and `exec_argv` for an argv, both taking the host, which put `ssh` in front for anything but `LOCAL`; nothing else in any server knows whether a scheduler is local. `BatchMode=yes` is not optional (a poller that can be asked for a password hangs for its timeout every tick) and `-n` closes stdin for every call but a submission, whose stdin is the point. No ssh *options* of our own: an identity file, a port or a jump host are `~/.ssh/config`'s business, a configuration mechanism the user already has. The one addition is a connection shared per host (`shared/cluster/ssh_mux`): a tool reading a remote scheduler makes several round trips, each a whole handshake, so a master per host is started apart from any call (`-M -N -f`, `ControlPersist=10m`, detached with its stdio on `/dev/null`) and a call joins it (`ControlMaster=no`, `ControlPath`) once its socket answers, going alone before that. Started by a call (`ControlMaster=auto`), the master would inherit that call's pipes, and an older OpenSSH keeps its stderr open for the persist time, so the reader would wait that long. The socket lives in a directory only the user can enter (`$XDG_RUNTIME_DIR/mimir-ssh`, else `<tmp>/mimir-ssh-<uid>`); a directory others can enter, or a client that cannot multiplex, leaves every call alone. A command the model runs over `ssh` is its own and never joins. `MIMIR_SSH_MULTIPLEX=0` turns it off, for a sshd that refuses sessions over a shared connection. A host is a name, an address or `user@host` (`cluster_site.valid_host`), and `--` ends ssh's options before it: a scheduler named by the model reaches ssh from tools that ask nothing, and `-oProxyCommand=…` read as a host would run a local command. `resolve_host`, `record_host` and `cluster_schedulers(add=)` refuse anything else, and the registry ignores such a line. The no-shell property of the argv path survives in the form that matters: `ssh` takes a command line rather than an argv, so each element is quoted on the way out and what the remote shell splits is exactly the argv built here. When nothing is reachable, the failure hint says the one thing that fixes it — read a queue over `ssh` once.
>
> **What a cluster is made of, learned once per process.** A submission is sized against the hardware — the architectures, the GPUs, the partitions — and for a scheduler behind `ssh` that cost two round trips every time it was asked, so it was asked rarely and chosen without; the usual shape of that is a binary built on the login node and submitted to nodes of another architecture, which dies on an illegal instruction after the queue wait rather than before it. `hpc/cluster_reads` builds it for any host through the same `argv_for` seam, and holds it in memory for the life of the server process. That is safe only because the projection is **occupancy-free** (`node_records.stable_types`): what the machines *are*, never what is running on them, plus per kind up to three `example_nodes` and `nodes_total`, so the panel can name a kind by its nodes and find a probed node's profile — so `cluster_nodes(scheduler=…)` stays a live read, and caching *it* would turn the sizing tool into a stale one. There is no fingerprint to consult and no TTL: asking whether a remote cluster changed costs exactly what rebuilding costs, a process is cheap to restart, and `cluster_schedulers(add=…)` is the explicit re-probe. Note the pairing — *which* clusters exist outlives any conversation, *what they are made of* is relearned per process. `scontrol show node` first, since it alone carries the architecture, and `sinfo -N` where a site restricts it, with the gaps named in `degraded` rather than defaulted; the parsers live in `hpc/slurm_nodes` and `hpc/lsf_hosts`, which stay pure so the degraded path can be tested on a string. A host that does not answer is listed without hardware and says so: unknown is not absent, and a listing must not become an error because one cluster is down. `server_platform`'s own digest is the same builder with the local host, so this machine is described the way the others are — and, asking through a login shell, a Slurm that arrives from a modulefile is found here too.

> **A job is not owned by a scheduler; it is run by one.** Which one is written beside the id in the descriptor (`slurm_host`, empty meaning local) by the submission and by `cluster_watch`, and that record is a **cache, not a binding**: `cluster_job_status(job_id)` applies it first — one call, which matters for something polled on a timer for the life of a run — and sweeps every reachable scheduler when it is absent or wrong, writing down whichever knew. That fallback is what keeps the wake working for all of them at once: the client watcher treats the descriptor as opaque and re-arms from disk with `{"job_id": id}` and no host (`client/session/jobs_on_disk.py`), so an id alone has to be enough. It also makes `cluster_watch` take an id from a launcher's output without the caller knowing which cluster printed it. The same shape in the proxy: the host is written into the run directory, so `run_state(run_dir)` and `cancel_run(run_dir)` keep their signatures and their ~15 callers are untouched.

> **A run can be two things, and has to be filed as both.** A proxy run that submits to a batch scheduler is that server's own state machine *and* a row in a queue. Every reader of `shared/cluster_site` answers "is anything watching this id" by looking for a descriptor under the sessions tree, so a run filed only in the proxy's own store is work nobody is watching to all of them: `cluster_queue` marks it unwatched, the conclude-phase reminder names its id, and the remedy it offers — adopt the id — arms a *second* watcher on a run the proxy is already polling, so one result wakes the conversation twice. The writer of that descriptor therefore lives beside its readers (`cluster_site.record_job_dir`, with `new_job_dir` for the submitter that needs the directory before it has an id), and the proxy records its batch jobs through it: both halves of a split build/run submission, since both sit in the queue. `recorded_jobs` reads `jobs_dir()` itself as well as the sessions tree below it, because the two name different directories outside a session and under the test override, and a reader seeing only one of them calls its own submissions unwatched.
>
> Which watcher is put back after a reload is the other half. The descriptor carries `watcher.json` — the owning server's own `background_job` — when the run is not watched by the stock poll, so `jobs_on_disk` re-arms *that* watcher under *its* key and the dedup on `watches` recognises one that is still live. Only the run job carries it: a build job's end is the middle of the run, not its result. Liveness still comes from the Slurm record beside it (`slurm_state`), which is the only thing that can terminate the scan. And the two writers of the "already announced" marker — the live watcher settling its own completion, and a late scan finding the same run — resolve to one directory, or a run reported while the window was open is announced again when it comes back.

> **Two clusters number independently, so an id is not an identity.** `9001` is a watched production run on one and somebody else's sweep on the other. Descriptors are therefore keyed by `(host, id)` (`recorded_jobs`, `covered_by`): keyed by id alone, the descriptor here vouches for the job there — the queue reports it watched, the nudge stays silent, and nothing polls it or owes a wake when it ends. A descriptor that recorded no host (written before the field existed) vouches for any, since an older submission read as unwatched work is a reminder nobody can act on.

> **Three contexts.** `none` (no Slurm), `login` (Slurm, but this host is not an allocated node) and `in_allocation` (`SLURM_JOB_ID` set and this host in the nodelist). Computed by `shared/cpu_facts.execution_context` and reported by `platform_probe` and `cluster_node_profile`. `local` stays a valid target from all three.
>
> **`srun` in the shell.** Outside an allocation it is a submission: it is never an approval-exempt read, and the cluster-submission hold applies to it (`shell.syntax.allocates_cluster`). Inside an allocation it is a job step and is unchanged.

> **One id can be many jobs.** An array submits as `15306621` and runs as `15306621_1 … _8`, and both `squeue` and `sacct` answer with a line per element. Read as a single line — which it was — an array whose first task finished while seven still ran reported as finished, waking its conversation on a run that had barely started. `normalized_job_state` takes the answer over the whole set: anything still going keeps the job live, and a terminal verdict is the worst outcome among the elements, since an array where one task failed is not an array that completed.

> `cluster_allocate` / `cluster_submit` declare the `CLUSTER_SUBMIT` capability (shared with `proxy_cluster`). The client's pre-submission guard holds the first such call each query until something has been validated locally, then lets the retry through (see `POLICY.md` → Cluster-Submission Guard). `cluster_submit`, `proxy_eval(op='run')`, and `proxy_cluster` (every op) additionally declare `BACKGROUNDABLE` (see the background-jobs note under `proxy_eval`).

## hpc/server_platform.py

Purpose: report what this host actually is — hardware, scheduler, toolchains, Python environments — and search the site's environment-module catalogue.

The server holds the tools and the machine's state. The probes are `hpc/host_probe.py` (one collector per fact, and the digest); the catalogue — fingerprint, tiers, persistence, background enrichment, ranking — is `hpc/module_catalogue.py`.

Tools:
- `platform_probe` — collect and return a full profile of **this host** (CPU with caches, `-march`, OS and glibc, GPU, memory, Slurm, loaded modules, toolchains, Python environments), plus `execution_context` and `machine_signature`. Every fact is built on demand, so none of it can be stale; it reports the module catalogue's summary but never builds it. `python servers/_launch.py mimir.servers.hpc.server_platform --profile-json` prints the same profile without serving MCP: that is what a node probe runs. Probes run with `LC_ALL=C`, since `lscpu` translates its field names.
  > **Nothing here assumes an architecture or a vendor.** The reported ISA extensions come from a per-architecture table (`ISA_EXTENSIONS` in `shared/cluster/cpu_facts.py`: AVX/FMA/AMX on x86_64, ASIMD/SVE/BF16 on aarch64, VSX on ppc64le) read from whichever key that host's `lscpu` uses — `Flags:` on x86, `Features:` on aarch64 — and an architecture with no entry says so rather than reporting a vector unit it never looked for. The accelerator probe detects NVIDIA, AMD and Intel tooling and only *enumerates* NVIDIA, reporting the others as present-but-unenumerated: answering "no GPU" on a host whose accelerator it cannot read would be a lie. The toolchain scan covers GNU, LLVM, Intel oneAPI, the NVIDIA HPC SDK, ROCm and Cray wrappers; whatever is absent simply does not appear.
- `platform_get_profile` — build and return a fresh profile for the current host plus a live `sinfo` partition/node table so the agent knows what Slurm resources are available without a separate command. Always built fresh for the current host (so it can never serve another node's hardware), no cache, no the catalogue guard arg. The collectors whose answer cannot change while the process lives (CPU, GPU, Slurm, modules, toolchains) are memoized, so a second probe costs a fraction of the first. The probe tools are the **only** source of live platform facts: nothing injects a hardware summary into the system prompt, which would pay for it on every query to answer a question most of them never ask.

- `platform_search(query, limit=10, refresh=False)` — search the host's **environment-module catalogue** by name (`"cuda"`) or by capability (`"parallel hdf5"`). Each hit carries `load`, the exact string to pass to `module load`.
- `platform_catalogue_status()` — what the index currently holds, without building or refreshing it. Backs the CLI's `/modules`.

State: `mimir://machine` (`mimir.machine/1`) — this host as data: `host`, `probed_at`, `cpu` (model, arch, logical CPUs, sockets, cores per socket, threads per core, the SIMD it has), `memory_gb`, `gpu` (present, vendors, devices), `scheduler` (whether one answers here). Probed at most every five minutes; on a cluster this is the login node, a landmark, not where work runs.

> **Why the catalogue is the one thing this server persists.** An alphabetical slice of a module tree is worse than no list: a model that reads `abaqus … cmake` with no `cuda` in sight concludes CUDA is unavailable. A site's tree runs to thousands of entries and cannot be put in a context window, so it is indexed once under `<STATE_DIR>/platform/modules/` and *searched*. What `platform_probe` still reports about modules is only the volatile part — the ones loaded right now.
>
> **Freshness is a signal, never a clock.** The catalogue is rebuilt when a fingerprint changes: hostname, the *effective* `MODULEPATH` (after the site's init scripts), a depth-2 stat-hash of the modulefile trees, and the mtime of Lmod's own spider cache — which a site regenerates exactly when modules change. No TTL is consulted. The file is named per hostname, because `STATE_DIR` is per-workspace while a module tree belongs to a machine.
>
> **Nobody waits for the expensive tier.** Only the name-level pass (`module -t avail`, under two seconds) runs on the request path. Descriptions are filled in behind the user: Lmod's `spider` where it exists — it is Lmod-only, and Tcl Environment Modules is never asked for it — otherwise a single-process bulk `whatis`. While that runs, results carry `catalogue.enriching: true`, so an empty description reads as *not yet known* rather than absent. A background pass whose signal moved while it worked discards its own result.
>
> **The digest.** Beside the catalogue, and independent of it, is the small set of stable, high-impact facts that *do* fit in a context window: host architecture and ISA, the cluster's compute-node *types* (architecture, CPU topology, memory, GPUs, aggregated by hardware signature), its partitions, and the toolchains present. This is what tells the agent that the compute nodes are a different architecture from the login node it is running on. It is returned by `platform_catalogue_status` and inside `platform_probe`; nothing puts it in the system prompt. Occupancy is deliberately excluded: it is volatile, `cluster_nodes` owns it, and including it would make the signature churn every few seconds.
>
> Two halves with two scopes. The host block is this machine and nothing else — a remote scheduler's login node is not where anything here is compiled. The cluster block is `hpc/cluster_reads` (see *What a cluster is made of* under `server_hpc`), the one builder every scheduler the workspace reaches is described by, so this host is read as the others are, Slurm degrading to `sinfo` as theirs does, and a Slurm or LSF arriving from a modulefile is found here too. Independent of the catalogue because the two have nothing to do with each other: built inside the module tree's enrichment, the digest reached nobody on a host with no module system, and nobody anywhere until the first `platform_search`.

## hpc/server_env.py

Purpose: **mutating** Python-environment management — the write-side counterpart to
the read-only environment *discovery* in `server_platform.py`. It exists to satisfy a
missing-module dependency when no existing environment already provides it (Tiers 2 & 3
of the **environment-resolution cascade**: Tier 1 = use an env that already has the
module; Tier 2 = install into an existing project/conda env; Tier 3 = create a fresh
env). Inputs are validated and shell-free (argv lists, no `shell=True`), and mutating
operations are restricted to paths that actually look like Python environments.

Tools (all declared `reversibility="recoverable"` → approval-gated, plus `non_batch` → always prompt, never batched; all plan-blocked):
- `env_pip_install(packages, python_executable="python3")` — install packages into an existing environment
- `env_pip_uninstall(packages, python_executable="python3")` — the cleanup for `env_pip_install`
- `env_create(name, kind="venv", packages=None, python_executable="python3")` — create a new venv/conda environment. New venvs land under `state_dir()/envs/`, not in the workspace (a venv is agent state, and one dropped in the repo shows up in `git status`); a new conda env's interpreter is resolved by asking `conda env list --json` where the env actually is, since `envs_dirs` is routinely configured away from `~/.conda/envs` on a cluster
- `env_delete(target, kind="venv")` — delete an environment created by `env_create`

> A bare `python`/`python3` resolves to the server's own interpreter; an absolute path
> must exist and be executable; anything else resolves via `PATH`. These tools declare
> registry-driven approval **scope** (package-set for the pip tools, env basename for
> create/delete) so an `always` grant narrows to those packages / that environment
> rather than the whole tool (see `POLICY.md` → Sensitive Tool Approval).

## external/server_system.py

Purpose: host-level runtime and resource inspection.

Tools:
- `system(op, ...)` — single read-only dispatch; set `op` to one of: `info`, `disk`
  (uses `path`), `cpu`, `memory`, `env` (uses `name`, allow-listed vars only), `uptime`.

> Compiling, running, validating, linting, type-checking, and testing code all
> go through the `bash` server: the agent invokes `gcc`/`gfortran`/`nvcc`,
> `python`/`node`, `python -m py_compile`, `ruff`/`pyflakes`, `python -m mypy`, `black`,
> and `pytest` directly with the exact flags it needs. Exec/compile commands are
> approval-gated and workspace-confined by the bash server. The client marks a written
> file *validated* when a successful bash validation command names it (see
> `POLICY.md` → Validation Policy), and a validation **guidance** nudge (strict/light, not
> off) steers the model to run those checks. Symbol navigation lives in `code_intel`.

## workspace/server_bash.py

Purpose: workspace shell access with command validation. Any command runs except a
short denylist; what governs the rest is the user's approval prompt plus path
confinement, with the no-substitution model kept load-bearing. This is also the
**text-search path**
(`grep`/`rg`) — there is no dedicated grep tool; a leading `grep`/`rg` classifies
read-only, so it needs no approval and feeds the same discovery signals a tool would.

The server holds the tools and the validation call. Running a command — its environment, the blocking run with its cap and divert, the result it reports, the detached launch — is `workspace/bash_exec.py`; a job's directory and how a read of it is answered are `workspace/bash_jobs.py`; the Slurm jobs a command started without showing it are `workspace/bash_batch_jobs.py`.

Tools:
- `bash_run` — takes `background=True` for a run that does not fit the 120 s cap (see
  *Detached runs* below).
- `bash_job(op, job_key, run_dir="")` — read-only handle on a detached run: `status` (its state),
  `output` (the tail of its log, with the state), `list` (every job this host knows).
  A reply naming a run still going carries `background_jobs` — a watcher handle per live
  run, so a client that lost its watchers can put them back by asking. Plural, never
  `background_job`: that key means *this call launched it*, which would make the row a
  run and, on a client with no watcher, something to wait out in-turn. A read is neither.
  It declares no capability for this; what the client recognises is the payload's shape.
  `run_dir` names where a run's files are when a bare handle does not reach them: a
  **sub-agent's** run, handed over when the child ran out of time. A job directory is
  derived from `MIMIR_SESSION_ID`, and a child's session is stored under its parent's, so
  the parent's handle resolves to nothing there — which the job layer reports as `unknown`,
  a terminal state, so a parent would announce a healthy build as lost on its first poll.
  Admitted by containment rather than by a new concept: the directory must resolve inside
  the reading session's own state directory, be named like a job, and sit under a `jobs/`
  parent — which grants exactly this session's runs and its children's, and refuses a
  sibling conversation's however well formed. Read-only ops only; stopping another
  session's run is not in scope, so `bash_job_stop` does not take it.
- `bash_watch(pid, what="", log="")` — **adopts a process already running**, the counterpart of a launch for work no tool call owns: something a script backgrounded, a `nohup` of the user's. Tracking is the record a launch writes, so such a process has none — nothing polls it, no wake is owed when it ends, and it does not hold the workspace's server open while it runs. This writes the descriptor after the fact (`meta.json` with the pid and its `/proc` start time, marked `adopted`) and returns that handle under the **plural** `background_jobs` key, like `bash_job(op="status")` and unlike a launch: see `cluster_watch` above for why an adopter must not answer with the singular key. Refuses a pid that is not running, which is also the check: a descriptor for a process already gone reads as live until something looks. What it cannot give is a *status* — the exit-code traps are installed by the launch and cannot be added to a running process — so the end of an adopted job is `unknown`, and its note says why rather than reporting the absence as a killing. `log` is recorded as an output target, not confined: nothing here opens it, and a job writing to a scratch filesystem is the ordinary case. For a Slurm job use `cluster_watch` instead — a job id is not a pid, and its liveness lives in a controller.
- `bash_job_stop(job_key)` — signals the job's whole process group (TERM, then KILL
  after a grace period), so a build does not leave its compiler running.
- `report_verdict` — the model's reading of what a run's output showed (`judge`
  capability). It executes nothing: the client's observer settles the run it names on the
  blackboard (see POLICY.md → *Validation Policy*). It lives here because a verdict is
  owed by a run, and where nothing can be executed nothing needs judging.
  Four values: `pass`/`fail`/`unknown` read what a green run showed; `blocked` re-imputes a
  **red** one from the change to the environment (a build to configure, a package, a dataset,
  an allocation). It never makes the run green — it stays reported as not completed — it only
  stops it being charged as a defect. Unclaimed, a red exit drives the repair ladder as before.
  It judges what a run's output showed and nothing else: an optimisation run the ratchet
  left to the agent is judged in its own server, with `proxy_judge`.

### A script that reaches Slurm (`bash_batch_jobs.py`)

`./submit.sh` names no scheduler on its command line, so a validator cannot tell it from a build. Its jobs are found by what it leaves: the ids it prints (`Submitted batch job N`, `srun: job N …`, `salloc: Granted job allocation N`, LSF's `Job <N> is submitted`), else, when the file it executes names `sbatch`, `srun`, `salloc` or `bsub` or a process of the run is running one, what entered the queue during its run and while no other session ran a command (`cluster_site.queued_submissions`, `shell_activity.submitted_by_this_session`). `--parsable` and an `srun` granted at once print no id, which is why the queue is read. The processes are read from the run's session (`processes.session_argvs`), since a script's `exec ssh "$FRONTEND" "srun …"` shows its host nowhere else: the `ssh` argv holds the value the variable took. Candidates are looked up on every known scheduler, on the hosts the command `ssh`es to and on those its processes reached, and a host that knows the job joins the inventory. An id already recorded, or a job already over (an old log `cat`ed back), is left out.

A job found is filed as a submission (`cluster_site.record_job_dir`, not adopted), so `cluster_cancel` takes it and it is never reported as unwatched. A detached run keeps one handle: `bash_jobs.state` overlays its jobs (`follow`), the run stays going while any of them is, and reports `job_id`, `scheduler`, `nodes` and `partitions`, which is what the panel places and labels a run by, so the pid gives way without a change to the client. It ends on the worst word of its process and its jobs, each job settled on disk; a scheduler that does not answer gives an empty state, which the watcher retries and gives up on as unknown. `bash_job_stop` cancels the jobs first. Each filed job carries the shell handle in `watcher.json`, and `jobs_on_disk` reads a shell job as live while one is open, so a restart finds one run, not an ended script and a stray job. A blocking run has returned by then: it hands its jobs over as `background_jobs` (`hand_over`).

### Detached runs (`bash_jobs.py`)

`bash_run` blocks its turn and is capped at 120 s — the right shape for a search, a
test suite or a short build, and the wrong one for a dependency tree that takes two
hours to compile. `background=True` spawns the same **already-validated** command into
its own session with its output redirected to a log, and returns a handle immediately.

Every run goes through the launcher now, detached or not: a blocking call starts a job
and waits on it, polling the handle it got back. What that buys is output on disk
rather than in a pipe nobody is left to drain — so a run stopped at the cap still
reports what it printed (it is stopped exactly as before; only the bytes are kept), and
one the user detaches mid-flight keeps everything it has already done.

A long finished run comes back as its **beginning and its end**, cut on whole lines, with
the middle replaced by a marker that gives the bytes left out. The beginning holds the
first error; the end says how the run finished. With the beginning alone, the model piped
every build into `tail`, and a pipe holds the output back until the build ends, which hid
its progress from the user. A run still going returns its tail instead. Every status op
of a running job — `bash_job`, the Slurm status tools, the proxy's — also carries
`log_tail`, its last five lines, which the client watcher scans for alert signs.

That last hazard is now handled rather than only discouraged. A job's log is the
pipeline's own output, so `make | tail -40` leaves it empty for the whole build and no
count can be read from it. When the command pipes a build tool into anything,
`build_progress.tee_command` splices a `tee` in ahead of the filter, writing a second
copy to `progress.log` in the job directory, and every progress read looks there
(`bash_jobs.progress_path`). The filter stays, so the output and the exit status are
what the caller asked for; `meta.json` records the rewritten command as
`effective_command` beside the one that was approved. Deciding this needs the pipeline's
shape, which is why `ParsedSegment` carries the separator that follows it — without it
`make | tail` and `make && tail log` read the same. The splice is textual, at the offset
`unquoted_pipe_offsets` gives: reassembling the command from shlex tokens would quote a
glob or a `$VAR` into a literal. A blocking run's
job directory is a scratch buffer, marked `ephemeral` in its `meta.json` and deleted
the moment the call returns; a detached one's is the handle itself and is never swept.

**Diverting a run in flight.** The user can move a still-running blocking call to the
background from its tool row in the UI. It cannot travel through the model — the agent
is parked awaiting this very call, and a steer is only drained at a step boundary — nor
through MCP, since the call itself is what the server is busy with. So it goes through
the shared state dir, like the approved-paths allowlist.

`shared/run_channel.py` is that channel, and it is generic. A tool that blocks
publishes the run it is waiting on in `<state_dir>/runs/<channel>/current.json`; the
client, through the same module, names it back in a `divert` file the wait loop
consumes on its next tick. The channel is the blocking tool's own registered name, so
the client addresses it straight off the row being diverted — neither end spells the
other's name out, and one tool's request can never reach another's run. Two tools
publish today: `bash_run`, and `proxy_eval` for `op='run'`. Both declare the
`divertible` capability, which is what puts the control on the row; a tool that returns
as soon as it has submitted (`proxy_cluster`, `cluster_submit`) declares it and gets no
control, because there is no wait of its own to divert.

The process is left running, the result carries the work done so far plus the ordinary
`background_job` descriptor, and the existing watcher takes it from there. A shell
run's result carries **no** `returncode`: it has not produced one. This is the only
promotion there is — an explicit human act, never the clock.

**Saying what a run is doing.** `current.json` also carries a `phase` and, when the
work counts itself, a `percent`; the wait loop republishes both on every tick and the
client relays them to the row. For `proxy_eval` the phase comes from `phase.json`,
which the detached runner writes at the boundaries only it knows (which build of how
many, which case of how many, which replicate), and the percentage is read straight out
of `build.log` — the compiler prints it, and the runner is blocked inside the build for
its whole duration and is in no position to count anything. `procs.run_state` merges
both, so the blocking wait, `proxy_eval_status` and the detached watcher all learn it
from one place.

Backgrounding is a parameter on a command that has passed the same path checks and
denylists, which is why the `&` operator stays refused: detaching is the server's job,
not a shell operator the caller supplies. The job directory lives under the submitting
session's own state dir (`<STATE_DIR>/sessions/<sid>/jobs/`), which is a trusted read root
(`shared/paths/trusted_read_roots.py`), so the log is readable with the ordinary file tools while
the run is still going.

**Per session**, for two reasons. `bash_job(op='list')` enumerates this conversation's jobs
only, by construction: one conversation cannot read or kill another's. And a detached job's
directory is never swept, however old, so tied to a conversation it goes when the
conversation goes. Deleting a conversation whose jobs are still running therefore asks first
rather than taking the log of a live process with it. Slurm job directories live the same
way (`<STATE_DIR>/sessions/<sid>/hpc_jobs/`) — with the difference that a Slurm job
outlives its conversation, so `cluster_job_status` searches the sibling sessions read-only and
says which conversation a job came from: filed per session, never unfindable.

States — `running` (the process is alive), `done` (exited 0), `crashed` (exited
non-zero), `unknown`. The last is its own answer rather than a variant of the other
two: the process is gone and left no exit code, so it was killed from outside rather
than having returned, and reporting that as `done` would be the worst answer this
module could give. A signal death records `128+signum`.

**Who promises the resume.** The launch result says what was *started* — nothing more.
Whether anything is watching the job is the client's to know, and the client says so
itself, in the note it appends when it registers a watcher (see `CLIENT_DETAILED.md` →
*Background jobs*). This split is load-bearing: a server note that guaranteed a resume
it does not perform once produced five two-hour builds that finished into silence while
the model kept ending its turns on a promise nobody was holding.

### Scope of the sandbox (read this before trusting "confined")

Two mechanisms guard execution, and it matters which one does what.

**The approval prompt is the real control.** Every build/exec command is approval-gated —
not only the ones reaching outside the workspace. `python solver.py`, `make`, `./a.out`
and `pdflatex main.tex` all stop and ask, inside the workspace as much as outside. Nothing
runs that the user did not say yes to. That is a genuine checkpoint, and it is where the
user's control actually lives.

**The path validation is a narrower thing**: it governs the command the agent *writes* —
which program runs, and which paths it names. It says nothing about what that program does
once running. `python`, `make`, `gcc` and a workspace-local `./a.out` execute with the full
privileges of the account running MIMIR, so a script the agent wrote can read any file that
account can read, write anywhere it can write, and open a socket — none of which this
server sees. `make` runs a workspace Makefile, arbitrary shell by construction.
`python -c "open('/etc/passwd')"` passes every check documented below, because the path
never appears as an argument.

| Mechanism | Gives you | Does not give you |
|---|---|---|
| Approval prompt | A yes/no on **every** execution, in or out of the workspace | A review of what the code being run actually does |
| Path confinement | The checked command is the executed command; out-of-workspace paths surface for consent | Any constraint on a process once it has started |

Three bounds on the approval checkpoint, worth knowing before relying on it:

- **"Always" is scoped to the first two argv tokens** (`_scope_command_prefix`), so
  approving `python solver.py` forever does not cover `python other.py` — but approving
  `python -c "print(1)"` forever *does* cover any future `python -c <anything>`. That
  breadth is deliberate (an inline body should not spawn a new prompt per character), and
  it is the widest grant available from a single click.
- **Approving a command is not reviewing the code it runs.** `python solver.py` tells you
  the file name; the agent may have written `solver.py` seconds earlier.
- **The headless runner auto-approves everything** (`_install_approver` in
  `runner/engine.py`, unless a task asks for `approval="refuse"`), so in benchmark/eval runs
  neither mechanism asks anything. This is
  already flagged in the README's engine section — point it at trusted workloads only.

So: the user is in control of *whether* something runs, not of *what it does* once it
does. Constraining the latter needs isolation at the **process** level — namespaces,
seccomp, a container, bubblewrap — which is a different mechanism, not more rules in the
validator, and **is not implemented**. Run MIMIR under an account whose reach you are
comfortable with.

Approval / modes:
- **Plan mode** — only read-only discovery commands run. Build/exec commands, `module
  load`, and in-place writes (`sed -i`) are **blocked outright** (not approvable); they
  become available only after the plan is approved and the loop is in agent mode.
- **Agent mode** — read-only discovery commands run **unattended** (no approval prompt);
  build/exec and write commands are approval-gated.

The read-only vs write/exec decision is the client-side
`bash_classify.bash_command_is_readonly` (plan-mode gate in `plan_loop`, approval
exemption in `readonly_exempt`; see POLICY.md). The server still validates and confines
every accepted call independently.

### What this validation is, and is not

The user's control is the **approval prompt**, which the client puts in front of every
build or exec command, in the workspace as much as outside. The validation here governs
the command the agent writes — which program runs, and which paths it names — never what
that program does once running: `python`, `make` or `./a.out` run with the account's full
privileges, and `python -c "open('/etc/passwd')"` names no path at all. Constraining that
needs process isolation (namespaces, seccomp, a container), which MIMIR does not
implement. Read "confined" with that scope.

### What is refused, and why

Anything not named below runs. These four groups are refused because no approval
prompt could make them reviewable, and each rejection names the route that replaces it
— a refusal with no route is a dead end the model retries variants of. The sets live in
`shared/shell/syntax.py` (`DENIED_COMMANDS`) so both ends read the same list, and
`test_the_documented_table_is_the_denylist` fails if this table drifts from it.

| Group | Commands | Why | Instead |
|---|---|---|---|
| interpreter | `bash` `sh` `zsh` `ksh` `dash` `csh` `tcsh` `fish` `eval` `exec` `.` `command` `builtin` `sudo` `su` `doas` | runs a nested command the validator never sees, voiding segmentation and with it path confinement | write the command out; chain it; `./script.sh`; `source env.sh` |
| compound | `if` `then` `elif` `else` `fi` `for` `while` `until` `do` `done` `case` `esac` `select` `function` `coproc` `{` `}` `[[` `]]` | its body would be read as commands headed by keywords, judged as nothing they are | a chain (`&&`, `||`, `;`), or a script file run by path |
| destructive | `shred` `dd` `mkfs` `fdisk` `parted` `swapoff` `mkswap` | destroys data outside anything a command line can review | `rm` is available and confined |
| cluster | `sbatch` `salloc` `scancel` `bsub` `bkill` | a second submission route would produce jobs nothing tracks | the typed HPC tools, which return a tracked job handle, on Slurm and LSF alike |

Refused in every spelling, including by absolute path and behind a wrapper
(`timeout 5 /bin/sh -c x` is refused on `sh`).

Three shapes are refused before any command is read, since the words bash would run are
not the ones checked: a substitution (`$(…)`, backticks, `${…}`, `<(…)`), a heredoc, and a
brace expansion outside quotes (`{a,/etc/passwd}`, `{1..3}`). A path operand built from an
expansion (`$HOME/x`) is refused for every command that takes paths, known or not, when
the command has a `$` or a backtick outside single quotes. A glob part that could match
`..` (`.*`, `.?`: bash before 5.2 lets it) is confined as the parent it may name.

### Wrappers are unwrapped, not denied

A command whose argument list *is* another command — `timeout`, `nohup`, `env` (its
`-S` string split as env splits it), `xargs`, `stdbuf`, `nice`, `ionice`, `srun`,
`mpirun`, `mpiexec`, `time`, `setsid` and the negation `!` — is stripped by
`shell.vocabulary.unwrap_argv` before anything reads the head, recursively and depth-bounded.
So `timeout 60 pytest -q` is validated, classified and credited as the pytest run it is,
while `timeout 5 nohup bash -c x` is refused on `bash`. Two tests hold the line:
`test_a_wrapper_is_unwrapped_never_denied` (the sets are disjoint, and every
wrapper × interpreter pair unwraps to the interpreter) and
`test_a_wrapper_cannot_smuggle_a_refused_command` (the behaviour end to end).

### What a command's category still decides

The taxonomy in `shared/shell/syntax.py` is not a gate — it is what the client's
classifier reads to decide approval and plan-mode availability.

| Category | Commands | Plan mode | Approval |
|---|---|---|---|
| `neutral` | `pwd` `echo` `printf` `which` `basename` `dirname` `realpath` `df` `true` `false` `:` `printenv` `export` | ✅ | ❌ |
| `read` | `cat` `head` `tail` `nl` `sed`◆ `wc` `cut` `sort`◆ `uniq` `comm` `tr` `fold` `column` `cksum` `md5sum` `sha256sum` `stat` `file` | ✅ | ❌ |
| `search` | `grep` `rg` | ✅ | ❌ |
| `inspect` | `ls` `find` `du` | ✅ | ❌ |
| `chdir` | `cd` | ✅ | ❌ |
| `env` ◆ | `module` `pip` `pip3` `conda` `conda3` `mamba` `mamba3` | query only | on mutation |
| `write` | `mv` `cp` `mkdir` `chmod` | ⛔ | ✅ |
| `exec` | the compilers (`gcc` `g++` `gfortran` `clang` `nvcc` `mpicc` …), the build drivers (`make` `cmake` `ninja` `meson` …), the runners (`python` `python3` `java` `node` `pytest` `ctest`), the checkers (`ruff` `mypy` `pyflakes` `black`), the TeX engines, and `source` | ⛔ | ✅ |
| **unplaced** | **everything else** (`git`, `rm`, `curl`, `tar`, `awk`, …) | ⛔ | ✅ |

The last row matters most: a head no group places classifies as `UNKNOWN`,
which is read as a **run** — never plan-safe, never approval-exempt, owing a verdict, and
with its path operands still extracted so they are confined and prompted for. Widening
what bash accepts therefore widens what the user is *asked* about, not what slips
through. A parity test (`test_no_classified_command_is_one_the_server_refuses`) fails if
a group names a denied command, or if a category disagrees with how a call to it is
gated. The platform servers below are the only source of hardware and toolchain facts,
queried on demand rather than injected.

`printenv` and `export` are `neutral` because their arguments are words (`VAR=value`), not
paths, and neither can run a command; an `export` holds only for the rest of the one chain,
which is fresh per call. `source` is filed `exec` because it *runs* the file it reads — see
the interpreter note below for why it is the one runner that is allowed.

A Makefile recipe is effectively arbitrary execution, but no shell-injection vector.
`chmod` is a write of a file's *mode* rather than its contents, and it is allowed for one
reason: running a workspace script by path (`./build.sh`) is already supported, but a
script arriving without the x bit — a fresh checkout, or a file the agent just wrote —
left no allowed command that could grant it, so the agent dead-ended on "Permission
denied". It grants no new *kind* of power: `python f.py`, `make` and a compiled `./a.out`
already execute workspace code. Note that `black` rewrites the file it formats yet is
filed `exec`: approval and plan-mode
gating are already right for it, and its operand is credited as *validated* by
`bash_validation_scan` — a mixed write/exec kind for a single tool would buy nothing.

### ◆ What shifts a command out of its category, per call

| Trigger | Effect |
|---|---|
| `sed -i` / `--in-place` / `-i.bak` / `-ni`, `sort -o FILE` | `read` → **write** (approval, blocked in plan mode) |
| `> f` or `>> f` on any side-effect-free command | → **write**, operand = the target |
| `< f`, `2>&1`, `2>/dev/null` | nothing — kind unchanged, still plan-safe |
| `module load` / `add` vs `avail` / `list` / `show` / … | mutation vs query |
| pip/conda `list show freeze check inspect info help` vs anything else | query vs mutation (the network queries `search`/`index`/`download` count as mutation: a plan is drafted without reaching the network) |
| an unknown `module`/pip/conda sub-command | assumed to mutate (the server refuses it anyway) |
| **chain rule** | one non-read-only segment makes the *whole* call non-read-only |

### Refusals that are not re-categorisations

Refused whatever category the head belongs to:

| Refused | Because |
|---|---|
| shell interpreters — `bash`, `sh`, `eval`, `sudo`, `.` | they nest a command the validator never sees |
| unreachable write/exec flags — `find -ok/-delete/-fprint*`, `rg --pre/--search-zip/-f`, `grep -f` | the operand walk cannot reach the target. A write flag whose target *is* visible is confined instead |
| a nested `-exec CMD` whose head is not read-only | its operands include `{}`, whose expansion nobody can resolve |
| TeX shell-escape / `write18`, every spelling | it runs a command out of a document |
| env managers' `run` / `execute` | they nest an arbitrary command. Install, create and remove run under the approval prompt instead |
| a path, write-flag value or redirect target outside the workspace and unapproved | the sandbox boundary |
| `$VAR` in path or redirect position, heredocs, backgrounding, substitution, subshells | the path checked would not be the path used |

Each rejection **names the route that replaces it** and never points at a tool to call:
the payload answers a *shell* call, so any "call X instead" pointer reads as one more
shell command to try — which is how an agent ends up running the name of an MCP tool.
`test_every_denied_command_names_the_route_that_replaces_it` holds every denied name to a
non-empty hint.

The detail behind each row:

- flags whose write/exec target the operand walk cannot reach: `find
  -ok/-okdir/-delete/-fprint*/-fls`, `rg --pre/--pre-glob/--search-zip/-f`,
  `grep -f`. A write flag whose target *is* visible is confined instead of denied — see
  `WRITE_VALUE_FLAGS_BY_CMD` below.
- a **nested** command (`find … -exec CMD {} \;`) whose head is not read-only. `-exec`/
  `-execdir` are *not* on the flag denylist: `parse_segments` lifts the payload into its
  own `ParsedSegment` (`nested=True`), consuming the `;`/`+` as a terminator rather than
  mis-reading it as a chain separator, and the nested command is then judged on its own
  head against `READONLY_NESTED_COMMANDS` (derived from `READ_COMMANDS | SEARCH_COMMANDS |
  INSPECT_COMMANDS | NEUTRAL_COMMANDS`, never re-listed). So `find . -name '*.py' -exec
  grep -l PATTERN {} \;` runs, while `-exec rm/python/chmod/mv` stays refused — a nested
  command's operands include the `{}` placeholder, whose expansion no caller can resolve,
  so a nested *write* targets paths that cannot be checked. Because the split happens in
  the shared parser, the nested segment inherits the ordinary operand confinement **and**
  the client's out-of-workspace gate for free (`find /etc -exec cat {} \;` still refuses).
  This grants no new power: `python f.py` is directly invocable anyway, and read-only
  fan-out keeps a working spelling.
- TeX shell-escape/`write18` in every spelling (plus `bash_exec.safe_env` pinning
  `shell_escape=f`, `openout_any=p`, `openin_any=p`).
- env managers: `run`/`execute` only — they nest an arbitrary command. Install,
  uninstall, create, remove and config all run under the approval prompt; every
  `module` sub-command does too.
- any path operand, write-flag value or redirection target outside the workspace and not
  approved; a `$VAR` in path or redirection-target position; a heredoc; backgrounding;
  substitution; a subshell; every shell interpreter and generic runner.

Approval nuances: `bash_run` is `SENSITIVE` + `NON_BATCH`, so it is never queued for
end-of-turn batch review; an "always" grant is scoped by `_scope_command_prefix` to the
**first two tokens** (`pip install`, `gcc solver.c`) for the session; the headless runner
auto-approves everything.
- **Shell interpreters** (`bash`, `sh`, `eval`, `sudo`, `.`) are permanently excluded —
  they nest a command the validator never sees. They get their own rejection message
  saying exactly that, so the agent stops looking for a wrapper instead of trying one
  spelling after another. Generic *wrappers* (`env`, `xargs`, `timeout`, `nohup`) are no
  longer among them: they are unwrapped, so what is judged is what they carry.
  `source` is the deliberate exception (filed under `exec`): its operand is a
  *file*, confined like any other path, so it nests no more than the already-allowed
  `./build.sh` — and unlike it, it sets the environment the rest of the chain runs in
  (`source venv/bin/activate && pytest`), which no other command can do. Only the
  readable spelling is offered: the `.` form stays refused.
- **No-ops** (`true`, `false`, `:`) are classified `neutral` so the capability probe
  `which pdflatex 2>/dev/null || true` is expressible; without them the chain is
  rejected on its last segment and the agent has no way to ask "is X available?".
- **A no-match is a result, not an error**: `grep`/`rg` exit 1 (no match) and `which`
  exit 1 (absent) with empty stdout are returned as `status: ok` with `matches: 0`.
  Reported as failures they read as broken commands and get re-run verbatim. A real
  failure (exit 2) stays an error. Only the *last* segment decides, since that is what
  bash reports — and a search piped into `head` exits 0 on empty output, so an empty
  stdout at exit 0 is treated as an empty search result too.
- **TeX is sandboxed twice**: every shell-escape/`write18` flag is denylisted at
  validation, and `bash_exec.safe_env` pins kpathsea's `shell_escape=f` / `openout_any=p` /
  `openin_any=p` so `\write18` stays off even if the site's `texmf.cnf` enables it.
- **Command chaining is allowed** (`;`, `&&`, `||`, `|`) — each segment is tokenized and
  validated independently, so one denied command anywhere rejects the call, and one
  non-read-only segment makes the whole call non-read-only.
- **Multi-line commands are accepted**: an *unquoted* newline is a command separator, so
  it is normalized to `;` before tokenizing and every line is validated on its own
  (never folded into the argv of the line above — that was the reason newlines were once
  refused outright). A newline *inside quotes* is data, so a multi-line `python3 -c "…"`
  body runs as written. A heredoc (`<<EOF`) is still refused: its body is not an argv.
- **Redirection is allowed, and its target is confined** — `> out.log`, `>> out.log`,
  `< in.txt` and the fd forms (`2>&1`, `1>&2`, `2>/dev/null`, `&>/dev/null`). A
  redirection target is a path operand written with an operator instead of a flag, so it
  is judged exactly like one: resolved with `realpath` against the segment's cwd (a `cd`
  rebases it) and required to be inside the workspace or a directory the user approved —
  `ls > /tmp/out.txt` is refused with the same "not approved" message as
  `cat /etc/passwd`, and the client's gate offers that path for approval. A target built
  from an expansion (`> $HOME/x`) is refused: the shell that expands it is not the one
  checking it. Backgrounding (`&`) and command/process substitution (`$(...)`,
  backticks, `<(...)`) remain rejected. A single pipe and shell globbing (`*.py`) are
  permitted.
- **Segmentation lives in `shared/shell/syntax.py`** (`parse_segments`), the same
  module the client's gate and classifier import — one tokenizer, so "where does this
  command end" and "is `out.txt` a write or an argument of `ls`" cannot be answered two
  different ways by the guard and the prompt. The server keeps only the *policy*: the
  denylist, the flag denylists, and confinement.
- **`module` (HPC Lmod) is supported**, every sub-command included: `load`, `unload`,
  `swap` and `purge` change this one subprocess's environment and nothing else, which
  the approval prompt covers. Since `module` is a shell *function*, the server sources Lmod init
  in the wrapper around the validated command, so `module load cuda && nvcc ...` works
  within one call; module args are gated by a strict regex and a curated `MODULE*`/`LMOD_*`
  env is passed through — that allowlist is `MODULE_ENV_PASSTHROUGH` in
  `shared/cluster/module_env.py`, shared with the platform server's catalogue build so the two
  cannot resolve different module trees.
- **The environment managers (`pip`, `conda`, `mamba`) are available**, scoped in the same
  spirit as `module`: query (`list`, `show`, `freeze`, `info`, …) and add (`install`,
  `create`, `env create`), never remove (no `uninstall`/`remove`/`clean` — the write with
  no way back), never `conda run` (it nests an unvalidated command, exactly what
  `bash -c` is excluded for) and never `config` (it persists settings past the session).
  Their *file* operands are confined like any other (`pip install -r req.txt` reads from
  the workspace, `/etc/req.txt` needs approval), but what an install writes lands in the
  target interpreter's site-packages — outside the workspace by construction. That is
  the point of allowing them, and it is the approval prompt that governs it, not a path
  check. Note the target: `bash_exec.safe_env` puts MIMIR's own interpreter first on PATH, so a
  bare `pip install` provisions *that* env. Client-side they classify as `ENV_DISCOVERY`
  (a local query — plan-safe) or `ENV_MUTATE` (install/create, and the network queries
  `search`/`index`/`download`), never `EXEC`.
- **Every command that takes a file operand has its paths confined** to the workspace
  root: the readers (`cat`/`grep`/`wc`/…), `sed` (whose `-i` writes in place, so an
  in-place edit cannot escape), both ends of `mv`/`cp`, and — equally — the whole
  build/execution group. An interpreter or compiler takes a file operand exactly as
  `cat` does, so `python /tmp/evil.py`, `gcc /tmp/x.c -o /tmp/x.out` and `pytest /etc/`
  are refused for the same reason `cat /etc/passwd` is; a workspace-local binary's own
  operands (`./solver.out /etc/secrets`) are checked too. `tr` is exempt: it reads stdin
  only and its args are character sets. The neutral words (`echo`, `printf`, `which`, …)
  are exempt too: their args are text. A script written line by line with `printf` was
  refused because a quoted line starting with `/` was judged as a path. A redirection
  target is still confined, whatever the command.
- **A flag value is confined when the flag *writes*, and only then** — `WRITE_VALUE_FLAGS_BY_CMD`
  in `shared/shell/` (`gcc/g++/gfortran/nvcc -o`, `javac -d`, `sort -o/--output`,
  `ruff --output-file`, `pytest --junitxml`, `mypy --cache-dir`, `cmake -B`, the TeX
  `-output-directory`/`-jobname`, …), in **both spellings**: separated (`-o out.o`) and
  glued (`-oout.o`, `--output-file=out.txt`). This closed a real asymmetry — the
  separated form parsed as a positional and was refused, while `gcc a.c -o/tmp/x.out`,
  `ruff check --output-file=/tmp/r.txt` and `pytest --junitxml=/tmp/j.xml` wrote outside
  the workspace with no prompt. Read flags stay deliberately unconfined: `-I/usr/include`,
  `-L/usr/lib`, `-Wl,-rpath,…`, `-lm` and `-m pytest` are how any real build finds its
  system headers and libraries, and confining them would refuse every HPC compile.
  Writing outside the workspace is what needs the user's approval; reading a system
  header is not.
- **Operand extraction is command-family aware**, because "every non-flag argument is a
  path" is wrong for the families that take text first: `grep /etc/passwd notes.txt`
  searches for a *string* and opens nothing, so the leading pattern (and a `sed` script)
  is skipped. The files are not: `grep foo /etc/passwd` and `sed -n 1p /etc/passwd` stay
  refused, and `-f/--file` (patterns read *from* a file) is denylisted on both engines
  rather than merely confined — its operand sits in flag-value position, exactly where
  the pattern-skipping rule stops looking. (`stat`/`file` are reads for the same reason:
  they open the file they are given, unlike the metadata words `pwd`/`which`/`df`.)
- **A path built from a shell expansion is refused, not guessed at.** Expansion happens
  in the child shell, whose environment is not the one doing the checking — and a chain
  can change it mid-flight: `module load cuda && cat $CUDA_HOME/version.txt` checked as a
  harmless relative path (`CUDA_HOME` unset in the server) and then read from the module
  tree at runtime. The command that runs must be the command that was checked. Only
  *path position* is affected, so `gcc -I$CUDA_HOME/include` and `echo $HOME` still work.
- **Confinement is a prompt, not a wall.** A refused path names *approval* as the way
  forward, because that is an action the agent can take: the client's out-of-workspace
  gate surfaces every path a command names (see POLICY.md) and a grant reaches this
  guard through the shared sidecar, so an approved `cat /data/runs/log.txt` runs.
- **One source of truth for "which tokens are paths"**: `shared/shell/syntax.py`
  holds `EXEC_COMMANDS`, `PATH_INSENSITIVE_COMMANDS`, `normalize_path_arg`,
  `segment_path_operands` and `cd_destination`, and is imported by this guard *and* by
  the client gate. This guard confines what that gate prompts for; two copies would
  fail silently in both directions — a path the gate misses cannot be granted, a path
  this guard misses is never gated. Confinement is the *default* — `takes_path_operands`
  is true for everything but the listed no-ops — so a command nobody classified has its
  operands confined too, which is exactly the one that most needs it (asserted in
  `test_server_contracts`). `EXEC_COMMANDS` is the union
  of four declared by *effect* — `VALIDATOR_COMMANDS`, `BUILD_COMMANDS`, `RUN_COMMANDS`,
  `ENV_SETUP_COMMANDS`, mapped by `EXEC_EFFECTS`. The sandbox treats all four alike; the
  split exists because what a green exit *proves* differs, and the client's evidence
  layer must not have to guess it (see POLICY.md → *Validation Policy*).
- **There is no `working_directory` argument.** Every call starts at the workspace root;
  `cd` moves within it and holds for the rest of that call (`cd sub && pytest t.py`),
  but each call is a fresh subprocess so it does not carry over. One way to say "where",
  not two — a second base was only ever a second thing to keep confined.
- `cd`'s target is confined like any other path, **and it rebases the confinement of
  every later segment** — the base directory is threaded through the segment loop,
  because validating each segment against the *initial* cwd made both halves of
  `cd /etc && cat passwd` look individually fine while the chain read outside the
  sandbox. A `cd` that stays inside the workspace prompts for nothing; the command that
  follows it decides.

## agent_state/server_spawn_agent.py

Purpose: delegate a self-contained sub-task to a **fresh** `MimirAgent` that runs to
completion and returns its answer, so the orchestrator can fan work out instead of
carrying every intermediate step in its own context.

The server holds the two tools; the sub-agent itself is the `agent_state/subagent/`
package:

| Module | What it holds |
|---|---|
| `caller.py` | what a call says about its caller (approval mode and "always" grants, model, grantable tools, the user's rung) and what follows from it: the grant refused, the budget, the model |
| `limits.py` | the budgets, the blocking wait, the step and token ceilings |
| `run.py` | `ChildRun`: the thread and loop a child runs in, the wait, the budget guard, the reply |
| `build.py` | the child agent built, configured and driven; its session card, and its session journal (`transcript.jsonl`, written by the client's `session/journal.TranscriptLog` as a conversation's is: the task, every event, the answer) |
| `brief.py` | what the child is told about its task |
| `outcome.py` | what the end of a run says: finished, stopped on its budget, abandoned, and where it got to |
| `jobs.py` | the table of detached children and the slots that cap how many run |
| `worktree.py` | the copy of the repository a working child gets |
| `output.py` | its events forwarded to the caller, the heartbeat, the activity log |
| `human.py` | its questions and approvals relayed to the delegating session |
| `watcher.py` | `ChildWatcher`, the watcher of the runs it detaches |

Tools:
- `spawn_agent(task, context="", tools=[], max_steps=30, time_budget_secs=600, model="", continue_from="", root="")`
  — spin up a child agent, run it, return its answer. `context` is prepended to the task
  prompt.
  - `model` — empty means the caller's model. The client sends it with every call, in
    the request `_meta` (`mimir/model`), so a `/model` switch mid-session reaches the
    child; the server's environment was frozen at spawn and is only a fallback.
  - The caller may name another model **the endpoint serves**. At start-up the server
    asks the backend once for its served models (`served_model_info()`, i.e.
    `/v1/models`) and renders them with the model catalog
    (`agent_state/model_catalog.py`) into the description of `model`. It is rendered once,
    so the tool list stays prefix-stable for the session.
  - A model the endpoint does not list, or one the catalog marks `"delegable": false`,
    is refused with the list of usable ones. There is no fuzzy matching.
  - The result carries `model`, the model the child ran on.
  - **The user's setting decides what may be handed over at all** — `explore` or
    `build` (`config.constants.SUBAGENT_LEVELS`), sent per call in the request
    `_meta` (`mimir/subagent_level`). At `explore` the grantable table holds nothing
    that writes. There is deliberately no rung in between: sub-agents editing one
    shared tree overwrite each other in silence, so a child that writes gets a copy of
    the repository or it does not write.
  - **A child granted a writing or running tool works in a git worktree of its own**,
    created before it starts, on branch `mimir/<child>`, under
    `<root>/mimir-worktrees-<uid>/<repo>-<hash>/<child>` (`worktree.copies_dir`: the hash of
    the repository's real path keeps a project and its clone of the same name apart, so
    the sweep of one never judges the other's copies). The repository is the workspace's,
    or with `root` the one holding that tree (a proxy living elsewhere, whose axis the
    child forks there; refused for a child that does not write and beside
    `continue_from`). The descriptor says where the child works, the tree's place in the
    copy (`subdir`, `worktree.work_tree`), and the proxy store it shares (`store`: that
    tree's `proxy_bench/`, else the caller's), which its servers are given as
    `MIMIR_PROXY_BENCH_DIR`. The root is `MIMIR_SUBAGENT_COPIES_DIR`
    (`mimir.subagents.copiesDir`), else `$SCRATCH`, else `$TMPDIR` or `/tmp`: a disk the
    compute nodes see, so a child's Slurm jobs can read their copy, and not the
    workspace or the state dir (a root under quota cannot hold a checkout plus what a
    build writes). The per-user directory is made `0700` and refused when it is a symlink
    or someone else's (`state_paths.ensure_private_dir`, the scratchpad's own check): under
    `/tmp` or a project's scratch, one made first at our name would hand its owner the
    child's code. Deliberately not the scratchpad either (writable without approval,
    which would take the child's edits out of the approval layer). A child granted a
    `CLUSTER_SUBMIT` tool is told to submit from its copy, and, when the copy fell back
    to the local temp dir, that its jobs cannot read it. On a clean
    run MIMIR commits the work to the branch and **keeps the copy**: the branch carries
    the code, the copy carries the build tree, which git never had and which the axis
    paid its compile for. Git refuses to check out a branch a copy holds, so the result
    says to merge or cherry-pick it rather than leave the caller to read a git refusal.
    Several optimisation axes run this way are put together by `proxy_merge`, which the
    caller runs itself on a branch of its own in its workspace, or in sub-agents' copies
    when several combinations are compared at once (the proxy-merge skill).

    **A branch that carries nothing is dropped**, and the test is the commit the copy
    was cut from, recorded at creation — not `git branch -d`, which asks whether the
    branch is merged into whatever HEAD is *now* and so keeps every empty branch as soon
    as the main tree moves on. The copy is detached first (git will not delete a branch a
    worktree holds) and the report only says the branch went if it went.

    **A copy goes one way only**: whatever it holds is committed first, then the
    directory is removed. The copy most worth reclaiming is the one a failed run left,
    and that is exactly the one whose work exists nowhere else.

    Two rules reclaim them, because one registry is not enough:
      - *Per session, at creation.* A session keeps `SUBAGENT_WORKTREES_KEPT` (3)
        finished copies plus the one being made, read off the sibling cards. Only copies
        still on disk take a place, and "still running" is read off the **pid** on the
        card — a server killed mid-run leaves a card saying "running" for ever, and
        taking that at face value would exempt its copy from reclamation.
        Nor does a copy whose child has a Slurm submission still unsettled among
        its session's Slurm records (no terminal state, younger than `MIMIR_SLURM_STALE_AFTER`):
        the job reads and writes that copy after the child has ended.
      - *Orphan sweep, also at creation.* The cards live with the session, so deleting a
        conversation takes the registry and leaves the copies. Each copy therefore also
        carries a **marker** beside it (never inside: `git add -A` would commit it),
        written before the copy is handed over and naming its session and pid. A copy is
        an orphan when its owner is gone **and** its card is gone — either alone is a
        copy merely between states. One with no marker predates this and is judged by
        git: a directory `git worktree list` does not register is nobody's copy.
    The card names the copy from the moment the child starts, not only when it ends:
    a server killed mid-run never writes the ending, and a card naming no copy is one
    neither rule above ever reads.
  - **`continue_from` carries an earlier child's axis on** (`worktree.continue_worktree`).
    It names a sibling's session (`sub-…`); the new child works on **that branch** — in
    that copy while it stands, so the build tree and whatever the earlier child left
    staged are there, else in a fresh copy checked out from the branch (a reclaimed copy
    was committed before it went). One axis stays one line of commits: nothing to
    reconcile between two branches, and git's one-branch-per-worktree rule is never hit.
    The child gets `brief.CONTINUE_BRIEF` in place of `COPY_BRIEF` (the earlier task,
    its handoff, how to read what it left) and its checklist, copied into its own
    session. Refused, with the reason, when the earlier child is still running (its
    card is live: one stopped on its budget finishes its step first), when its branch is
    already being continued (by a live card, or within this process from the moment the
    call resolves it until the child's thread ends — `_CONTINUED`), when it has no
    branch (it changed nothing), when the branch is checked out somewhere else, and when
    the call grants nothing that writes. The repository is the one the copy was cut from,
    as the card records it. A card naming no copy (its child killed before the card did)
    is resolved through its marker, found under whichever repository's copies hold it. The two cards say so (`continues`,
    `continued_by`), and reclamation skips a copy any live card holds, whichever older
    card also names it.
  - **What the child reports, it reports in the repository's names.** `files_read` and
    `files_written` are made relative to the copy before they go back, as
    `files_changed` always was — a caller quoting `/tmp/mimir-worktrees-…` as evidence
    cites a path that means nothing in the repository.
  - `tools` — the tools the child gets, named from the caller's own list. **The caller
    cannot grant what it does not have**: the client sends what it may hand over with the
    call, in the request `_meta` (`mimir/grantable`, a `{tool: owning server}` table built
    by `policy.toollist.grantable_tools`), together with its mode
    (`mimir/mode`). A name outside that table is refused with the list of what is in it;
    no table at all (an unknown caller) grants nothing.
  - **Empty `tools` is reconnaissance**: the servers in `capabilities.explorer_servers()`,
    in a **read-only mode**, which is what makes it read-only — the mode strips every
    `PLAN_BLOCKED` tool and gates the dual-use shell at call time. The child is briefed to
    answer with a conclusion citing files, symbols and line numbers rather than the
    contents it read; the caller delegates precisely to keep those out of its window.
  - **Named tools decide the rest.** The child connects only the servers those tools live
    in, then *prunes* its registry to the grant (`build._prune_tools`): connecting a server
    brings its siblings, and an unpruned grant would be approximate. It runs in `agent`
    mode when at least one granted tool is `PLAN_BLOCKED` or `PLAN_READONLY` — without the
    second, a child given the shell to build with could not run the build — and is briefed
    to end with a HANDOFF rather than stopping mid-air.
  - `time_budget_secs` — the wall for this run, a hard cap, clamped to
    `[SUBAGENT_MIN_BUDGET_SECS, the rung's budget]`: 1 h for reconnaissance
    (`SUBAGENT_EXPLORE_BUDGET_SECS`), 8 h for a working child
    (`SUBAGENT_WORKING_BUDGET_SECS`). The child is told how long it has, in the brief.
  - `background=True` **detaches the child**: the call returns a `background_job`
    descriptor at once, the caller carries on, and the client's watcher resumes it with
    the answer when the child lands — the same machinery a detached shell command uses
    (`query_engine/jobs/background.py`, `worker.jobs` (the job watcher)), so nothing in the client
    knows this kind of job from that one. The descriptor's `status_op` and `summary_op`
    both point at `subagent_job`; the dispatch guard then refuses the *status* question
    (the wake answers it) while allowing the *result* one, which is progress.
  - Each child gets a **session of its own**, `sessions/<parent>/subagents/sub-xxxxxxxx`,
    passed to the servers it starts as `MIMIR_SESSION_ID` through `agent.server_env`
    (merged by `integration/server_manager.connect_server`). Its todo list and its
    scratchpad are therefore its own — which is what makes the checklist tools grantable —
    and several children working in parallel cannot collide. It leaves a `subagent.json`
    card next to them for the sub-agents panel, and the whole thing goes when the parent
    session is deleted.
  - **A child watches its own detached runs.** A front-end lends its agent a host
    (`core.ports.AgentHost`: a person, a watcher, a steer channel); the WebSocket
    worker lends one to the agents it owns, and a child's agent is built here, so it is
    lent its own; polled
    in-turn instead, a child would sit on a step until a build finished rather than
    prepare the next one. `watcher.ChildWatcher` is the watcher — the engine's `RunWatcher`, as
    the conversation's is, delivering to the child, check-ins included (`checkin_steer`: a run
    going wrong is heard while it runs, not when it ends) — on
    the loop `asyncio.run` creates for the child's thread — the only window in which
    `get_running_loop()` can hold one. The resume is a **steer**, not an event: a child
    has no `out_q` and no event bus, and no turn loop to submit to, so a finished run
    reaches its reasoning through its host's `steer` at the next step boundary, in the
    words `jobs.wakes.wake_text` writes for every wake in the system. Two threads, two
    methods: `handover()` is the only one a caller on another thread may use and cancels
    nothing, while `close()` does the cancelling from the child's own `finally` — a task
    still polling when `asyncio.run` returns is the one way the thread can be left
    hanging. The child runs in the spawn server's process and the drawer is drawn by the
    client's, so every time a run is taken on, polled or let go the watcher writes what it
    holds (`RunWatcher.watched_runs`, its origin filled in) to `runs.json` in the child's
    session directory; `handover()` and `close()` empty it, so a run is shown once, as
    the parent's, after it changes hands.
  - **A run it cannot finish is handed to the parent.** Whatever is still in flight when
    a child ends — out of time, or simply answered first — is published on its result
    under the **plural** `background_jobs` key, which is what has the client adopt it for
    the caller rather than read it as something this call launched. Each descriptor
    carries the run's own directory, and this is a correctness precondition rather than a
    convenience: a bare job key resolves against the *reading* session, and a child's run
    is not there, so the parent would read "no such job" as `unknown` — terminal — and
    announce a healthy build as lost seconds after adopting it. The alternative,
    `bash_watch(pid)`, works but loses the exit code: the trap belongs to the launch and
    cannot be added to a running process. A child killed outright publishes nothing, and
    is picked up instead by `session/jobs_on_disk`, which walks `subagents/` for exactly this.
  - **A child that outlives its caller is stopped.** The child runs on a thread of its
    own that nothing can kill, so a budget that expires would otherwise leave the thread
    spending model calls on an answer nobody reads. The timeout branch sets the agent's `turn.cancel_flag` — the same cooperative flag the WebSocket worker uses
    to interrupt a turn — and marks the card `abandoned`, which outranks `finished` even
    when the thread does reach a clean result. The card's four terminal states are
    therefore `finished`, `abandoned`, `failed` and `unknown`. The line handed back to
    the caller says not to spawn the same task again unchanged: told only to use a fresh
    sub-agent, it respawned the task verbatim and spent a second full budget on it.
  - **A silent gap is accounted for.** A step is not one model call: an empty turn is
    retried, a nudge is answered, a checklist refresh re-asks — each up to the child's
    8192-token per-step ceiling (`SUBAGENT_ANSWER_TOKENS`), none of them a tool call.
    The activity log recorded only tool calls, so a child spending four minutes that
    way was, from the panel, indistinguishable from one that had hung. `compact_event`
    now forwards the loop's notices as `nt` rows — the id and its fields, a string
    clipped to 160 chars like every other field — which the panel words with the
    thread's own table (`notices.ts`) and renders recessed between the tool rows. The token and diff streams still do not travel: those are per-token,
    this is per step.

- **Reaching the user.** A child whose delegating call is still open gets its
  approvals and its questions routed to the person, through that call's MCP session
  (`_install_user_channel`). Two rules are enforced rather than hoped for: the cards
  are shown **one at a time** (several children asking at once is a pile nobody can
  answer in order), and each says **which sub-agent is asking**. A detached child has
  no session left to raise a card on: it runs unattended and reports what its mode
  refused, as before.
- `subagent_job(op="status"|"result"|"list", job_key="")` — read a detached child:
  its state (`running` | `done` | `crashed`, or `unknown` once it has outlived its
  budget), everything it returned, or the list of this session's children. Read-only and
  `MAIN_ONLY`: these are the caller's own handles. `result` on a child still working
  gives what it has touched so far, which is what makes reading progress possible
  without polling its state.
- `subagent_stop(job_key)` — stop a child the caller no longer needs, before its work
  or its budget ends: `abandon_child(stopped=True)` sets its `cancel_flag`, read at its
  next step (a tool call in flight finishes first; a child stopped before it has an
  agent gets the flag as it is built). It settles like an overrun one, but its result
  says it was stopped (`stopped: true`), not that its clock ran out; its copy and
  branch stay for `continue_from`. `MAIN_ONLY`, reversible; refused on an unknown
  handle, on a child already ended, and on one this server no longer runs.

Capabilities and gating:
- Declares `DELEGATE` (the channel prompt, guidance and observation all address by
  capability rather than by name) and `BACKGROUNDABLE` (a detached child's handle). It is **not dual-use by argument**: delegation
  cannot be the way around a read-only mode, because the grantable table is computed under
  the caller's own mode and has nothing writing in it there. So it stays plainly visible in
  plan and ask — that is where a sweep is the whole of the work.
- What a child is never granted is declared by the tools themselves, and read by
  `tools.capabilities.reserved_for_main`: `MAIN_ONLY` (the plan the user approved, the
  questions asked of them, writing the shared memory) and `DELEGATE` (no recursion).
  `CLUSTER_SUBMIT` is granted at the `build` rung only (allocation hours), and each
  submission still reaches the user as a relayed approval card. `TASK_PLANNING`
  is deliberately *not* reserved — it covers the working checklist too, which a child keeps
  in its own session.
- Declared `reversibility="reversible"`, hence **not** approval-gated: a card in front of
  every exploration is a card in front of the behaviour the tool exists to make cheap. A
  writing child is gated by its own approval layer.

Execution model:
- The tool is synchronous from the model's point of view but runs the sub-agent in a
  dedicated thread with its own event loop, so it is safe to call from inside the parent's
  running asyncio loop. Several `spawn_agent` calls emitted in one model step are
  dispatched **concurrently** by the parent's `asyncio.gather` in `query_engine/dispatch/` — which is
  why the prompt asks for the fan-out in a single response.
- **A call waits on its child up to `SUBAGENT_BLOCKING_WAIT_SECS` (1140 s).** The tool
  *declares* a larger wall to the dispatcher (`timeout_secs`, read by
  `capabilities.timeout_for`, and kept under the client ceiling
  `TOOL_CALL_TIMEOUT_MAX_SECS`), so this server always answers first. A child still
  working then **carries on detached**: every run is registered as a job from the start
  (`subagent/jobs`), so the call returns the same `background_job` handle a
  `background=True` call gets, and the caller's watcher resumes it with the answer.
- **The budget is a hard cap**, whoever is waiting. Each run has a guard on this
  server's loop (`ChildRun._stop_at_budget`) that stops the child at its budget, time
  spent in front of the user not counted; `subagent_job` stops it too when its read sees
  the wall first. A stopped child's answer never arrives, so what it got to is read off
  the agent itself (`outcome.partial_handoff`): the files it had already touched,
  and its session — enough to carry the work on with a fresh child instead of starting it
  again.
- Success payload: `{"status": "ok", "answer", "completed", "files_read", "files_written",
  "blocked_by_mode", "model", "tools", "session"}`
  — `completed=False` means the sub-agent ran out of steps or reported the task incomplete
  (the answer is still informative); `files_read` is what the caller's observation layer
  credits as delegated discovery evidence; `files_written` lets a parent coordinating
  concurrent sub-agents detect overlapping edits; `blocked_by_mode` lists the actions the
  child skipped because the user's approval mode does not allow them
  (`{"action", "needs"}`), and a non-empty list makes `completed` False and brings
  `blocked_note`, telling the caller to name the mode to the user rather than retry. What
  to do with a reply is said in the reply where it applies (`blocked_note`, the
  workspace's `note`, which also asks for the axes to be merged, with `proxy_merge` once
  two proxies are back), so the tool's description keeps a short account of the fields.
- The child runs in the caller's approval mode, read from the request `_meta`
  (`manual` when absent). It never prompts: its stdin is this server's JSON-RPC pipe.
  What the mode does not cover is refused (see POLICY.md). It starts with the caller's
  "always" grants for the tools it may be granted (`caller.approved_scopes`).
- Sub-agent stdout is prefixed with the task name so its activity stays identifiable in
  the UI. The capability registry is strictly per-agent, which is what makes concurrent
  sub-agents on different server subsets safe.

### The model catalog (`model_catalog.py` `model_catalog.json`)

What each served model is worth, for the orchestrator picking a sub-agent's model.

| Field | Meaning |
|---|---|
| `arch`, `total_params_b`, `active_params_b` | dense or MoE, and its size |
| `weights` | served precision; a key of `_weight_bytes` |
| `scores` | one value per benchmark, grouped by the categories in `_scale` |
| `delegable` | `false` keeps a model out of sub-agents (Qwen3-0.6B is too small for a tool loop) |
| `sources` | where each number was read, with the date |

**Scores come from one harness or not at all.** Every category uses the same
independent source for every model (Artificial Analysis today). Vendor model cards each
publish different benchmarks, so a column mixing them ranks the harnesses. A category no
common source covers stays `null` and is shown as `n/a`: that is the case of
`instructions` for now.

**Speed is estimated.** Decoding is memory-bandwidth bound, so `decode_cost()` is
active parameters × bytes per weight. The rank is relative to the served models, and it
ignores the hardware.

`catalog_entry(model, root)` matches on the served id, then on vLLM's `root`, with the
same longest-prefix rule as the vLLM profiles (`client.config.models.longest_prefix_key`).
`describe_served_models()` renders the table the spawn-agent server puts in its `model`
argument; `subagent_model_refusal()` says why a model cannot run a sub-agent.

## interaction/server_interaction.py

Purpose: let the agent pause mid-run and ask the **user** a clarifying question with
selectable choices, then resume with the answer.

Declares `MAIN_ONLY`: a sub-agent runs unattended, with this server's JSON-RPC pipe for
stdin. What it cannot settle it reports back, and the orchestrator — which does have the
user's attention — decides whether to ask.

Tools:
- `ask_user_question(questions)` — a batch of `{question, header, options, multi_select}`

How it works — **MCP elicitation**:
- The tool calls `ctx.session.elicit_form(message, requestedSchema)`, which sends an
  `elicitation/create` request *back* to the client over the same session while the tool
  is still running. The client's `elicitation_callback`
  (`mimir/client/integration/server_manager.py`) surfaces the question in the active
  frontend — the terminal CLI (numbered menu) or the VSCode webview (modal) — and returns
  the user's selection so the tool can finish.
- The rich answer shape (per-option descriptions, single/multi-select, free-text "Other")
  is carried in an `x_mimir` extension on the requested JSON schema; the reply comes back
  as `{"selected": [...], "other_text": ...}`.
- **Escape-hatch options are stripped server-side.** Both frontends always render the
  free-text "Other" field, so an option that only restates it ("Other", "Something else",
  "Request changes", "Add precisions", "None of these") is dropped by `_normalize_options`
  before the question is sent. The match is on the whole normalized label — a parenthetical
  aside and trailing punctuation are ignored — so real choices that merely contain those
  words ("Request changes from the reviewer") survive. A question left with no substantive
  option is dropped; a call left with no question returns a structured error.
- **The user gets five minutes** (`USER_QUESTION_TIMEOUT_SECS`). Both frontends bound the
  wait — the webview card shows the countdown, the CLI polls stdin instead of blocking in
  `input()` — and when it passes the card is closed (a `prompt_expired` event for the
  webview, which also drops it from the foreign-prompt strip) and an answer arriving late
  is refused by card id, so it cannot settle the next question. A human wait is excluded
  from the tool-call budget (`human_pause`), so this is the only wall on it: without it a
  question raised while nobody is at the keyboard parks the conversation for ever. Plan
  approval, which goes through the same card, passes **no** wall: reading a plan takes
  longer than picking an option, and nothing sensible happens by default there.
- Protocol outcomes: **accept** (answered, or the wall passed), **decline** (user said no),
  **cancel** (dismissed). The two empty-handed endings are told apart, because the model
  must do opposite things with them: *cancelled* — or no interactive frontend connected —
  means stop and put the question in the reply; *expired* means go on with the option
  listed first, which is the one the model was told to recommend, saying which it took.

Notes:
- The tool is read-only and **not** approval-gated — asking a question is harmless.
- Because the elicitation callback is generic, **any** server can elicit the same way
  (`ctx.session.elicit_form(...)`) for under-specified arguments — e.g. "which of these PRs?"
  or "which GPU partition?".

### Elicitation vs. approval — when to use which

These are two different "pause and involve the user" mechanisms; don't conflate them.

| Need | Mechanism | Examples |
|---|---|---|
| "Is the agent *allowed* to do this risky/irreversible action?" | **Approval system** (`mimir/client/guardrails/policy/` + the WS `HumanBridge`) — risk/scope classification, yes / no / **always**, pre-write diffs, batch revert | bash commands, file writes/deletes, proxy run/eval tools |
| "I don't know what the user *wants*; the answer changes what I do" | **Elicitation** (`ask_user_question` / `ctx.session.elicit_form`) — a structured form prompt | architectural forks ("Postgres or SQLite?"), ambiguous requirements, disambiguating an under-specified argument |

Guidance:
- **Do not** route command/write confirmation (e.g. bash) through elicitation — it has no
  concept of risk, scope, "always", or rollback, so it would be a downgrade. Keep risky
  actions on the approval system.
- Use elicitation only to **gather missing intent**, not to grant permission.
- A single tool action should not trigger *both* an approval prompt and an elicitation for the
  same decision — pick the one that matches the question being asked.

## bench/server_bench.py

Measures one piece of code and keeps only the edits that make it better, here or on a scheduler's nodes. The tools are thin: each calls `shared/bench/campaign.py` off the loop and turns a `BenchError` into its structured refusal (`error`, `hint`, and the command, exit code and end of stderr when a command failed). Every answer may carry `next`, a call proposed as data (`{"tool", "args"}`), `warnings` and `why`; the model decides whether to make the call.

| tool | what it does |
|---|---|
| `bench_setup(name, fields?, from_file?, from_step='config', root?)` | Writes `bench.toml` from `fields` (its tables as a mapping) or `from_file`, runs the doctor, measures the baseline and opens a campaign, in one call. A step that fails is an error naming the step (`stopped_at`, `steps`), with `next` resuming from it |
| `bench_try(name, note?)` | One trial (on a scheduler, `state: running` and a `background_job` first): `verdict` (`accept`, `reject`, `tradeoff`, `incomparable`), `kind` (`improved`, `within_margin`, `regressed`, `tradeoff`, `build_failed`, `crashed`, `timeout`, `no_time`, `gpu_preflight`, `lost`, `check_failed`, `stopped`, `machine`, `outside`), `value`, `delta_pct` against the best, `noise_pct`, `best`, `machine`, `why` |
| `bench_decide(name, action, trial?, reason?)` | `revert`, `keep`, `judge`, `apply`, `rebaseline`, `stop`, `end` |
| `bench_status(name?, what='overview', trial?)` | Every bench, or one: `overview`, `trial` (the one running on a scheduler, settled once its job ends), `trials`, `diff`, `log`, `metrics`, `config`, `usage`, `doctor`, `help` (the manual and the schema) |

The store is `shared/bench/store.bench_dir()`, under MIMIR's state and never in the workspace, so nothing a bench writes reaches the project's commits. The state `bench` (`mimir.bench/1`) lists the workspace's benches, each one's goal, target, campaign, baseline, best, last trial, the trial running and its curve (`points`: each trial's value, verdict, kind, whether it was kept and the best after it, `campaign.curve`), with the one followed (`selected`: `pick=<bench>`, else the only bench, else the only one with an open campaign); every tool that writes announces it. Two resources attach a bench to a message: `bench://{name}` (its overview and `bench.toml`, `@bench:<name>`) and `trial://{name}/{number}` (a trial of its open campaign: its ledger row, its draws and the machine it ran on, `@trial:<name>/<number>`).

## lab/server_lab.py

Around a bench's ratchet, what helps choose the next edit and combine the ones kept. Each tool calls `shared/bench/lab.py` off the loop, a `BenchError` turned into its structured refusal, and answers as the bench's tools do (`next` as data, `warnings`, `why`). Trials and verdicts stay the bench's: the lab reads them and proposes `bench_try`.

| tool | does |
|---|---|
| `lab_profile(name, level='file', focus?, tool?)` | Where the time goes in the code as it stands: the bench's first case run once under the profiler each level needs (`shared/bench/profiling`), in the bench's `lab/profiles/<campaign>/<trial-N or edited>/`. Measures nothing and moves no verdict; refused while a trial runs and for a bench whose trials run on a scheduler's nodes |
| `lab_map(op, name, …)` | The requests put to the agent on a bench: `list`, `get` (with the trials whose note heads with its tag, `[R3]` or `[R3.2]` for a variant), `open` (`mode` study or try, `kind`, `idea`, `targets`, `variants`; the best's trial is where its variants start), `update` (`status`, `summary`, `conclusion`) |
| `lab_fork(name, axis, copy_root?)` | Sets bench `name` up again in a sub-agent's copy of the workspace as `<name>.<axis>`, its `bench.toml` copied, refused in the parent's own tree or in a copy lacking what the bench edits; `next` is `bench_setup(from_step='doctor')` |
| `lab_merge(op, name, benches?, resolution?, question?)` | `plan` (each fork's kept edit, its baseline's files to its best's, largest gain first, and the files two forks both changed), `start`, `next` (the last merge trial's verdict read from the ledger, the files reverted to the best when it was not accepted, then the next fork's edit put on the files by a three-way merge and `bench_try` proposed), `resolved` (refused while conflict markers remain), `pause` (with the user's question), `drop`, `report`. A fork whose gain is lost in the merge is named in a warning |

Records live in the bench's `lab/` directory (`requests.json`, `fork.json`, `merge.json`, `profiles/`). The state `bench.map` (`mimir.bench.map/1`) holds every bench with its campaign's trials (each with its request), its fork, its requests and its merge, and every tool that writes announces it.

---

## shared/bench/ — the bench library

What a bench is and how it is measured, with no MCP: the `bench` server, the proxy server, its runner, the job worker and the `lab` server import it. Read by the servers only (`docs/ARCHITECTURE.md`). A failure is a `BenchError` with its cause, and with the command, its exit code and the end of its stderr when a command failed; nothing answers a failure with a bare `None`.

| module | contents |
|---|---|
| `errors.py` | `BenchError(cause, cmd, returncode, stderr_tail, hint)`, `of_process` for a finished command, `tail` (the last 20 lines, 2 000 characters at most) |
| `replies.py` | A bench tool's answer on `shared/responses`' shape: `success(fields, next=…, warnings=…, why=…)`, `failure(BenchError)` (its fields beside `error` and `hint`), `proposal(tool, **args)`, the `next` call as data, which no regex reads back |
| `workspace.py` | `Workspace.at(root)`: the root resolved once (`realpath`); `rel` (a path relative to it, its directories resolved and a tracked link kept; outside raises), `path`, `entry` and `expand` (a `code.paths` entry, file, directory or glob with `**`, as the files it covers), `covers` (whether a file, existing or not, falls under the entries, a glob read as `glob` reads it) |
| `store.py` | `bench_dir()`: `MIMIR_BENCH_DIR`, else `<MIMIR_STATE_DIR>/bench`, else `<MIMIR_STATE_HOME or ~/.mimir>/<workspace id>/bench`, never the workspace. `BenchStore`: a directory per bench (`bench.toml`, `blobs/`, `references/<name>/`, `campaigns/<id>/trials/<n>/`, `lab/`, `jobs/`), names checked (`name_problem`), the index (`remember`: the workspace each bench measures), a lock per bench, `usage` (bytes per bench, its blobs, references, campaigns and trials) and `gc` (the blobs no `manifest.json` of the bench names) |
| `snapshots.py` | The code as content: `put_blob`/`read_blob` (`blobs/<sha256>`, written once), `take` (a manifest `{rel: sha}`, None for a file absent then), `save`/`load`, `differing`, `restore` (only the files that differ, every one staged before any is put in place, a file absent from the snapshot removed; a failure before the swap leaves the tree as it was), `changed`, `diff` (unified, from the blobs), `merge3` (three-way merge of lines, conflicts between markers) and `merge` (per file over three manifests, its merged texts stored as blobs) |
| `config.py` | `bench.toml` read into `BenchConfig` (`code.paths`, `[build]`, `[run]` with an optional `time` regex and its unit, `[[cases]]`, `[check]` with its metrics' bounds, `[target]`, `[budget]`, `[goal]` with the spec fields passed on, `keep_outputs`); every problem reported at once with its line (an unknown key, a list where a string is due, a missing section, a TOML syntax error); `check_workspace` (each path present, none in the harness, none holding a region marker); `dumps`. `tomllib`, or `tomli` before Python 3.11 |
| `ratchet.py` | The optimization ratchet's decisions (pure; `servers/proxy/_lib/ratchet_store.py` keeps a proxy's records): `objectives_verdict` (over the spec's objectives: `accept`, `reject`, or `tradeoff` when better on one and worse on another past its tolerance; with `neutral` for a refactor run: kept when no worse than the best beyond the margin) / `is_improvement` / `run_primary_value` / `select_best_case`; the rank test on two series of draws (`rank_test`, `better_by_rank`, `RANK_ALPHA`, `RANK_MIN_DRAWS`); what a rejection says of its version (`regression` past `max(2 × margin, REGRESSION)`, `near_miss` a gain under the margin); the hardware bound (`bound_of`: the spec's declared `bound`, else `roofline_floor` from the cases' `flops` and `bytes_moved` against the registration's peaks; `bound_ratio`, `NEAR_BOUND`); `baseline_value` read from a ledger; and the measurement policy (`effective_repeat`, `effective_min_improvement`, `NOISE_CEILING`): how many times a case is measured and what margin an improvement must clear are decisions about measurement, not about one session |
| `metric_catalog.py` | The metrics a session can optimise or constrain: unit, natural direction, where the value comes from, whether two runs of one code differ (`NOISY_METRICS` derives from it, the peak memory counted noisy), what each needs (a sealed reference, a conserved metric, a sweep); a session adds the metrics its program reports (`declared`) |
| `spec.py` | What a session optimises and under what: objectives (the first the primary, a secondary with a `tolerance`), constraints (`threshold`, `of_baseline` a factor of the baseline's value, or both, the looser holding; `precision_floor`), directives, the program's declared metrics, and the hardware's `bound` with its `bound_basis`. `of`, `merged` (a `change` patches one entry by metric), `loosened` (what a change lets through, telling a correctness bound from a cost's), `check`, `apply`, `absolute`/`relative` |
| `metrics.py` | `parse_metrics_block` (block-delimited; strict fallback scan), `strip_reserved_metrics` (against `RESERVED_METRICS` from `numerics.py`) (server-side invariants the proxy cannot forge), `normalize_time_metrics` (server-measured `wall_time_s`; `time_s` from the measured region when the harness marks one, else the plausibility guard), field I/O + `field_norms`, invariants (`finite_check`, `conservation_discrepancy`, `observed_convergence_order`), `evaluate_requirements`. |
| `build.py` | Building a registered proxy before it is measured: `spec`/`check_cmd`/`check_env` (argv, never a shell line), `run_build`, `builds_for` (deduplicated on the work, not the name), and the build report. Owns the three things that decide whether an incremental build stays incremental — the argv shape, `build_cwd` kept as spelled and exported as `PWD`, and the pinned `build_env` recorded in the log |
| `build_files.py` | what a build leaves in a run directory: `build_log_path`, `report_path`, `read_report`. Read by the run's status (`procs`), the observer and the runner as much as written by the build, so it sits below both `build` and `procs` |
| `region.py` | The measured region a harness marks on the FIFO `MIMIR_REGION`: its time, its peak and its growth, read by the server at each mark (`Regions`), and a profiler's switch (`on_mark`) |
| `cluster.py` | A trial on a scheduler: `host_of` (`slurm` or `lsf` this host's own, else a host over ssh), `plan` (the lines `node/trial.sh` follows: the build's environment and command, every case's draws, every check, each with its directory and time limit, its argv shell-quoted), `start` (one job, or a build on `partition:<name>` and the run after it, `afterok`; the job stops at once when it holds fewer GPUs than asked, `submit.gpu_preflight_lines`; the paths checked against what the nodes were seen to reach), `state` (running, done, crashed, unknown over every job), `cancel`, `machine` (the node's facts as `machine.txt` holds them, with their signature: CPU model, the GPUs allocated) and `collect` (the build, each draw through `runner.draw_row` and each check through `runner.check_row`, as a run here would have them, and the node-hours; `gpu_preflight` or `lost` when a job ended before its plan) |
| `node/trial.sh` | What runs on the node, with nothing but a shell (`bash`, `date`, `grep`, `sed`, `hostname`, `uname`, and `timeout` and GNU `time` when they are there): each step of the plan, its exit code, wall time and peak memory under `results/`, its output under `logs/`, the node's facts in `machine.txt`, the job's span in `results/job.<plan>`. A failed build or run ends the plan. No Python, no numpy: the norms and the verdict are this host's, read from the store the nodes share |
| `profiling/` | Where a run's time goes, by the workspace's files, functions and lines, its GPU kernels, counters, memory and instruction mix: the profilers that fit what runs, described with the proxy's `profile` op below, where they are used today; never a measurement |
| `measure.py` | A trial's numbers: `run_time` (the time `run.time.regex` prints, in its unit, else the region the harness marks, else the wall time, with where it came from), `reduce` (a draw is one run of every case: times and wall times summed over the cases, the other metrics averaged, then each metric's median over the draws, the draws kept) and `spread` (the draws' range over their median) |
| `runner.py` | Running a bench here: `render` (a command's `{workspace}`, `{trial.dir}`, `{trial.outputs}`, `{case.<key>}`, `{reference.outputs}` filled, as argv, an unknown placeholder refused), `build` (through `build.run_build`), `run_case` (its draws, each one's time, wall time, peak memory and the metrics it printed; `crashed`, `timeout` or `no_time` with the end of its output), `check_case` (the check command and the metrics it printed) and `compare_outputs` (every `.npy` and `.npz` field under a case's outputs against the reference's: `l2_abs`, `l2_rel`, `linf_abs`, `linf_rel` at their worst over the files, `finite`, and the fields the trial lacks) |
| `campaign.py` | The ratchet over a bench's trials, every answer a `replies` one. `setup` (writes `bench.toml` and checks its paths, then `doctor`: the paths, the store writable with its free space, the GPUs asked for, the machine, the commands; then trial 0 built, run, its outputs copied as the reference and checked against them, its draws' spread the noise and `max(2 %, noise)` the margin; a campaign opens, and the run program is sealed, `exec_seals`, while it is). `try_trial` (the budget, a snapshot of `code.paths` with the files a manifest names, `incomparable` on another machine or when a tracked file outside `code.paths` changed since the baseline, then build, run, check (a failed check, a field missing or not finite, an unmet bound) and `objectives_verdict` against the best with the rank test once both sides have three draws; the ledger row, the best, the outputs `keep_outputs` drops). `decide`: `revert` (`code.paths` back to the best, a file the best lacked removed), `keep` and `judge` (a judgement with its reason), `apply` (a trial's edit merged onto the files as they stand, refused on a conflict with nothing written), `rebaseline`, `stop`, `end` (the gain, the seal lifted). `status`: `overview`, `trial`, `trials`, `diff`, `log`, `metrics`, `config`, `usage`, `doctor`, `help`. On a scheduler (`[target] scheduler` other than `local`, a `[budget]` required) the baseline and each trial start a job and answer `state: running` with a `background_job` the client polls (`bench_status(what='trial')`); `settle` reads the job's results back once it ended, judges them, and answers the same thereafter (`state` done, or crashed when the trial did not run). A build on the login node happens here before the submission. While a trial runs, `bench_try` and every decision but `stop` and `end` are refused; `stop` cancels its jobs. The node-hours each job spent are in its ledger row, and `max_node_hours` refuses a trial once they add up to it. A trial on another kind of node (CPU model, GPUs allocated) than the baseline's is `incomparable`. A campaign's records are `campaign.json`, `best.json`, `ledger.jsonl` and `trials/<n>/` (`manifest.json`, `machine.json`, `trial.json`, `logs/`, `outputs/`) |
| `lab.py` | Around the ratchet, every answer a `replies` one: `profile` (the code on disk, named by the trial whose files it holds, under the profilers `profiling/` chooses), the requests (`request_open`, `request_update`, `request_view`, `request_of` reading a trial note's tag), `fork` (a bench set up again in a copy, `forked_from`), `merge` (`plan`, `start`, `next`, `resolved`, `pause`, `drop`, `report`: each fork's edit put on the parent's files by `snapshots.merge` with its blobs copied, then measured by a proposed `bench_try`) and `map_state` |
| `numerics.py`, `ceiling.py`, `build_trace.py`, `proc_run.py`, `device_memory.py` | The numerical invariants and reserved metrics, Amdahl's ceiling of an edit, what an edit compiles again, the process-group runner with its memory and regions, and the GPU memory sampler, each described where its mechanism is (below) |

---

## proxy/_lib/ — shared helper library

Helper package (not an MCP server) imported by `proxy/server_proxy.py`, the `proxy/_ops/` modules, and `_proxy_runner.py`, on top of `shared/bench/`. Dependency direction is `store ← procs/command/report ← execute/ratchet_store`.

| module | contents |
|---|---|
| `store.py` | `Store(root, dir)`: one proxy store and the tree it measures, passed explicitly to every op, the runner and the job worker (`--root`/`--store`, `argv()`). Everything a proxy runs starts in its root: a local runner, worker or measured command with it as `cwd`, a batch script `cd`ing there (`script_lines()`). `Store.at(root)` is `<root>/proxy_bench`; `Store.at()` the workspace's (`MCP_FILES_ROOT`, the store overridable by `MIMIR_PROXY_BENCH_DIR`, which a fork's sub-agent shares); `elsewhere()` whether a call must name the root to reach it. Every store written in (a registry or a session saved) is remembered under the global state (`remember`: `~/.mimir/global/proxy/stores.json`, a `proxy_bench/` kept as its directory's whichever copy shares it) and kept out of its project's commits (`shared/git_project.keep_out_of_commits`: a line in the repository's `info/exclude`, which no commit carries and every worktree of it reads, the project's own files untouched; nothing when the project already ignores it, and asked again at the next write until there is a repository); `Store.known()` gives the workspace's then every other one still there, for the views that offer proxies (the panel, the code map, `@proxy:` and `@run:`, which list every match with its root when several trees answer to a name). Its methods are the whole on-disk layout, the re-entrant registry flock, registry/suite/reference/opt-session persistence (`real_root()`, `entry_or_err()`) and the proxy's seal (`publish_seal`, rewritten on every write of what it covers). |
| `procs.py` | Process/run state: pid + `/proc` starttime bookkeeping (PID-recycling and zombie detection in `is_running`), `run_state` (a batch run read through `shared/cluster_site.job_state` on whichever scheduler knows it, and settled into its workspace job directory once over); log access (`run_log_path`, `read_log` capped at `_MAX_LOG`); run lifecycle — `new_run_dir`, `write_run_config`, `launch_detached`, `submit_batch` (the host's `sbatch` or `bsub`, through `shared/cluster/submit.send`), `cancel_run` (`scancel`/`bkill` else SIGTERM → SIGKILL), `validate_slurm_args`; active-run symlinks. |
| `command.py` | `_render_param_file`, `_expand_cmd_template` (single template-expansion path for local + batch), `build_run_cmd`, `batch_header_lines`, `build_batch_script` (injection-safe `repr()` postrun; captures solver wall time + exit code for the post-run guard; measuring launcher and postrun import the staged copy, `mimir_parent`). |
| `report.py` | Roofline (`resolve_roofline` from the registration's peaks, `_compute_roofline`), `row_with_extra`, `diff_run_pair`, `_diff_run_dirs`. |
| `ratchet_store.py` | The ratchet's records in a proxy store: `load_best`/`save_best` (best-so-far, pointing at the run's launch snapshot), `append_ledger`/`rewrite_ledger`/`read_ledger` (one JSON row per settled run, a half-written last line dropped), `bounded_references` and `reference_elsewhere` (the references an absolute bound holds to, and whether a run's machine is the one that sealed them). The decisions are `shared/bench/ratchet.py`'s |
| `execute.py` | The three run paths every launch funnels through: `run_benchmark_case` (synchronous case), `seal_reference` (immutable reference store: it builds the proxy first, `build.run_build`, and records in the reference's config the `machine` sealing it, `sealing_machine`, with a `note` when that is a login node), `_post_run_finalize` (settles detached local/Slurm runs). All three share `_settle_metrics` (reserved-metrics purge, time_s guard, returncode) and `_apply_invariants` (reference comparison + lifted error norms, `finite`, `conservation_residual`), so a detached run carries exactly the metrics a synchronous one does. |
| `tree_snapshot.py` | Atomic snapshots of the `optimize_paths` set: a shadow git repository (shared by every copy that keeps the store; each git call has an index of its own, a snapshot is `write-tree` + `commit-tree` chained on HEAD by a compare-and-swap `update-ref`, so it holds its paths and nothing another proxy staged), a copy-directory fallback, `fingerprint`, a `restore` that writes only the files whose content actually differs (paths are compared once resolved, so a tree reached through a symbolic link is one tree; a path outside it, or a snapshot or restore that fails, raises `SnapshotError` with git's stderr or the `OSError`, and `snapshot` names each backend's cause), and `apply_patch` (one run's edit, between two snapshots, put onto the files as they stand by `git apply`, all or nothing) |
| `history.py` | The sessions the code map keeps after their state went (a `clean`, a `rebaseline`): `history/<proxy>@<stamp>.json`, self-contained, with `is_key`/`proxy_of`/`keys`/`read`/`write`. Written by `_ops/code_map/session.freeze`; read by the map and by `merge_sources`, which refuses a frozen session |
| `measure.py` | What the server measures of a run no MIMIR process waits for (a Slurm job): the solver runs under it, and it writes the exit code, wall time, peak resident memory, `region.json` and `processes.json` beside the output for `_post_run_finalize` |
| `placement.py` | Where each phase of a Slurm eval run is sent: resolves the build's partition and resources from the call, then the registration, then the run phase — returning None when nothing names a build partition, which is what keeps the single-job path intact |

---

## proxy/server_proxy.py

Purpose: registration, benchmarking, execution, and iterative optimization of proxy scientific-computing codes — behind **nine tools**: eight op-dispatched and `proxy_judge`. What a frontend shows of it is two states, `mimir://optimisation` and `mimir://optimisation.steps` (*State resources*); what the code map asks the model is five MCP prompts the steps' state offers (`_ops/asks.py`).

Each tool takes an `op` parameter selecting the operation; the docstring carries the full ops table with per-op required args. Ops are grouped strictly by capability class, because capabilities are declared per tool: read-only tools carry no caps, mutating tools are `sensitive` + `PLAN_BLOCKED` + `non_batch` with a `confirm=True` gate on every op, and Slurm submission is isolated on its own `CLUSTER_SUBMIT` tool. Unknown ops and missing per-op args return `err()` with a corrective hint. **Every** `ok()` response carries a `next_step` field naming the exact next call to make — read-only listings included, so an empty registry points at the call that would fill it.

`proxy_eval`, `proxy_eval_status` and `proxy_exec` also declare a **`run_outcome`** spec (`_RUN_OUTCOME` in `server_proxy.py`), which tells the client what *this server* saw of a run it performed: `run_dir` identifies the run, `state="crashed"` means it did not complete, `feasible=False` means its result failed the session's requirements, and `state="done"` credits the client-side `measured` validation tier for the session's source file. `proxy_exec` extends it with a `rows` clause so each failing case of a suite run — which answers `ok` overall — fails its own run. This is a floor, never a credit: there is no way to declare a *passing* verdict, and a ratchet `reject` (measured fine, just no better than the incumbent) is deliberately not a failure. See `POLICY.md` → the run-outcome floor.

Tool bodies live in `proxy/_ops/` as plain functions (no `@mcp.tool` decorators there — the AST-based capability parity gate only sees the declarations in `server_proxy.py`):

| `_ops` module | Contents |
|---|---|
| `registry.py` | proxy list/inspect (registration + readme + recent runs), register/update/unregister; the ~16 optional registration fields are carried by one `metadata` dict — descriptive but for the build triple (`build_cmd`/`build_cwd`/`build_timeout_s`), which `shared/bench/build.py` executes before a run measures anything, `build_env` (variables pinned for the build, merged over the inherited environment — what is inherited is the MCP *server's* environment, not the shell the user builds in by hand, and when the two disagree on the compiler or on ccache each build invalidates the other's artifacts), and the build **placement** (`build_partition`/`build_constraint`/`build_cpus_per_task`/`build_mem`/`build_wall_time`), which says where on a cluster that build is submitted. Each field's type is checked (a list where a string is due is refused by name), and a `description` given inside `metadata` goes to the registration's own field. A proxy declaring a build may be registered before its executable exists, since the build is what produces it |
| `references.py` | reference list (each with its `config`, the sealing `machine` included), blocking reference sealing |
| `runs.py` | run history/logs/diff/compare/aggregate, local detached launch, cancel |
| `suites.py` | suite list/inspect/report, define/update/delete, blocking local suite runs, one-call `benchmark_create` |
| `eval_session.py` | a session's life: init/configure/reset/reset_to_best/reset_to_request/apply_run/rebaseline/end. Its measures (prepare_run, run and the wait within the call's budget, stop) are `eval_runs.py`, which also names `OPT_RUNNER`; a profile taken now is `eval_profile.py`; status/results/log/runs/diff/config/metrics are `eval_observe.py`. `init` and `configure` take a `spec`; once the session is measured a spec change gives its reason, journaled in `spec_history.jsonl` with what it loosened, and a best that no longer meets the constraints is retired (`_eval_ratchet.retire_failing_best`) |
| `_eval_validate.py` | the input guards `init`/`configure` apply: `optimize_paths` shape, requirement operators (a threshold or `of_baseline`), and reference-dependent requirements that no sealed reference could satisfy |
| `_eval_ratchet.py` | the session-level settle: one run's verdict, written once under flock and frozen to `ratchet.json`. Called both by the ops layer and by the detached runner, which never share a process |
| `batch.py` | the batch submission ops (sbatch or bsub): single, per-case suite, eval, and `submit_job`, which sends one of `proxy_exec`'s jobs (`reference`, `benchmark_create`) to a compute node: the job directory of `exec_jobs.new_job`, run there by `_proxy_job`, so status, cancel and the watcher read it as a local job. `eval` is the one that can submit **two** chained jobs — build then run — when a build partition is resolved. Every script is `_node_script`'s: the scheduler's header, the proxy's root, the node's own Python |
| `scaffold.py` | component-harness scaffolding + the four template generators |
| `panel.py` | the state `mimir://optimisation` (`mimir.optimisation/1`): every session the reader may follow (`sessions`, those of the user's other stores included, `Store.known`, each with its `pick`: a proxy's name, `<name>@<root>` for one living elsewhere, `pick_of`), the one followed (`selected`, `pinned` when the reader's `pick` named it, else the workspace's only one) and its `session`: state, metric and goal, benchmark, baseline, best, `machine` (where its numbers were taken and whether this host is that machine: `same`, `different`, `unknown`; none for a metric the machine does not move, `machine_of`), `hottest` (the best run's costliest file and GPU kernel, with their shares) and `runs` (each run's value, verdict, feasibility and the best after it, the ratchet's incumbent, cached on the ledger's mtime) |
| `shared/bench/profiling/` | where a run's time goes, per workspace file, function and line: one execution of the run's longest case under the profiler that fits (`shared/bench/profiling/cpu.py`: py-spy `--native --subprocesses` or cProfile for a Python command, perf for a compiled one, and for a Python command py-spy saw less than half of (`SEEN_ENOUGH` of the measured time: its code runs in a compiled child), the profile that puts more seconds in the workspace kept; when none can run, a profile that says why, e.g. perf blocked by `kernel.perf_event_paranoid`), each sample given to the deepest workspace frame of its stack (`shared/bench/profiling/frames.py`; a native frame without a source line, from a binary the harness starts or an extension module it loads by any binding, f2py, pybind11, nanobind, ctypes, cffi, `bind(c)` (Cython's mangled names are not read: it needs `-g`), lands by its symbol on the workspace file that defines it, `frames.symbols` over `code_map.definitions`, gfortran's and Intel's module mangling, C++ scopes and arguments read, the system's libraries and a name defined in two files left out; a py-spy profile that leaves more than half the run on the command's own script is taken again by perf, the profile with more seconds in the workspace's code outside that script kept, and likewise for memory), its function's self and total time kept beside the file with the line to open it at (its costliest sampled line; for cProfile, where it is defined), the rest per outside package or library. A run that uses a GPU (the libraries it links or its CPU profile ran into, else the job's `*_VISIBLE_DEVICES`) is traced once more (`shared/bench/profiling/gpu.py`: Nsight Systems or rocprofv3), its kernels and copies read as shares of the run's measured time with the idle rest, each kernel given to the workspace file that defines it as `__global__`; the tools' CSV columns are found by header name, so a version whose headers moved says which one is missing. **What runs chooses the tools** (`shared/bench/profiling/target.py`): the command is split into its MPI launcher (`mpirun`, `mpiexec`, `srun`, `aprun`, `jsrun`, their options skipped), its wrappers (`env`, `time`, `taskset`, `numactl`, `uv run`, `conda run`, ...) and its program; whether Python runs and which native languages are in play come from the measured run's fingerprint, the languages of `optimize_paths` and, failing those, the command line (a shell script's words included). Python alone: py-spy, else cProfile; Python with native code: py-spy `--native`, else perf, with Python's frames named (`PYTHONPERFSUPPORT`, 3.12 and later: `py::function:file` in `perf script`); compiled: perf, else callgrind (`shared/bench/profiling/callgrind.py`: no privilege, instructions not time, a library function's count given to the workspace functions calling it through any chain of library calls); memory: memray, else the native tools when the code is native, else tracemalloc. perf is opened for real once per process (`perf stat -e task-clock -- true`), since a container or seccomp blocks what `perf_event_paranoid` allows. Under a launcher the profiler goes in front of rank 0 only (`rank0.sh`, by the rank variables of Open MPI, PMI, PMIx, MVAPICH, Slurm, ALPS, PALS, JSM). **The harness is not the code**: `_profile_phase` names `optimize_paths` the code and `proxy_source_path` the harness (with its folder when that holds none of the code and is not the workspace), `frames.roles` gives each file its role, and `cpu.attribute` counts a stack through the harness and not through the code as `harness` (a share of the whole), the other shares being of the rest; a stack through no workspace file stays outside, since a thread pool may be the code's. When the measured run marked a region, perf starts disabled and is switched by the marks (`-D -1 --control fifo:`, a whole-run profile again when nothing was recorded) and callgrind likewise (`--instr-atstart=no`, `callgrind_control -i`), the profile saying `window: measured region`; Nsight Systems traces it alone
(`--capture-range=cudaProfilerApi --capture-range-end=stop`, its shares then of one
region's time), Nsight Compute profiles a kernel's first launch in it
(`--profile-from-start off`), each falling back to the whole run when nothing was
captured; rocprofv3 traces the whole run. Taken by the runner after the verdict for the baseline, every accepted run, and a run launched with `profile=True`; `op='profile'` profiles the tree as it stands in a directory of its own and files it with the run whose launch tree matches. Its `level` reads the function and line views from that run's profile without a run; `counters` (perf stat: ipc and miss rates), `kernel` (one kernel under Nsight Compute or rocprofv3 `--pmc`: compute, memory or latency bound; under Nsight Compute also the instructions executed, the FMA, ALU and LSU pipes' use, the registers per thread and the bytes spilled, `bound` naming the busiest pipe, `compute: alu` for a kernel saturated by integer and address arithmetic) and `asm` (`shared/bench/profiling/asm.py`: the instruction mix of the costliest kernel's SASS under Nsight Compute's source counters, or of the hottest function under `perf annotate`, each opcode weighted by its executions or samples, by class, with the calls into slow paths and the spills, and notes in the words an edit is chosen in) take a run each and add their section to the profile. `level='memory'` (`shared/bench/profiling/memory.py`: memray or tracemalloc for Python, heaptrack else valgrind's massif for compiled code, heaptrack read through its massif export; a Python command whose traced heap holds less than half the measured peak is traced again by the native tool, which follows its child processes, and the larger heap kept) gives the allocations live at the heap's peak by file, function and line. Fortran symbols read as the source names them (`module::procedure`), and a GPU kernel's file is found for CUDA and HIP (`__global__`), CUDA Fortran (`attributes(global)`) and the kernels OpenACC and OpenMP offload compilers make of a loop (their names carry the procedure and line). The GPU trace adds the bytes copied and the device's peak memory, sampled while it runs; `counters` adds DRAM traffic (the memory controllers when perf may count the machine, else last-level cache misses) and its share of the registration's `peak_bandwidth_gbytes_per_s`. `level` may be a list: the views come back one per level, in `LEVELS`' order, so a single sampled run serves file, function and line and each other level takes its own execution (an allocation or kernel profiler distorts time); a new sampled profile keeps the sections the run's profile already had. `results` carries `where_time_goes`, with `where_time_goes_read` saying how it is read (`eval_common.where_time_goes_read`: never the harness's share; on a GPU, idle, then copies, then the costliest kernel), and each verdict's next step names the `optimize_paths` files, never the harness |
| `code_map/` | the sessions as the code map draws them (the state `mimir://optimisation.steps`, with `proxy_name`, `combined` and `proxies`), in the tree it asks for (`root`): each answer says which (`root`, `here`, `store`) and offers the others (`tab.trees`: the workspace's, and every known store holding sessions, with their proxies), which the tab moves to. `_ops/code_map/session.py`: for each settled run after the baseline, the files its launch snapshot changed against its incumbent's (the `best_run_id` of the row before it), the dependencies those changes add or drop (each snapshot mapped by `shared/code_map` with its tracked files read through `tree_snapshot.read`), its verdict, axis and metric beside the incumbent's; cached per proxy on its ledger's mtime and its runs' profiles'. `merged` puts several sessions' steps together by their ledger `ts`, each value and incumbent a multiple of its own proxy's baseline (inverted for a `max` goal, so lower is better). `freeze` keeps a session as drawn, its `merge.json` included, before a `clean` or a `rebaseline` takes its state (`proxy/_lib/history.py`: `history/<proxy>@<stamp>.json`, a key holds an `@` and a proxy name never does). `_ops/code_map/profile.py`: a run's profile (files, functions, GPU, memory) scaled to the baseline's metric so two runs' bars compare. `_ops/code_map/tab.py`: the answer. `proxy_name` draws any session (`proxies()`: those with a ledger, then the frozen ones; a name not among them, or none, reads as the session that moved last), `combined` every session, `proxies` the ones the tab ticked with what merging them promises (`forecast`, from `merge_sources.forecast`). `proxies_meta` gives the picker a line per session (branch, metric, runs, gain so far, active, frozen, merge and its sources), and a merge session's answer carries its `merge.json` (`merge`, through `merge_view`, which reads a merge frozen before merges were git's as done: what it kept as merged, what it set aside as taken back out, its gain as the whole's). The answer also carries `requests`: each R&D request with the runs of its start's proxy (its frozen sessions' included) whose axis names it (`[R3]`, `[R3.k]`), each against the value the request started from, and what it offers (`request_actions`: `try` a proposed study, `drop` one at work). The answer's `actions` are the asks the tab may make (`asks_for`: a request always, a profile with a session, a merge with two), and a forecast offers to merge every proxy ticked, those it refuses included |
| `asks.py` | what the code map asks the model, worded here and published as MCP prompts: `profile_session(proxy)`, `merge_proxies(proxies)`, `open_request(token, mode, kind, targets, idea, variants, source, constraints, findings)` (a target may carry its `share` of the baseline's time, left out of the call it writes), `try_request(request_id)`, `drop_request(request_id)`. A structured argument arrives as JSON text (`parsed`), MCP's being strings; `offer` makes the action a state carries |
| `merge_sources.py` | what each proxy brings to a merge, for `proxy_merge` and the code map's forecast: its kept patch (only the files under its own `optimize_paths`, `own`), its gain alone, the files two proxies share, the conflicts git will stop on (`merge3`, dry run), and whether two ran at the same time in the same tree (`together`: same `root`, ledger spans that overlap, a file both change), when each one's snapshots held what the other had on disk; `plan` and `report` turn that into `warnings`. `gather` refuses only fewer than two sources with an accepted run: neither metric nor suite need agree. `kept_commit` writes, in the merge's copy, the patch as a commit with no branch: its parent holds the proxy's files as its baseline had them over HEAD, the commit as its best tree has them (both built in a temporary index), so a `cherry-pick` of it is a three-way merge from the proxy's own baseline. It depends on neither the session ops nor the map, which both read it |
| `merge.py` | `proxy_merge` (plan/start/next/resolved/pause/drop/report): the kept optimisations of several proxies merged with git and measured as a new proxy. `plan` (read-only, anywhere) gives each proxy's gain alone, the files each two share and their conflicts, the order best-alone-first, `start` as the next step, and a brief for `spawn_agent` with the tools the merge needs (file reading and editing, `ask_user_question`), for several combinations compared at once, each in a copy. `start` runs in the main workspace or in a sub-agent's copy (its session id holds `/subagents/`, already on a branch of its own). In the workspace it first refuses a tree with changes git tracks (`merge_sources.dirty`), a run under way or queued on a session rooted there (`_runs_here`), a store git tracks (`merge_sources.tracked` of its runs and `registry.json`: a checkout would swap them) and another merge holding the workspace; then it checks out `mimir/<merge>` from HEAD, and `merge.json` records `in_workspace`, `root` and `return_to` (the branch it was on). The merge's measure and `pause` take the workspace back there (`_leave`); `next` and `drop` take it to the merge's branch again first, under the same refusals (`_enter`). While the workspace is on a merge's branch (`holder`), `proxy_eval`'s ops on the files (init, run, profile, the resets, rebaseline) and `proxy_cluster(op='eval')` are refused for any other proxy (`held_against`). A merge with no name given takes `merge-<stamp>`, or `-2`, `-3`… when another started in the same second took it (`_free_name`, under the registry lock). It registers `merge-<stamp>` as the first source's entry moved from its `root` to the tree the merge runs in, one entry `merge-<stamp>--<proxy>` per source (its harness moved likewise: the case → entry resolution is the registry's everywhere), a suite `merge-<stamp>` of every source's cases (`<proxy>/<case>`, each with its source's requirements, which the runner reads per case), and a session on `total_time_s` over the sources' `optimize_paths` united. A source whose kept files this branch already holds (its work committed on it) is reverted first (`merge_sources.already_in`), so the tree untouched is measured without it and its kernel is not judged against itself; it is picked back like the others, and a pick that changes nothing is kept (`--keep-redundant-commits`). A failed `start` takes all of it back (`reset --keep` to where it began, and in the workspace its branch deleted and `return_to` checked out). `next` is a state machine the agent alternates with `proxy_eval(op='run')`: the tree untouched, then each source's `kept_commit` picked (`git cherry-pick`); a conflict stops it with each file's hunks and the axes of each side, until `resolved` (refused while a marker is left; committed with `--allow-empty`, so a resolution that keeps what was merged is a pick that changed nothing) or `pause` (aborts the pick, keeps the question). Then one run of the merged code: per case, its gain in the merge against the tree untouched beside its gain alone in its source (`interaction`, `flagged` beyond `effective_min_improvement`), and the whole as the total time. Nothing is set aside on its own: `drop` reverts a source's commit (nothing for an emptied one) and measures again. `report` gives the kernels, the whole, each conflict and its resolution. The proxy-merge skill has the protocol |
| `requests_ops.py` | `proxy_request` (open/update/list/get): the R&D requests put from the code map, kept in `<workspace>/proxy_bench/requests.json` (`_lib/requests.py`, under flock). `open` numbers one (`R<n>`, once per message `token`) and records its **start** — the active session's best tree, else its baseline — so `proxy_eval(op='reset_to_request')` brings every variant back to the same code; a request opened with no session pins its start at the first restore. It records the conversation it was put in (`session`): the study and the outcome are the agent's answers there, `summary` and `conclusion` one line each. A run launched without the request's axis tag — a request continued from the chat — is attached with `update(run_id=…)`, and a run's answer whose axis names no request lists the open ones (`open_requests`) with that call. A `refactor` request's runs are judged `neutral` by the ratchet: kept when the requirements pass and the metric is no worse than the best beyond the margin (the ledger row says `neutral`). The tool writes no code: the map-request skill has the protocol |

Tools (read-only):
- `proxy_get(op, name, run_timestamp, run_id, …)` — ops: `proxies`, `proxy` (registration + readme + last-5-runs), `references`, `suites`, `suite` (definition + validation), `report` (suite results table), the runs outside a session — `runs`, `run_status` (one run's or job's state, the shape a background watcher polls), `logs`, `diff`, `compare` (field norms vs a reference), `aggregate` (table across arbitrary completed runs, with roofline columns) — and `help` (a proxy tool's reference in full, `name` the tool: read-only, so it needs no approval and works in every mode). A tool whose description is sent short keeps its whole reference here (`_MANUALS`, beside the tool), and a call missing a required argument names it. The session tools (`proxy_eval`, `proxy_eval_status`, `proxy_manage`, `proxy_exec`, `proxy_cluster`, `proxy_request`) declare `skill="proxy-optimize"` and `proxy_merge` `skill="proxy-merge"`, so the first successful reply of one in a conversation brings the method with it; on the HPC server `cluster_partitions`, `cluster_node_profile`, `cluster_allocate` and `cluster_submit` declare `run-on-cluster`. `proxy_eval`, `proxy_cluster`, `proxy_manage` and `proxy_merge` have one; `proxy_exec`, `proxy_request` and the read-only tools are described in full, being contracts already
- `proxy_eval_status(op, …)` — ops: `status` (default — zero-arg polling call), `results` (per-case metrics + requirements pass/fail + ratchet `verdict`/`best`/`stall` + recommendation), `log`, `runs` (each entry flags `is_best`), `diff`, `config`, `graph` (every axis tried, with the incumbent each was measured against)

Tools (sensitive / approval-gated, `confirm=True` required):
- `proxy_manage(op, …)` — ops: `register`, `update`, `unregister`, `clean`, `suite_define`, `suite_update`, `suite_delete`, `scaffold` (generate reference + test harness files for a source component). `unregister` drops the registry entry and keeps everything else; **`clean`** removes a proxy's runs, optimisation state and tree snapshots, clears the active-session pointer, and deliberately does NOT cascade into sealed references and suites (a reference costs real compute and may be shared) — instead it **names what it left and how to remove it**, which is the answer to "I deleted everything and it still remembers". Before anything goes, it **freezes the proxy's session as the code map draws it** (`code_map_steps.freeze`, into `proxy_bench/history/<proxy>@<stamp>.json`) and refuses to clean if that cannot be written: the environment comes out clean, and the optimisation graph keeps every step. Also reachable as the `/proxy clean <name>` slash command, on both the CLI and the WebSocket UI, so housekeeping does not have to be asked of the model
- `proxy_exec(op, …)` — ops: `run` (non-blocking local), `reference` (blocking seal), `suite` (blocking run of all cases × sweeps), `benchmark_create` (reference + one-case suite in one call), `cancel`
- `proxy_eval(op, …)` — a monotone optimization ratchet. The per-op call contract lives in the tool's own docstring, which is what the model reads; what follows is the architecture behind it.
  - **The proxy at `proxy_source_path` is a HARNESS, never the subject.** It runs the code and prints metrics; `optimize_paths` names the real sources it exercises — imported, linked or loaded — and is what the ratchet may edit. `init` refuses an empty `optimize_paths`, a path outside the workspace, and `proxy_source_path` appearing among them; that last refusal is what makes a self-contained copy of the solver inexpressible, rather than merely discouraged.
  - **Ops.** `profile` (one profiled execution of the tree as it stands, never a measurement), `init` (snapshots the `optimize_paths` **tree** as the baseline — a re-init never moves an existing one, or it would promote already-optimised code to "the original"), `configure`, `run`, `stop`, `reset` (back to the baseline tree), `reset_to_best` (back to the tree of the best *accepted* run), `reset_to_request` (back to the tree an R&D request started from, before each of its variants), `apply_run` (a run's own edit, from the tree it was measured against to the tree it ran, put onto the files as they stand: near misses combined, then measured together), `rebaseline` (move the baseline, archiving the ledger instead of destroying it, and freezing the session the map drew first, `graph_kept`), `end`. Both restores are all-or-nothing: a per-file best would assemble file A from one run beside file B from another — a combination that was never measured and can still run.
  - **Verdicts.** `results` returns **accept** (feasible + improves an objective, worse on none → new best-so-far), **reject** (no gain, or a constraint broken → revert with `reset_to_best`), **tradeoff** (better on one objective, worse on another past its tolerance: not the best, its stall not counted, until the agent judges it with `proxy_judge(run_id, decision, reason)`: `accept` makes it the best, `reject` leaves it, and `reject` on the best takes it back, the best before it returning — `_eval_ratchet.judge_run` finds the session whose ledger holds the run), **stalled** or **converged**. After `max_stall` runs without a gain the session is `converged` only when the best is within `NEAR_BOUND` (1.5×) of the hardware's bound, or after a review: far from it, or with no bound known, it is `stalled` first, its stall reset, and `results` asks for the bound to be worked out and declared (the spec's `bound` and `bound_basis`) and for a profile down to the instructions; a second streak converges, saying how far from the bound the best stays. A rejection says what its version did, not whether its idea was wrong: `regressed` (worse than the best past `max(2 × margin, 5 %)`: the runner profiles it after the verdict and `results` sets `where_time_goes_best` beside its own, asking for `level=['kernel', 'asm']` or `['counters', 'asm']` before the reset) or `near_miss` (better by less than the margin: on record for `apply_run`); `axes_tried` lists `near_misses`, `regressed` and `not_kept` apart. A constraint relative to the baseline (`of_baseline`) is checked with the verdict; with `precision_floor` an error to the reference may reach what the sealed field's type allows (`dtype`, recorded at sealing: 1e-5 in float32, 1e-10 in float64), since a reordered sum is not a wrong one. Feasibility = all `requirements` pass, including numerical invariants (`l2_rel`/`linf_rel`/`finite`/`conservation_residual`/`convergence_order`) which the server computes. Those names are **reserved**: values the proxy prints for them are stripped before evaluation (`reserved_metrics_ignored` records the drops), so the code under optimization cannot satisfy its own acceptance constraints. `init`/`configure` reject reference-dependent requirements when no sealed reference (or registry `conserved_metric`) backs them.
  - **The build is part of the run.** A compiled project declares `metadata={"build_cmd": …}` and the server runs it once per evaluation run, before any case (`shared/bench/build.py`). Not a convenience: the ratchet fingerprints sources only, so an unbuilt binary would be measured and *accepted* against code that never ran, and `reset_to_best` would restore sources while leaving the rejected attempt's artifact in place. A failed build ends the run with no verdict and no ledger entry; `results` returns the build log tail rather than "may still be in progress". Build time sits outside the measurement budget and is paid once per run whatever `repeat` is.
  - **Incrementality is the project's build system's job**, which decides from mtimes — so three things are settled deliberately so as not to defeat it. (1) `tree_snapshot` stamps restored files as new, but **only those whose content actually differs**: a fresh mtime is an instruction to recompile, and giving one to a byte-identical file is a false instruction. Stamping the whole tracked set made every `reset_to_best` undoing a one-file edit cost a full rebuild — and that restore happens on **every rejected iteration**, the ratchet's nominal case. Both backends decide by content, never by stat (git by blob sha through `ls-tree`/`hash-object`, which consults no index; the copy fallback by reading both files — not through `filecmp`, whose cache is keyed on (size, mtime) and would answer "identical" for an edit landing in the same filesystem tick as the restore), and a failed probe degrades to the unconditional checkout — towards rebuilding too much, never towards not restoring. (2) `build_cwd` is kept **as declared**, symlinks unresolved, and exported as `PWD` — the only channel that carries the spelling, since the child's `getcwd()` comes back resolved whichever one `Popen` was handed, while CMake compares against the logical path it was configured with. (3) `build.log` records the effective toolchain (`CC`/`CXX`/`FC`/`CCACHE_DIR`/…) and whether `ccache` resolved on the build's own PATH, which `build_env` on the registration can pin; a ccache miss otherwise looks exactly like "it rebuilt everything again" and leaves nothing to read.
  - **What a restore answers.** `restore()` returns the paths it actually wrote — `None` on failure, and an **empty list is a success** (the tree was already in that state) — which `reset`/`reset_to_best` report as `restored` + `unchanged`.
  - **Per-session state** under `opt_runs/<proxy>/`: `best.json` pointing at a **tree snapshot** (`_lib/tree_snapshot.py` — a shadow git repository at `proxy_bench/opt.git` whose work tree is the workspace and which only ever adds `optimize_paths`, so the user's own `.git` is never touched and the workspace need not be a repository; a per-run directory copy is the fallback where git is unavailable, with the same atomicity), append-only `ledger.jsonl`, and a per-run frozen `ratchet.json`. The snapshot is taken at LAUNCH (`tree_at_launch.json`), so what is accepted is the code that produced the run and not whatever the files hold when it settles. The first run must be launched from the baseline tree — `prepare_run` refuses otherwise — because without a measurement of the untouched code every later number is an assertion rather than a comparison. A run that measured no value of the metric is no baseline and no best: the gate stays closed; a measured baseline is kept and profiled even when it fails its requirements, and the first feasible run after it is accepted. The ratchet is settled **by the runner at run completion** (flock-serialized, idempotent, `_ops/_eval_ratchet.py`): ledger and best are the source of truth even if the agent never calls `results`, which replays the frozen verdict.
  - **Direct execution is blocked** while a session is active — the client refuses to run the proxy source/executable through the exec surface (`bash_run`); see `POLICY.md` → Proxy Direct-Execution Guard.
  - `op='run'` accepts `background=True` (cap `BACKGROUNDABLE`): the result carries a `background_job` descriptor so the WebSocket worker watches the detached run off the critical path, notifies the UI (`job_complete`), and auto-resumes the agent with the verdict. Degrades safely in the CLI (no watcher → normal polling).
  - `proxy_eval_status()` returns `background_jobs` while the run it reports is `running` or `pending`, the same re-arming handle `bash_job` and `cluster_job_status` carry. `cluster_job_status` withholds it for a job another conversation submitted — reading a sibling's job stays allowed, adopting it does not, since the wake would be routed to whichever agent registered the watch.

Tools (cluster, `CLUSTER_SUBMIT`):
- `proxy_cluster(op, partition, …)` — ops: `run` (single job), `suite` (one job per case × sweep), `eval` (optimization run), `reference` and `benchmark_create` (`proxy_exec`'s, run on the node by `batch.submit_job`: the proxy built there and its output sealed with the node's machine, the route when the host running MIMIR cannot run the code, or not as the nodes do — no GPU, another architecture); carries a `risk_note` shown in the approval prompt. `run`, `eval`, `reference` and `benchmark_create` return a `background_job` descriptor unconditionally: `sbatch` and `bsub` answer while the job is still queued, so there is no variant of the call that carries a result, and a submission with no handle is a job nothing is watching — the agent ends its turn and is never resumed. `run` is watched through `proxy_get(op='run_status', run_id=…)`, `eval` through `proxy_eval_status()`; `background=` is accepted for symmetry with `proxy_eval` and ignored. `suite` submits many jobs under one answer, which the single-descriptor shape cannot express — aggregate it with `proxy_get(op='report', …)` once they finish. All three ops accept `constraint` and `nodelist`: a partition says which queue, a feature expression says which hardware inside it, and the header carried neither before. Both land in `#SBATCH` or `#BSUB` lines rather than in a shell, so `validate_target` (`shared/cluster/script.py`, shared with the HPC server) refuses anything outside Slurm's feature grammar, and `validate_slurm_token` does the same for the `build_*` fields, which are not part of a node target — a newline in any of these values would otherwise append directives of the caller's choosing.
  - All three ops also accept `comment` — free text stored with the job and read back by `sacct -j <id> -o Comment`, so a queue of near-identical submissions says what each one was for; one `comment` labels every job of a `suite`, and a split build/run `eval` puts the same text on both jobs. Being free text it gets the looser check: `validate_slurm_comment` refuses control characters and anything over 512 characters, and the value is `shlex.quote`d so spaces stay one directive value.
  - `ntasks` for an MPI proxy. `exclusive` defaults to on for `eval` and `suite` (timings) and off for `run`. The batch header comes from the host's backend (`shared/schedulers`: `#SBATCH` or `#BSUB`), shared with `cluster_submit`.
  - Everything runs on the node — the build too, unless a `build_partition` splits it onto another (below). The runner and the post-run step run under a Python found on the node for what they import ("Which Python a job runs on the node", above).
  - **Build/run decoupling** (`op='eval'`). A node dedicated to GPU simulation is not a node to compile on, and the node that compiles fastest is not the hardware anyone wants a number from — yet one `sbatch` carrying `_proxy_runner.py` gave both phases the same partition and the same node.
    - A `build_partition` in the registration — said once, since the ratchet submits the same run hundreds of times — splits the submission in two: a job running `--phase build`, and a job running `--phase run` chained behind it with `--dependency=afterok`. `_lib/placement.py` owns the resolution (the registration's metadata, else the run phase's own value; the placement fields are validated at registration, since they land in directive lines), and `constraint`/`nodelist`/`gpus` are never inherited, since inheriting them would pin the build to the hardware the split exists to keep it off.
    - Both halves share one run directory — `build.json`, `tree_at_launch.json` and the built executable are how they reach each other — which assumes the build node and the run node see the same filesystem.
    - `--kill-on-invalid-dep=yes` is not decoration: without it a run job whose build failed sits `PENDING` indefinitely and whatever is watching it waits exactly as long. `slurm_job_id` stays the **run** job, so every existing watcher is unchanged, and `build_slurm_job_id` holds the other half; `cancel_run` scancels both, and `run_state` reads a failed `build.json` as `crashed` rather than reporting a pending job Slurm has yet to reap.
    - The build half writes no `metrics.json` (that file is what makes a run read as finished) and the run half refuses to measure when the build report is missing or failed — a chain edited by hand would otherwise measure whatever binary was lying around and report it as this tree's number.
    - With no build partition anywhere, or a proxy that declares no build, it is one job and one `--phase all`, byte-for-byte the script it was before.
  - **Measurement policy.** A timing metric (`NOISY_METRICS`, `best_time_s` and `total_time_s` included) is measured three times per case by default; the run-level ones take their spread from the cases' `time_s` replicates (`ratchet.replicate_metric`), so a merge has a noise floor of its own and its `flagged` kernels clear it.
  - **Machine pinning.** Each eval run writes `machine.json` (host, context, `machine_signature`, and `power`: governors, frequency bounds, turbo, from `cluster/cpu_facts.power_state`) where it runs. The baseline run pins the session to its signature and its clock settings. A later run with a timing metric on another signature, or under other clock settings, gets the verdict `incomparable` (`unjudged`: `machine` or `clock settings`): best and stall do not move, and the next step is to run where the baseline ran or to `rebaseline` on the target. `rebaseline` clears the pin.
  - **The measurement pinned.** What measures the code is pinned beside the code: `_lib/measurement.fingerprint` digests the harness (`proxy_source_path`), the suite's cases, the registration's `RUN_FIELDS` (executable, run template, param file and its content, output format, conserved metric, the build triple) with the session's Python, and the cited references (config and metrics). Each run's config keeps the digest it launched with; the baseline pins it (a session from before the pin is pinned at its next run), and `eval_runs.prepare_run` refuses a run whose measurement moved, naming what moved (`measurement.changed`), until it is put back or the session rebaselined. `rebaseline` adopts only a run measured as the session measures now. Build options the session optimises belong in a file of `optimize_paths` (a Makefile), which the snapshot versions; the registered `build_cmd` is part of the measurement.
  - **A reference's machine.** An error to a sealed reference (`metric_catalog.REFERENCE_ERRORS`: `l2_rel`, `linf_rel`, `l2_abs`, `linf_abs`) holds the machine that sealed it as much as the run's. When an absolute threshold bounds one (`ratchet_store.bounded_references`: a case's own requirements, else the session's), a run whose `machine_signature` is not the reference's is `incomparable` (`unjudged`: `reference machine`, the outcome's `reference` naming it and both machines), the baseline included, and the next step is to seal it again where the session runs (`proxy_cluster(op='reference')`) or to bound the error `of_baseline`, which is read against the baseline's own error and so takes the machines in. A local `proxy_eval(op='run')` says it before the run is spent (`eval_runs.run`, probing this machine only when such a bound exists). A reference or a run that recorded no machine is not held back. Other accuracy metrics are never held back.
  - **Judged on the draws.** Each case keeps its draws of the primary (`primary_replicates`) beside their median, its spread (the range, or the interquartile range from five draws), and how far the busiest core's clock moved across them (`freq_drift`, the median clock of each draw, read every 0.2 s by a thread). The ratchet combines a run's draws across cases as its value is combined (`ratchet.run_series`) and keeps the best's with it (`best.json` `replicates`). With draws on both sides, a gain on the primary counts only when the one-sided Mann–Whitney test (`ratchet.rank_test`, exact over the orderings while they are few, normal past that) gives at most `RANK_ALPHA` (0.05) and the median clears `min_improvement`, `margin_source: "rank test"`; a loss the same way. A reject whose median cleared the margin is a near miss with `rank_refused`, and a cheap one is advised to be drawn again with nine. A baseline whose draws spread past `noise_limit` (`NOISE_CEILING`, 50 %, or a wider margin) is `noisy`: nothing is recorded, and the advice is to quiet the machine. A case whose clock moved past `FREQ_DRIFT_LIMIT` (3 %) while its draws spread as much is judged, with a `clock_warning`.
  - **One measure at a time.** The timed cases of a run, and a profile, hold this machine's measure (`_lib/measure_queue.py`): a lock in a node-local private directory (`<tmp>/mimir-measure-<uid>`, or `MIMIR_MEASURE_LOCK_DIR`) every session of every project shares, the build staying outside. A run waiting is in phase `queued`, naming the run ahead, and its metrics keep `measure` (`mode`, `waited_s`). `proxy_eval(op='configure', measure='concurrent')` opts a session out.
  - **Not on a login node.** `proxy_eval(op='run')` on a cluster's login node is refused, pointing at `proxy_cluster(op='eval')`; `on_login=True` measures there anyway. `configure` also takes `repeat` and `min_improvement`.
  - **A rebaseline that costs no run.** When a judged run measured exactly the tree as it stands (its launch fingerprint), feasibly and with a spread under `noise_limit`, `rebaseline` adopts it as the new baseline's measure (`adopted_run`): its machine pins the session, its spread is the noise floor, it is the best with its draws, and the next step is the next edit. A run taken on this machine is adopted only under the clock settings it has now; one taken elsewhere is adopted and the next run is compared to it there.
  - **The machine's peaks.** The hardware bound of a stall (`_eval_ratchet._bound`) takes the registration's peaks and measures those it lacks (`profiling/peaks.py`: a STREAM triad compiled with OpenMP on every core, else a NumPy copy on one thread, a lower bound; a DGEMM through NumPy's BLAS), once per machine signature, kept in the state directory (a file per signature); the bound's basis says which.
  - **A profiler named.** `proxy_eval(op='profile', tool=...)` passes `profile_tool` to the runner, and `profiling.profile` runs that sampler (`cpu.TOOLS`) in place of `choose`'s, or answers why it cannot run here (`cpu.usable`); the profile on file is not reused for a sampled level then, since it was another tool's.
  - **Scaling.** `level='scaling'` (`profiling/scaling.py`) times the longest case at 1, 2, 4… threads up to the cores this process may use (`OMP_NUM_THREADS` and the BLAS libraries' variables, threads bound close), the median of three each, and gives each count's speedup, efficiency and Karp–Flatt fraction, Amdahl's serial fraction fitted to them all and the speedup it caps, with a diagnosis when efficiency falls under half. An MPI run is not scaled by threads.
  - **Bounded listings.** `op='runs'` lists the newest `RUNS_SHOWN` (20) runs and the best whatever its age, with `omitted`; `op='graph'` shows at most `GRAPH_MAX_RUNS` (40) a session, its kept runs and near misses first, then the newest, with `omitted` on its axis.
  - **An axis in a copy.** `proxy_manage(op='fork', name, axis)` (`_ops/fork.py`), called by a sub-agent in its copy (`MCP_FILES_ROOT` the copy, the store shared through `MIMIR_PROXY_BENCH_DIR`; for a proxy living elsewhere, a copy of its tree, `spawn_agent(root=<its root>)`, which `proxy_merge(op='plan')` writes into the call it proposes), registers `<name>-<axis>` with the parent's entry, every path under the parent's root (its config's `root`) moved to the copy's, and opens a session with the parent's spec, margin, stall, repeat and measure mode (`fork`: `parent`, `axis`). Its baseline is the copy's start, measured by its first run. Refused in the parent's own tree, and when the copy lacks a file the session measures (it starts from the last commit).
  - **What a session cost.** `proxy_eval_status(op='efficiency')` (`_ops/efficiency.py`) reads every run directory (a rebaseline never moves them): its runs by verdict, its time worked (each run's span from its config's `started_at` to its metrics' `completed_at`, the gaps under half an hour between them included, longer ones set apart as idle), building (`build_s`) and measuring (the cases' wall time by their draws), and the gain its best holds over its baseline with the best's `p_value` and per hour worked. A build costing more than measuring is said.
  - **What a run changed.** Each ledger row records the best it was judged against (`incumbent_run_id`); `ratchet.incumbent_of` names that run (an older row: the best before it) and `incumbent_tree` its launch tree, for the graph, `axes_tried`, the code map's steps, `apply_run` and `patch` alike. `apply_run` puts the change from there to the run's tree onto the files, and `proxy_eval_status(op='patch')` shows it as unified diffs (`tree_snapshot.patch`, on the git and copy backends alike), cut at 200 kB, or against another run (`run_b`).
  - **What an edit compiles again.** At the baseline, when the build took a minute or more, `shared/bench/build_trace.py` reads the dependencies the build tools left under the session's root — `ninja -t deps` where there is a `build.ninja`, make-format files elsewhere (`*.d`, `.deps/*.Po`, `depend.make`, `compiler_depend.make`, a relative path resolved against the directory the compiler ran in) — and the outcome's `build_note` names the files optimised whose edit compiles more than five others again.
  - **Amdahl's ceiling of an edit.** Before a run is spent (`eval_runs.prepare_run`, after the launch snapshot), `_ops/eval_ceiling.py` compares its tree with the best run's (`tree_snapshot.changed`) and reads the best run's profile: each file's `reach` (the share of the stacks it is on, anywhere; for cProfile its functions' cumulative times added, an upper bound) over the changed files and, for compiled code, the files built in one unit with them (`ceiling.compiled_with`, from `build_trace.rules_under`), plus what the profile cannot place (`outside`, as a thread pool may be the code's; not for cProfile, which sees the main thread only), plus three standard errors of that share (for cProfile and callgrind, whose shares are not time, half the share, at least `DETERMINISTIC_MARGIN`, 1 %). Under `min_improvement` the run is refused unless `beyond_ceiling` says what the edit changes past the profile; the run's config keeps `ceiling` and `beyond_ceiling`, the ledger and the outcome too, and an accepted gain past it carries a `ceiling_note`. Unknown, so nothing is refused, for an objective other than a single time to minimise, without a profile of the best run (or with fewer than `MIN_SAMPLES`, 50), with a GPU, and when a changed file is not code a CPU profile places (`ceiling.SOURCE_EXT`) or is new. `proxy_eval_status(op='ceiling')` gives it for the files on disk; `proxy_cluster(op='eval')` takes `beyond_ceiling` and `axis` too.
  - **A long build is said.** A run whose build took more than `BUILD_WARNED_S` (120 s) and more than twice what it measured carries a `build_warning`: make the build cheap before the next variant.

Param file system:
- Each registration optionally includes a `param_file_template` (inline text), a `param_file_path` (path relative to the executable), and a `param_file_format` (`text`/`json`/`yaml`/`fortran_namelist`/`ini`).
- The template supports `{executable}`, `{output_file}`, `{param_file}`, and `{extra_params}` placeholders inside `run_cmd_template`; any additional `{key}` token is filled from `param_overrides`.
- Per-run `param_overrides` replace `{key}` tokens in the rendered template AND patch `key = value` / `key=value` lines via regex, so they work with Fortran namelists, INI files, and free-text parameter files without format-specific parsing.

Proxy output protocol:
- The proxy writes a `PROXY_METRICS_BEGIN … PROXY_METRICS_END` block to stdout with `key=value` pairs.
- A special `output_file=<path>` key triggers the server to copy the named file into the run directory and include it in output comparisons.
- Optional roofline keys: `flops` (total FP operations), `bytes_moved` (bytes transferred), `time_s` (wall time). Roofline peaks come from the registration `metadata` (`peak_gflops_per_s`, `peak_bandwidth_gbytes_per_s`) only; unset means no roofline row rather than a guessed ceiling.
- If no block markers are found, the server falls back to scanning the last stdout lines for `KEY=VALUE` (single-token RHS only).

Storage: everything lives under `<root>/proxy_bench/`, the root being the directory the
proxy lives in (`root` on every tool; empty, the workspace, whose store
`MIMIR_PROXY_BENCH_DIR` overrides): `registry.json`, `references/`, `runs/<proxy>/<timestamp>/`,
`suites/<name>/`, `opt_runs/<proxy>/`, `scaffolds/`, `harnesses/` (where a hand-written
`proxy_source_path` belongs) and the `opt.git` snapshot repository. With the project, so
deleting the project resets the experiment; never in its commits (`store.py`, `remember`).

The optimization runner (`_proxy_runner.py`, launched through `_launch.py` with
`--run-dir <dir> --root <root> --store <store> [--phase all|build|run]`) reads `<run-dir>/config.json`:

```
{"proxy_name": str, "benchmark_name": str,
 "requirements": [{"metric", "operator", "threshold"}],
 "python_executable": str?, "deadline_s": float? (24 h), "per_case_timeout_s": float?,
 "convergence": {"h_param", "error_metric"}?, "partition": str?,
 "placement": {"run": {...}, "build": {...}}?}
```

and reports on stdout in lines the results op parses:

```
[proxy_runner] case=<case_id> sweep=<idx> time_s=<n> passed=<T/F> [<metric>=<v> ...]
[proxy_runner] summary cases_passed=<n> cases_total=<m> all_passed=<T/F> best_case=<id> best_time_s=<n>
```

Suite case schema (for `proxy_manage(op='suite_define')`):
```json
{"case_id": "baseline_32", "description": "baseline at size 32",
 "scope": "full", "proxy_name": "myproxy_v2", "reference_name": "myproxy_ref",
 "param_sweeps": [{"size": 32}, {"size": 64}], "extra_params": "",
 "metrics": ["iterations", "memory_mb"]}
```
`scope` is `"full"` (whole proxy) or `"component"` (extracted harness). A case may carry its own `"requirements"`, which then replace the session's for it (a merge's suite holds each source's cases with that source's). Its `metrics.json` holds `best_time_s` (the fastest passing case) and `total_time_s` (every case at its fastest passing configuration, summed; null when one has none), either a session's `primary_metric`.

Optimization ratchet (see also the `proxy-optimize` skill):
`proxy_eval(op='init', primary_metric=…)` → `proxy_eval(op='run')`, which waits and answers with the
verdict (`proxy_eval_status(op='results')` replays it) → follow the `verdict`: **accept** → edit source to
improve further → run; **reject** → `proxy_eval(op='reset_to_best')` → try a different
edit → run (a regression diagnosed first, a near miss kept for `apply_run`); **tradeoff** →
`proxy_judge`; **stalled** → work out the bound, profile, edit → run; **converged** →
`proxy_eval(op='reset_to_best')` → summarize.
Companion script: `_proxy_runner.py` — standalone subprocess runner (not an MCP server). Reads `<run-dir>/config.json`, executes the full benchmark suite, evaluates requirements, and writes `<run-dir>/metrics.json`; its `[proxy_runner]` log lines are what `proxy_eval_status(op='results')` parses.

Storage layout (all under `<root>/proxy_bench/`):
- `registry.json` (+ `.lock`) — registered proxy metadata
- `references/<name>/` — sealed reference datasets (metrics + output files)
- `runs/<proxy_name>/<timestamp>/` — per-run outputs, metrics, param file, postrun.py; `runs/<proxy_name>/active` symlink to the most-recent run
- `suites/<name>/suite.json` + `suites/<name>/results/<timestamp>/summary.json` (+ per-case `run_dir` pointers)
- `opt_runs/<proxy>/opt_config.json` (`ended_at` once `end` closed it) + timestamped run dirs + `active` symlink; ratchet state: `opt_runs/<proxy>/best.json` (best-so-far pointer to its tree snapshot in `opt.git`, for `reset_to_best`), `opt_runs/<proxy>/ledger.jsonl` (append-only per-run verdicts), and a frozen `ratchet.json` inside each run dir
- `scaffolds/<component>/` — generated harness files

Where a proxy lives, and whose it is:
- **Its root, not the agent's.** Every proxy tool takes `root`, the directory the proxy lives in; the store is that directory's own `proxy_bench/`, so an agent opened there later finds the proxy as its own. Nothing is kept between calls: each call names its proxy and, when it lives elsewhere, its root. The calls a reply proposes (`next_step`, `hint`, `recommendation`, `note`) are addressed at the tool boundary (`_addressed`): the proxy's name where the op takes one, the root when it is not the workspace's; a detached run's watcher handle carries them too (`Store.call_args`).
- **No session's.** No pointer says which proxy a conversation drives: an op without its `proxy_name` is refused. The seal is per proxy and global (`shared/exec_seals`, keyed on the store and the name): while an `opt_config` is open (not `ended_at`), running its harness or executable by hand is refused in every session, and whichever session calls `end` lifts it. A process still belongs to the session that launched it for stopping.

Safety model:
- Every mutating op requires `confirm=True`; unknown/missing-arg calls fail closed with a hint.
- **Registry concurrency**: register/update/unregister acquire `registry_lock()` (exclusive `fcntl.flock`) around the read-modify-write sequence.
- Runs are non-blocking (detached subprocess or Slurm job) — `reference`, `suite`, and `benchmark_create` are the blocking exceptions.
- PID recycling guard: starttime from `/proc/<pid>/stat` is stored alongside the PID; `is_running` rejects mismatching starttimes.
- Registry corruption: `json.JSONDecodeError` copies the file to `.corrupt` and raises `RuntimeError` before any write attempt.
- Batch-script injection safety: `build_batch_script` writes a `postrun.py` with all paths embedded as `repr()` literals; the batch script passes it via `shlex.quote`.
- `proxy_cluster` is the only `CLUSTER_SUBMIT` tool — the client's pre-submission guard holds the first submission each query until something has been validated locally.

---

When a server adds or removes a tool:
1. update this file
2. update `README.md` if the default-server capabilities changed materially
3. run `mimir/tests/test_server_contracts.py`
4. declare the tool's semantics so the client classifies it (see below)

If adding shared helper code used by multiple servers, put it in `shared/`
(cross-group utilities), `proxy/_lib/` (proxy-group helpers),
or a new group-local `_shared_<domain>.py` module — never duplicate it.

If the client registration set changes, also update:
- `mimir/client/config/servers.py` (`SERVERS` **and** `SERVER_DESCRIPTIONS`)
- the *Registered Servers* table in `README.md` (and its server count)
- the *Registered-by-default servers* list above

### Declaring tool capabilities (`shared/capabilities.py`)

The client derives every tool's *semantics* — which tools are sensitive,
plan-blocked, writes/edits, searches, validations, reads, cacheable, which args
carry paths, what approval fallbacks they have — from what the server **declares**,
not from hardcoded client-side lists. A tool declares this with the
`tool_caps(...)` helper, which returns the `meta`/`annotations` kwargs that ride
the MCP `Tool` model through `list_tools()`:

```python
from shared.capabilities import tool_caps, READ, SEARCH, EDIT, SENSITIVE

@mcp.tool(**tool_caps(kind="read", caps=[READ], path_args=["path"],
                      label="Reading file: {path}"))
def read_file_lines(path: str, start_line: int = 1, end_line: int = 200) -> dict: ...

@mcp.tool(**tool_caps(kind="write", caps=[EDIT], path_args=["path"], sensitive=False))
def write_file(path: str, content: str) -> dict: ...
```

`kind` is the tool's **family of work** — the word its activity row shows, and the icon
the UI draws beside it, from the one declaration. The vocabulary is `TOOL_KINDS`, next
to the capabilities and read by the client from the same module.
It is a family and never a tool's identity: several tools share one, and
`test_phase_b_servers` fails a tool that declares none. It is declared rather than derived
because the distinctions that matter are invisible in the capability flags — nothing tells
`symbolic` apart from `evaluate`, and nothing marks `proxy_eval` as the one proxy tool
that launches a run. A tool from a third-party server that declares none still gets a
family derived from its capabilities (`kind_for`), so it renders correctly regardless.

Pure tools, which declare no capabilities at all, still declare a `kind`: the row is
drawn for every call, not only for the classified ones.

The capability vocabulary is defined once in `shared/capabilities.py`, which
`client/tools/capabilities.py` re-exports; the per-flag reference table lives in
[`PLUGINS_DETAILED.md`](PLUGINS_DETAILED.md#tool-capabilities) — this file does not
re-list it. Declare only the kinds
that matter to a policy; umbrella flags the client can *derive* are not declarable
(`is_write` = `EDIT`∪`CONTENT_WRITE`∪`REMOVE`; `clears_edit_loop` = `READ`∪`VALIDATE`),
so declaring e.g. a writer's `EDIT` is enough — no separate "is-write" flag to forget.
No first-party tool carries `VALIDATE` (the stack validates through the `bash` server),
but it stays declarable so an extension-pack server can ship its own validator.
The client reads
`tool.meta["mimir"]` first (authoritative), then standard
`readOnlyHint`/`destructiveHint` annotations, then a conservative default —
**there is no static fallback table**. Classification is owned entirely by the
servers and lives in the per-agent live registry (`agent.tool_caps`). At startup
the client logs the connected tools that declared no caps, so a tool that forgot to
declare surfaces instead of silently losing its policy/approval/caching semantics.

**Status:** every classified first-party tool (across `files`, `search`, `code_intel`,
`bash`, `web`, `memory`, `todo`, `hpc`,
`proxy`) self-declares via
`@mcp.tool(**tool_caps(...))`. Pure tools (math, string, datetime ops, read-only
queries/advisors) declare no *capability* — they correctly carry none — but do declare
their `kind`.
The expected classification is the golden oracle in `mimir/tests/support/golden_caps.py`;
`test_phase_b_servers.py` AST-parses every decorator and asserts the resulting
registry reproduces it. A new server "just works": declare each tool's caps and the
client classifies it for policy/approval/caching/labels with **zero client edits**.
