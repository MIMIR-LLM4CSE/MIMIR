# MIMIR

> **MIMIR docs** — [Overview](README.md) · [Architecture](docs/ARCHITECTURE.md) · [Setup](docs/SETUP.md) · [Policy](docs/POLICY.md) · [Client internals](docs/CLIENT_DETAILED.md) · [Servers](docs/SERVERS_DETAILED.md) · [Extension](docs/EXTENSION_DETAILED.md) · [Plugins](docs/PLUGINS_DETAILED.md)

> **M**athematical **I**ntelligence: **M**odeling, **I**mplementation, **R**untime — *from math to HPC.*

Named after [Mímir](https://en.wikipedia.org/wiki/M%C3%ADmir), the Norse keeper of wisdom.
The acronym traces the agent's pipeline — **M**ath → **M**odeling → **I**mplementation →
**R**untime (HPC) — with **I**ntelligence binding the stages together.

A local AI agent that connects to multiple [MCP](https://modelcontextprotocol.io/) tool
servers and reasons over them using a selectable LLM backend: [Ollama](https://ollama.com/)
vLLM, or Ray Serve (OpenAI-compatible API).

**MIMIR is used from VS Code**: a panel streams the agent's work, raises its approval
cards and its questions, shows its runs on the cluster, maps the workspace's code and
where a bench's trials spend their time, and keeps its conversations. The
terminal client is the development harness — to try a model, debug a server or replay a
turn — see [The terminal, for development](#the-terminal-for-development).

The client in [`client/agent_core.py`](mimir/client/agent_core.py) runs a simple loop:
start each MCP server as a stdio child process, discover every tool and its JSON schema,
expose those tools to the backend, route each call to the right server, and repeat until the
model produces a final answer. Three modes are available: `agent` (every tool), `plan`
(read-only exploration ending in a plan you approve) and `ask` (read-only questions).

On top of that loop sits a policy and context layer:

- **Safety** — approval before sensitive actions, discovery-before-write checks, and
  validation-gated completion (no "done" while edits are unvalidated).
- **Honest completion** — every answer carries a machine-recorded verification ledger,
  kept in the model's history rather than in the chat (`/ledger` expands it in the CLI):
  what was written, how strongly each file was actually checked, and an explicit note
  when nothing showed that the checks *discriminate* — that they tell working code from
  broken code. A check seen failing before the fix and passing after counts; one that was
  only ever green does not. "The tests passed" and "the result is correct" are tracked as
  different claims, for any language, not just numerical code.
- **Every modified file is checked, on any machine** — the one required check runs inside
  MIMIR rather than as a binary on the PATH: a stdlib parser where one exists (Python,
  JSON, TOML, XML, INI — MIMIR is itself a Python process, so these are free), a structural
  scan (unbalanced delimiters, unterminated comment, leftover conflict marker) for every
  other text file. One sweep at the conclusion gate, on final content, so an edit loop is
  read once. A linter or compiler the model chooses to run raises the strength recorded,
  and is never required.
- **Exit 0 is not a result** — a linter or compiler validates on its exit code, because its
  output *is* the verdict. Anything that *executes* leaves the file unvalidated until the
  model reports what the output showed, through a dedicated tool call rather than a line in
  the chat, which is then recorded as the model's claim, next to but never mixed with what
  the machine observed. Judging arbitrary output — fields, convergence tables, plots, logs —
  is the one thing no parser generalises over, so it is asked of the model rather than
  guessed at.
- **Context efficiency** — per-query read caching, cross-query carry of discovery state
  with staleness eviction, and token-budget history trimming + compaction. Nothing about
  the repository or the machine is injected up front: both are discovered on demand, by
  the model's own tool calls.
- **Throughput & UX** — real-time token streaming and parallel dispatch of independent calls.
- **Skills** — methodology playbooks the model loads by name, at the step its own
  reading says one applies.

### Companion docs

The README is an overview; the authoritative detail lives in dedicated docs:

| Doc | Covers |
|-----|--------|
| [`SETUP.md`](docs/SETUP.md) | Full setup: install, LLM backends, environment, VS Code extension |
| [`ARCHITECTURE.md`](docs/ARCHITECTURE.md) | The client's internal dependency graph, layer by layer |
| [`POLICY.md`](docs/POLICY.md) | Policy behaviour, completion gating, enforcement levels |
| [`CLIENT_DETAILED.md`](docs/CLIENT_DETAILED.md) | Client architecture and execution flow |
| [`SERVERS_DETAILED.md`](docs/SERVERS_DETAILED.md) | Per-server tool catalog |
| [`EXTENSION_DETAILED.md`](docs/EXTENSION_DETAILED.md) | VS Code extension frontend internals |
| [`PLUGINS_DETAILED.md`](docs/PLUGINS_DETAILED.md) | Authoring skills, servers, policies, nudges, base prompt |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Dev environment, running the tests, opening a PR |

Tunable thresholds (timeouts, history/compaction budgets, context sizes) are
centralized in [`client/config/limits.py`](mimir/client/config/limits.py).

## Quick start

Two commands. MIMIR talks to an LLM server you already run — a vLLM, Ray Serve or
Ollama endpoint reachable over HTTP, or the Anthropic API.

```bash
git clone https://github.com/MIMIR-LLM4CSE/MIMIR.git && cd MIMIR
./install.sh
```

`install.sh` fetches a portable Python 3.10, creates `.venv-<os>-<arch>` (e.g.
`.venv-linux-x86_64`), installs the package with a smoke test, and — when
`npm` is available — builds and installs the VS Code extension.
[SETUP.md §6a](docs/SETUP.md#6a-get-nodejs-and-npm) explains how to get Node.js and npm if
it is missing; re-run `./install.sh` afterwards.

Then reload the VS Code window, open the MIMIR panel, pick a backend, and type the
address of your server (`http://<host>:8000` for vLLM or Ray Serve,
`http://<host>:11434` for Ollama). The model list fills itself from that address, and
the panel starts the agent's server for you. Nothing goes in `.vscode/settings.json`.

See [`SETUP.md`](docs/SETUP.md) for backends, environment variables, and the extension.

## The terminal, for development

The same agent runs without the panel — the engine, the servers and the guardrails are
shared; only the front-end differs. Use it to try a model or a backend, debug an MCP
server, or replay a turn while working on MIMIR itself:

```bash
source .venv-linux-x86_64/bin/activate
export VLLM_BASE_URL=http://<host>:8000    # vLLM is the default backend
cd /path/to/your/project                   # becomes the sandbox root
mimir                                      # interactive CLI
```

`mimir/runner` drives the agent unattended over a benchmark's tasks (a `BenchmarkAdapter`
supplies the tasks and scores the answers), for measuring the agent rather than using it.
`python -m mimir.evals` repeats a benchmark under prose variants and compares them — see
[CONTRIBUTING.md](CONTRIBUTING.md#changing-the-prose-measure-first).

## Installation

**Prerequisites:** Python ≥ 3.10 and one LLM server you can reach over HTTP — a vLLM
OpenAI-compatible endpoint (the default, e.g. `http://127.0.0.1:8000`), a
[Ray Serve LLM](https://docs.ray.io/en/latest/serve/llm/serving-llms.html) router,
an [Ollama](https://ollama.com/) server, or an Anthropic API key. MIMIR connects to
it; it never starts or schedules it.

```bash
pip install ".[vllm]"                          # the `mimir-server` the panel starts, and the `mimir` CLI
export VLLM_BASE_URL=http://<node>:8000        # vLLM is the default backend

# Ray Serve instead — the same OpenAI API, with the cluster placing and scaling the
# vLLM engines behind it (replicas, autoscaling and GPU placement are Ray's side):
#   pip install ".[ray]" && export LLM_BACKEND=ray RAY_BASE_URL=http://<head>:8000

# Ollama instead:
#   pip install ".[ollama]" && export LLM_BACKEND=ollama && ollama pull qwen3:8b

# Claude API instead:
#   pip install ".[anthropic]" && export LLM_BACKEND=anthropic ANTHROPIC_API_KEY=sk-ant-...
```

`pip install -r mimir/requirements.txt` still installs the same core dependencies, but it
does **not** register the `mimir` / `mimir-server` commands; from a bare repo checkout the
CLI is then `python -m mimir.client.ui.cli.main`. See [`SETUP.md`](docs/SETUP.md) §2.

Optional extras: `sudo apt-get install gfortran` for Fortran compilation;
`GITHUB_TOKEN` to raise GitHub API limits.

### Configuration

| Environment variable | Default | Purpose |
|----------------------|---------|---------|
| `LLM_BACKEND` | `vllm` | Backend selector: `vllm`, `ray`, `ollama`, or `anthropic` |
| `MIMIR_DEFAULT_MODEL` | *(empty)* | Model selected at startup; overridden by `--model` or the UI |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama API endpoint |
| `ANTHROPIC_API_KEY` | *(none)* | Key for the `anthropic` backend |
| `VLLM_BASE_URL` | `http://127.0.0.1:8000` | vLLM API base URL (client appends `/v1` if needed) |
| `VLLM_API_KEY` | `EMPTY` | API key for vLLM OpenAI-compatible calls |
| `RAY_BASE_URL` | `http://127.0.0.1:8000` | Ray Serve LLM router URL, route prefix included (client appends `/v1`) |
| `RAY_API_KEY` | `EMPTY` | API key for the Ray Serve router |
| `MIMIR_RAY_MAX_MODEL_LEN` | *(unset)* | Pin the context window when the Ray router does not report `max_model_len` |
| `MIMIR_EMBED_MODEL` | *(empty; `nomic-embed-text` on Ollama)* | Embedding model for semantic memory search & tool ranking (required for vLLM and Ray; else lexical fallback) |
| `MIMIR_MODULE_INDEX_BUDGET` | `600` | Seconds the background module-catalogue enrichment may spend (the name-level pass the user waits on is not affected) |
| `MIMIR_SERVER_IDLE_TTL` | `7200` | Seconds a server a conversation asked to keep stays up with nothing needing it — no client, every conversation concluded, no background run, no wake owed — before stopping itself. One nobody asked to keep stops after `MIMIR_DETACH_GRACE` instead |
| `MIMIR_DETACH_GRACE` | `30` | Seconds with no client attached before the window counts as gone: past it an unanswered card is set aside instead of waited on, and a server no conversation asked to be left running stops itself. Long enough that reloading the window does neither |
| `MCP_FILES_ROOT` | current working dir | Workspace root (guardrail on paths tools name — [not a sandbox](docs/SERVERS_DETAILED.md#scope-of-the-sandbox-read-this-before-trusting-confined)) |
| `GITHUB_TOKEN` | *(none)* | Raises GitHub API rate limits |
| `MIMIR_OLLAMA_NUM_CTX` | *(model's context length)* | Overrides the Ollama context window (`num_ctx`) |

The context-window budget is sized automatically from the backend (`max_model_len` for
vLLM and Ray, or Ollama's model context length), falling back to 200K/32K if it can't
be determined.
Reasoning is requested with `chat_template_kwargs.enable_thinking`, which thinking-capable
vLLM templates read and others ignore, so an unlisted model still gets its thinking;
[`vllm_model_profiles.json`](mimir/client/config/vllm_model_profiles.json) declares only the
models steered another way (gpt-oss's `reasoning_effort`, Nemotron-Ultra's system-prompt
directive) plus the per-model `enforcement` knob. Full backend and thinking-model setup
is documented in [`SETUP.md`](docs/SETUP.md).

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                             MimirAgent (client)                               │
│      backend.chat(model, messages, tools=[...]) (Ollama, vLLM or Ray)      │
│                                                                             │
│  shared/          shared response helpers, path sandboxing,         │
│                            text tools, module env, Slurm node parsing,       │
│                            embedding cache                                   │
│                                                                             │
│  workspace/                utilities/              agent_state/              │
│  ┌───────────────────┐     ┌───────────────────┐   ┌───────────────────┐     │
│  │ files             │     │ math              │   │ memory            │     │
│  │ search            │     │ strings           │   │ todo              │     │
│  │ code_intel (nav)  │     │ datetime          │   │ agent (spawn)     │     │
│  │ bash (exec/valid) │     │ symbolic_math     │   └───────────────────┘     │
│  └───────────────────┘     └───────────────────┘                             │
│                                                   interaction/               │
│                                                   ┌───────────────────┐      │
│  external/                 hpc/                   │ ask_user_question │      │
│  ┌───────────────────┐     ┌───────────────────┐  └───────────────────┘      │
│  │ github            │     │ hpc               │                             │
│  │ web               │     │ platform          │                             │
│  │ system            │     │ env               │                             │
│  └───────────────────┘     └───────────────────┘                             │
│                                                                             │
│  bench/                    lab/                                              │
│  ┌───────────────────┐     ┌───────────────────┐                             │
│  │ bench (setup,     │     │ lab (profile,     │                             │
│  │  try, decide,     │     │  map, fork,       │                             │
│  │  status)          │     │  merge)           │                             │
│  └───────────────────┘     └───────────────────┘                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

Each server runs as a child process connected over stdio (MCP standard). The agent discovers
all tools at startup and feeds their JSON-Schema definitions to the backend, which decides
which tools to call. The client is organized under `mimir/client/` into `config/` (static
config + tuning knobs), `context/` (execution-context schema + tool-capability registry),
`prompt/` (system-prompt building), `extensions/` (the user's
`.mimir/` servers / skills / plugins), `integration/` (MCP lifecycle), `guardrails/` (the
precondition pipeline **plus** the soft nudges + shared workflow state), `llm/` (the LLM
backends), `query_engine/` (the agentic loop), `tool_execution/` (arg normalization, caching, post-write
validation), the `MimirAgent` core (`agent_core.py`, at the client root — the engine every
frontend drives), and `ui/` (the CLI and WebSocket/VS Code frontends). See
[`CLIENT_DETAILED.md`](docs/CLIENT_DETAILED.md) for the full module breakdown.

### Agentic loop

When you ask a question, MIMIR first gets oriented (scans the project once and recalls what it
learned earlier), prepares the instructions for the AI model, then either just writes a plan
or enters a work loop where it repeatedly asks the model, runs the tools the model requests,
and feeds the results back — until the task is done. Every path ends with the same wrap-up
(save what was learned, apply any pending changes).

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontSize':'14px','lineColor':'#8b95a5','primaryBorderColor':'#5b6270'}}}%%
flowchart TD
    Q(["🧑 You ask a question"]) --> CTX["🗂️ Get oriented<br/><small>scan the project · recall earlier work</small>"]
    CTX --> SYS["📝 Prepare the instructions<br/><small>+ the skills that can be loaded</small>"]
    SYS --> MODE{"Just plan,<br/>or take action?"}
    MODE -->|plan| PLAN["🧭 Plan only<br/><small>gather evidence → write the answer</small>"]
    MODE -->|act| STEER

    subgraph LOOP ["&nbsp;🔁 Work loop &nbsp;·&nbsp; repeats until the work is done&nbsp;"]
        direction TB
        STEER["📥 Pick up anything you typed mid-run"] --> BUDGET["✂️ Keep the conversation within memory limits"]
        BUDGET --> PIN["📌 Remind the model what's been found so far"] --> CALL["🛰️ Ask the AI model<br/><small>vLLM / Ray / Ollama</small>"]
        CALL --> RESP["🧠 Read the model's reply"]
        RESP --> TC{"Did it ask to<br/>use tools?"}
        TC -->|yes| DISP["🛠️ Run the requested tools<br/><small>reads at once · writes one by one<br/>skip duplicates · avoid loops · time-limited</small>"]
        DISP --> INJ["➕ Feed the results back to the model"]
        INJ --> STEER
        TC -->|no| NUDGE{"Needs a nudge<br/>to finish properly?"}
        NUDGE -->|"yes"| STEER
    end

    NUDGE -->|no| DONE["✅ Wrap up<br/><small>save what was learned · apply pending changes</small>"]
    PLAN --> DONE
    DONE --> A(["💬 Answer"])

    classDef entry fill:#e8f0ff,stroke:#3b6fd4,stroke-width:2px,color:#1a2a4a;
    classDef prep fill:#eef7ee,stroke:#4a9d5b,color:#1e3a24;
    classDef step fill:#fff7e6,stroke:#d99a2b,color:#5a3d0a;
    classDef decision fill:#f3ecff,stroke:#8257d1,color:#2e1a52;
    classDef action fill:#fde9ec,stroke:#d1526b,color:#521a29;
    classDef done fill:#e6faf1,stroke:#1f9d6a,stroke-width:2px,color:#0f3d29;

    class Q,A entry;
    class CTX,SYS,PLAN prep;
    class STEER,BUDGET,PIN,CALL,RESP,INJ step;
    class MODE,TC,NUDGE decision;
    class DISP action;
    class DONE done;
```

## Registered Servers

The client registers these servers by default; the authoritative registry lives in
[`servers.py`](mimir/client/config/servers.py). Per-server tool details are in
[`SERVERS_DETAILED.md`](docs/SERVERS_DETAILED.md).

| Name | Main capabilities |
|------|-------------------|
| `math` | Safe AST math (`+ - * / ** % //` + curated NumPy fns) |
| `strings` | reverse/case/strip/replace/split/contains/count/prefix/suffix/title |
| `datetime` | Current time, day-of-week, date arithmetic, formatting, timestamp conversion |
| `symbolic_math` | SymPy: simplify/expand/factor/differentiate/integrate/solve/limit/series/matrix |
| `memory` | Persistent memory with tags, search, list, delete, clear — in two scopes: per-workspace and global (every workspace on the machine) |
| `files` | Root-scoped file CRUD, surgical edits (`replace_in_file`, `replace_lines`), batch edits |
| `search` | File/pattern search, file reads, cached tree summaries, directory listing, ranking |
| `web` | Safe HTTP GET/POST, JSON parsing and field extraction (SSRF-hardened) |
| `github` | Read-only GitHub search, metadata, issues, branches, file fetch |
| `hpc` | Slurm: partition/queue queries, compute-node inventory (arch, GPUs, live occupancy) for choosing where to submit, compute-node profiles read on the node (CPU model, SIMD, `-march`, caches, OS), `salloc`/`sbatch` submission aimed at one kind of node + async batch tracking (loading a module goes through `bash`'s `module`; finding one goes through `platform`) |
| `platform` | Profiling of the host MIMIR runs on: CPU/NUMA/caches/`-march`/OS/memory/GPU/Slurm/toolchains/Python environments, where it sits (no scheduler, login node, inside an allocation), plus a searchable index of the site's environment modules (`platform_search`) |
| `env` | Mutating Python-environment management (pip install/uninstall, create/delete) |
| `system` | Read-only OS/CPU/memory/disk/uptime inspection |
| `code_intel` | Symbol navigation (ctags + LSP): definition, references, outline, hover; and the workspace's code map — components stacked by the links the build declares, Python/C/C++/Fortran dependencies and the bindings between languages, module cycles, rule breaks — drawn in the panel's Architecture section and an editor tab |
| `bash` | Workspace shell: search, compile, run, validate, test, `git`, file management — any command but a short denylist, approval-gated and path-confined |
| `todo` | Agent task checklist: create, read, update an ordered per-session todo list |
| `mimir_api` | MIMIR's own extension API: the capability vocabulary, the drop-in paths this workspace resolves, and the shipped template per extension type — read from the running build, not remembered |
| `interaction` | `ask_user_question` — pause mid-run to ask a structured clarifying question (five minutes to answer, then it closes and the agent goes with the option it recommended) |
| `agent` | `spawn_agent` — fan work out to a fresh agent: `role="explore"` (read-only recon, answers with a cited conclusion) or `role="task"` (full toolkit) |
| `bench` | A bench measures one piece of code and keeps only what makes it better: `bench_setup` writes `bench.toml` and measures the baseline in one call, `bench_try` builds, runs, checks the outputs against the reference and judges the edit against the best (here or as jobs on a scheduler's nodes), `bench_try(rebaseline=true)` measures the best again as the base after a change of machine, `bench_decide` reverts, keeps or ends, `bench_status` reads it all (4 tools) |
| `lab` | Around a bench's ratchet: `lab_profile` says where the time goes (by source file, function and line, GPU kernels, allocations and bandwidth on request), `lab_map` keeps the requests put to the agent, `lab_fork` sets a bench up again in a sub-agent's copy and `lab_merge` brings the forks' kept edits back one measured trial at a time (4 tools) |

Most tools return structured payloads (`status`, `result`, `error`, `hint`, `stdout`,
`stderr`), carry rich docstrings, and provide recovery hints on failure — this improves tool
selection, chaining, and recovery.

## Safety & approvals

The client gates sensitive tool calls through an interactive approval prompt (`yes` /
`no` / `always`). What MIMIR cannot undo itself is asked about: file deletion, memory mutation, code
execution/compilation, shell commands, external POST requests, cluster jobs, Python-environment
changes, any path outside the workspace, and a write inside it where code runs later (`.git`,
`.mimir`, `.vscode`). Any other write or edit inside the workspace is not: the file is snapshotted
first and can be restored. `/approvals auto` answers for everything inside the workspace,
`/approvals all` for the outside too. A refusal is handed back as an instruction, not an error to retry: MIMIR weighs
whether you meant "not this way" (reach the goal another way), "that's unnecessary" (drop the
step and carry on, saying it was skipped) or "stop" (end the turn and report what is blocked) —
and after repeated refusals of the same action it stops asking you at all. See
[POLICY.md](docs/POLICY.md#if-approval-is-refused).

Sandboxing and hardening highlights:

- `files` / `search` are restricted to `MCP_FILES_ROOT` (the workspace root).
- `web` allows only `http`/`https`, validates resolved IPs, and blocks internal/non-routable
  targets (SSRF protection).
- `github` is read-only via the GitHub API (no local git credentials).
- `bash` runs any command except a short denylist — shell interpreters (they nest a
  command the validator never sees), a few irrecoverable destroyers (`dd`, `shred`), and
  job submission (which has a tracked route of its own). Everything else, `rm` and `git`
  included, runs under the approval prompt instead of being refused with no way to grant
  it. Every path it names — a file operand, both ends of `mv`/`cp`, the target of a `cd` —
  is confined to the workspace; anything outside it goes to the user for approval
  first, whatever tool or syntax it arrives in. Every build/exec command is
  approval-gated too, in the workspace as much as outside it — so nothing runs unasked.
  What that approval does *not* buy you is any constraint on the program once started
  (`python`/`make`/`gcc` run with the account's full privileges): see
  [the scope note](docs/SERVERS_DETAILED.md#scope-of-the-sandbox-read-this-before-trusting-confined).
  `bench` keeps all its state under MIMIR's state directory, never in the workspace,
  and runs its trials as detached subprocesses or scheduler jobs.

The authoritative definition of policy, completion gating, and workflow-state rules is in
[`POLICY.md`](docs/POLICY.md).

## Client features

- **Modes** — `/mode agent` (tool-use loop), `/mode plan` (read-only exploration ending in a
  plan you approve before any work; on repo-touching queries the plan-writing tool itself
  is withheld until the model has actually read the code, so the plan is grounded in what
  it found rather than a plan to go and look — and a plan whose axes are still exploration
  ("audit the bindings", "investigate the gap") is handed back before you see it, since an
  axis that is a question cannot be planned around), and `/mode ask` (read-only Q&A about the codebase —
  same exploration-only tool surface, but no checklist, no explore phase, no approval step).
  The mode is **live**: switching it mid-query lands on the very next step — write tools are
  revoked (or restored) and the system prompt is rebuilt without waiting for the turn to end.
- **Session carry-context** — discovery/read state is reused across queries in a session, with
  mtime-based staleness eviction so stale content is never used as an edit anchor.
- **Caching** — read-only tool results are cached per query; a write invalidates cached reads
  for that path.
- **Streaming** — model tokens stream to the UI, thinking blocks included; a turn's reasoning
  is handed back to the model at its later steps, and dropped from the turns before it once a
  turn ends; each tool call emits structured `tool_call` / `tool_result` events.
- **Parallel dispatch** — independent reads run concurrently; writes run serially; duplicate
  and runaway-repeat calls are deduplicated/blocked; each call has a 120 s timeout unless its tool declares its own.
- **Resilience** — backend round-trips retry transient failures with exponential backoff.
- **Enforcement levels** — `/enforcement strict|light|off` dials the guidance-nudge layer.
  Default is `light`: only the reminders guarding a fact nothing later corrects (an
  environment change left behind, a cluster job nothing is watching). `strict` adds the one
  on resolving a missing module's environment and is opted into per model; `off` silences all
  three. Verification nudges and safety guards are unaffected at every level.
- **Thinking depth** — `/think off|auto|quick|medium|deep|max`. Default is **`auto`**:
  thinking is on but uncapped and self-calibrated (a prompt directive asks the model to
  keep it short on trivial turns and spend a long chain only where the task is genuinely
  uncertain); the fixed rungs impose a token budget instead. Live, like the mode.
- **Temperature** — `/temperature <0-2>|default`, or the ⚙ panel. Default sends none:
  the model's own recommended sampling applies. A value is kept per model, across
  restarts. vLLM, Ray and Ollama only.
- **Server, skill & nudge toggles** — hide a server's tools or a skill from the model, or
  silence an extension pack's nudge, via the webview panel or `/servers` / `/skills` /
  `/nudges`; persisted in `<state-dir>/preferences.json`.
- **Approval & trust** — `/trust` / `/untrust` a tool for the session; `/batch on|off` batches
  write approvals into one diff review at turn end.
- **Context management** — history is trimmed by token budget (not count), with intra-query
  compaction of intermediate tool results when the window fills, and a summary of the older
  turns before any of them are dropped. When even that cannot fit the prompt, the turn ends
  on an explicit context-overflow message instead of a provider error.
- **Skills** — methodology playbooks the model loads when the work turns out to need
  one. Only the names and one-line descriptions are in the prompt; a body is read on
  demand, at the step where what has been read says which method applies.

See [`POLICY.md`](docs/POLICY.md) and [`CLIENT_DETAILED.md`](docs/CLIENT_DETAILED.md) for the full
behaviour and rationale.

## Skills

Skills are reusable methodology prompts. They guide *how* the agent works without replacing
the base system instructions, which stay authoritative. Their names and one-line descriptions
are in the agent's instructions; a body enters the context only when it is loaded.

The bundled set covers the pipeline the acronym names — math, modelling, implementation,
runtime — and deliberately stops there. A skill restating what the system prompt already
requires (make the minimum change, read before editing, validate what you modified) costs a
line of every query's context and, loaded, spends one of the three slots a task has on a
method the agent was already following.

Each lives at `mimir/skills/<skill-name>/SKILL.md` with YAML front-matter (`name` must match
the directory) followed by the methodology body. Built-in skills:

| Skill | Description |
|-------|-------------|
| `derive-model` | Derive or verify the mathematics symbolically before implementing it |
| `write-tests` | Write tests that discriminate, against something independent of the code |
| `debug-numerics` | Diagnose a computation that runs and is wrong |
| `parallelize-kernel` | Thread, vectorise or distribute a kernel, and prove the speedup is real |
| `run-on-cluster` | Build for the target node, size and submit a Slurm job, read what came back |
| `bench` | Make code faster on a bench: the baseline in one call, then keep only the trials that beat the best and still give the right answer |
| `lab-merge` | Merge the kept edits of a bench's forks, one measured trial each, and say which gains held |
| `lab-map` | Record a request on a bench, study or try it with each variant tagged in its trial's note, and close it |
| `explore-repo` | Map unfamiliar code, and stop once the files and symbols are named |
| `mimir-api` | Author a `.mimir` extension — skill, tool server, policy, hook, nudge — from MIMIR's own API |

Trigger a skill explicitly with a slash command (`/debug-numerics the solver blows up at step 40 …`), which
folds its method into the system prompt for the whole query. Otherwise the model loads one
itself: the index of available skills is in its instructions, and `load_skill(<name>)` reads
the body — on the first step when the request already says so, and equally at the twentieth,
once what it has read is what settles which method the task needs. At most three per task,
never the same one twice. A skill whose front-matter sets `disable-model-invocation: true`
stays available to the slash command and refuses the model's own pull.

In the VS Code chat, typing `/` at the start of the input opens an autocomplete dropdown of
available skills (mirroring the `@` attach menu, which lists the workspace's files and the
MCP resources — `@src/solver.py:40-80` attaches those lines).

## Extending MIMIR

`.mimir/` in the workspace root (override with `MCP_FILES_ROOT`) is the home for all
user-provided extensions. Every type is auto-detected by directory scan — drop a file in, no
core edit, no registration call:

| Type | Location | Env override | Collision with bundled |
|------|----------|--------------|------------------------|
| Skills | `.mimir/skills/<name>/SKILL.md` | `MIMIR_SKILLS_DIR` | user **overrides** bundled |
| MCP servers | `.mimir/servers/server_<name>.py` (or `.js`) | `MIMIR_SERVERS_DIR` | user **skipped** (core protected) |
| Policies, post-tool hooks + nudges | `.mimir/plugins/*.py` | `MIMIR_PLUGINS_DIR` | additive |
| Base prompt | `.mimir/system_prompt.md` | `MIMIR_SYSTEM_PROMPT_FILE` | user **replaces the doctrine half** of the built-in default |

**Or ask MIMIR.** `/mimir-api` authors any of these with you, working from the `mimir_api`
tool rather than from what a model remembers of MIMIR: the live capability vocabulary, the
drop-in path *your* workspace resolves, and the shipped template for the type. Asking it
"what can I extend, and where does the file go?" is the one-call version.

Agent **state** lives elsewhere, in a central per-workspace dir (`~/.mimir/<workspace-id>/`,
override `MIMIR_STATE_DIR`; move the whole `~/.mimir` root with `mimir.workspace.stateHome`
(`MIMIR_STATE_HOME`)): memory, sessions, plans, todos, and the module catalogue. One
tier above it, `~/.mimir/global/` (override `MIMIR_GLOBAL_STATE_DIR`) holds what belongs to
*you* rather than to one repository — today the **global memory**, shared by every workspace
on the machine, so a preference or a correction is stored once instead of once per project.
The agent's **scratchpad** sits
under the site's scratch instead — `<$SCRATCH, else TMPDIR or /tmp>/mimir-<uid>-<workspace-id>/<session-id>/`,
override `mimir.workspace.scratchDir` (`MIMIR_SCRATCH_DIR`). On a cluster, `$SCRATCH` is
seen by the compute nodes, so a job can run a script the agent wrote there. It is writable
without approval and is where throwaway scripts,
probes, intermediate data and diagnostic plots belong; nothing written there is reported as
produced work or asked to be validated, so that is also where to look for a run's working
files afterwards (MIMIR never deletes them — the site's purge or the OS reclaims them). Keeping both out
of `.mimir/` leaves the workspace directory the user's alone.

**Custom servers** — drop a `FastMCP` `server_<name>.py`; give each tool a precise docstring
and structured return, then restart. Tag each tool with **capabilities** via `tool_caps(...)`
so MIMIR's policies, caching, and nudges apply — optional but recommended, and required for
capability-based policies/nudges (see the
[capability reference](docs/PLUGINS_DETAILED.md#tool-capabilities)). A foreign server with no MIMIR
metadata is still connected.

**Base prompt (general context)** — give MIMIR your own persona and domain knowledge:
set `MIMIR_SYSTEM_PROMPT_FILE` to any `.md` file, or drop `.mimir/system_prompt.md` in the
workspace. Resolution order: `MIMIR_SYSTEM_PROMPT_FILE` → `.mimir/system_prompt.md` → built-in
doctrine. Your file replaces the **doctrine** half (identity, style, scope, workflow,
reasoning); the **core** half (non-negotiables, tool contracts, discovery, editing,
validation, running, planning) is appended after it either way and cannot be overridden. The
dynamic memory / todo / plan sections are still appended on top automatically. See
[`SETUP.md`](docs/SETUP.md) §4.

**Extension packs** — an application can plug in its own policies (which **block** a tool call)
and nudges (which inject an advisory reminder) without editing core. Packs reference
*capabilities*, never literal tool names, and can only **add** constraints. Ready-to-copy
examples ship in [`mimir/examples/`](mimir/examples/); the full authoring guide (skills,
servers, policies, nudges, base prompt) is [`PLUGINS_DETAILED.md`](docs/PLUGINS_DETAILED.md).

```python
from mimir.client.extensions import PolicyCheck, register_policy_check
from mimir.client.tools.capabilities import EXTERNAL_FETCH, has_cap

def _no_secret_exfil(agent, tool, args, ec):
    if has_cap(tool, EXTERNAL_FETCH, agent.tool_caps) and _looks_secret(args):
        return '{"status":"error","error":"Outbound call carries a secret"}'
    return None

register_policy_check(PolicyCheck(name="no_secret_exfil", check=_no_secret_exfil,
                                  stage="pre_mutation"))   # or "pre_approval"
```

## VS Code extension + WebSocket frontend

A graphical chat interface backed by a Python WebSocket server. It mirrors the CLI —
streaming output, inline approval cards, and a live todo sidebar — inside a VS Code webview.
The agent runs in a background thread with its own asyncio loop, so blocking approval prompts
never freeze the WebSocket.

```bash
# 1. Build and install the extension (needs Node.js >= 20 + npm; SETUP.md #6a)
cd mimir/vscode-extension
npm install && npm run deploy      # installs it, or updates it in place
#    then reload the VS Code window (Ctrl+Shift+P -> Developer: Reload Window)

# 2. Open the MIMIR panel, pick a backend, enter the address of your LLM server,
#    and press Connect. The extension starts the WebSocket server for you.
```

To run the WebSocket server yourself instead (headless, or on another host):

```bash
python3 -m mimir.client.ui.ws.server.main --port 8765 \
    --backend vllm --vllm-base-url http://<host>:8000
#   options: --host --port --model --cwd
#            --backend {ollama,vllm,ray,anthropic} --vllm-base-url --vllm-api-key
#            --ray-base-url --ray-api-key --ollama-base-url
```

A client must present the server's token. The extension reads it for a server of this
workspace; for one on another host, set `MIMIR_WS_TOKEN` there and `mimir.wsToken` here.
`ws://` is not encrypted, so keep the default address and go through an SSH tunnel
(`ssh -L 8765:localhost:8765 <host>`) rather than binding `0.0.0.0`.

The panel is the only place you configure a connection — a working setup needs no
`.vscode/settings.json`. The interpreter is found on its own (`install.sh` records a
launcher in `~/.mimir/python` that starts the venv built for this machine's platform;
`MIMIR_PYTHON` overrides it), and the remaining
`mimir.*` settings just hold the defaults the form opens on. The full reference is in
[`SETUP.md`](docs/SETUP.md) §6; the WebSocket message protocol and frontend
internals are in [`EXTENSION_DETAILED.md`](docs/EXTENSION_DETAILED.md).

## Testing & benchmarks

```bash
pytest                                   # needs the `dev` extra: pip install -e ".[dev]"
ruff check .                             # lint, same extra; `--fix` applies safe fixes
python3 -m unittest discover mimir/tests  # same tests, no extra needed
```

The tests are plain `unittest` cases (no `conftest.py`, no pytest-only constructs), so
either runner works; `pytest` is what `pyproject.toml` configures and what
[`CONTRIBUTING.md`](CONTRIBUTING.md) asks for before a PR, alongside `ruff check .`
— both run in CI. The suite covers approval,
policy rules, client-helper contracts, server response contracts, and the agent loop.

[`mimir/runner/`](mimir/runner/) is the agent's **batch mode**: a library that drives the
non-interactive path over a list of tasks — each in a throwaway workspace, fresh agent per
task, every tool auto-approved — and returns a JSON report. It does no scoring of its own; a
benchmark supplies the tasks and grades the result. Write a small integration that implements
the `BenchmarkAdapter` contract (`load_tasks` + `score`) and calls `run_benchmark(...)`:

```python
from mimir.runner import run_benchmark, BenchTask, CheckContext

class MyAdapter:
    name = "my_bench"
    def load_tasks(self, limit=None):
        return [BenchTask(id=t.id, query=t.prompt, setup=t.materialize, requires=t.tools)
                for t in my_benchmark.tasks][:limit]
    async def score(self, task, answer, ctx: CheckContext):   # grade the workspace
        return my_benchmark.grade(task, ctx.workspace)

summary = await run_benchmark(MyAdapter(), model="<model>", backend="vllm", report_path="run.json")
```

A benchmark whose grader runs once over every answer (SWE-bench's harness) is a
`BatchAdapter` instead: `collect(task, answer, ctx)` keeps what it needs of each workspace
before it goes, and `grade(runs, label)` returns a verdict per task for the whole batch. A
task's `timeout_secs` stops its run as Stop does and grades the workspace as it stands.

Two published benchmarks come with adapters, run through `python -m mimir.evals` (each
`--adapter-arg KEY=VALUE` is a keyword argument of the adapter; `--resume` carries on an
interrupted report; `pip install -e ".[bench]"` brings their dependencies):

```bash
# SWE-bench: dataset=lite|verified|full, instances=<id>,<id>, timeout_secs, hints=true
python -m mimir.evals run --adapter mimir.evals.benchmarks.swebench:SWEBench \
    --adapter-arg dataset=verified --repeat 1 --model <model> --out swe.json
# SciCode: data_dir holds test_data.h5 and SciCode's eval/data/*.txt; background=true
python -m mimir.evals run --adapter mimir.evals.benchmarks.scicode:SciCode \
    --adapter-arg data_dir=~/SciCode/eval/data --repeat 1 --model <model> --out scicode.json
```

SWE-bench's workspace holds the repository at its base commit alone (no later commit is
among its objects); the diff is graded by SWE-bench's own harness, which needs Docker the
user can reach. Without it the runs are recorded as skipped, the predictions kept under
`~/.cache/mimir/bench/swebench/runs/<label>/` with the command that grades them. The agent
does not get the repository's test environment. SciCode's `test_data.h5` is downloaded as
SciCode's README says; a problem passes when every tested sub-step does, and the detail
gives the sub-steps passed.

Two benchmarks are MIMIR's own, local and without a download: `scientific:Scientific`
(keeping an invariant, a tolerance, what a bench accepted) and `optimisation:Optimisation`,
which needs a C compiler and `make`. The second gives codes to make faster, two of them
traps (one with nothing left to gain, one whose loops may not be merged as they stand).
Each code left is built and timed again outside MIMIR, on one core, beside the one given, on
the size the agent knew and on one it did not. A changed answer fails, and so does a gain
claimed and not found (`false_gain`). `compare` tables these outcomes per condition, with the
median gain and, where a bench was used, the trials kept, the causes of those that were not and
how many only tried other numbers in the same code (`Swept`):

```bash
python -m mimir.evals run --adapter mimir.evals.benchmarks.optimisation:Optimisation \
    --repeat 3 --model <model> --out optimisation.json
python -m mimir.evals compare optimisation.json
```

Run it on a machine with nothing else on it: a busy one moves both timings.

**Measuring.** Each run records its loop steps (`model_calls`) and side calls (a compaction,
`side_calls`), the prompt, completion and prefix-cached tokens summed over every call, the
prompt size of each step (`prompt_curve`, `peak_prompt_tokens`), what the context passes
did (`context_events`: compactions, evictions, cuts, backstop), and the time to the final
answer (`answer_secs`). A task can hold the run to a context (`context_mode`,
`max_context_tokens`, `compaction=False`) and have its approvals refused and recorded
(`approval="refuse"`, read in `refused`). `python -m mimir.evals compare` tables what each
condition cost and tests the runs two conditions share pairwise (McNemar).

**Other agents on the same tasks.** `--agent mini-swe-agent|opencode|copilot` runs each as
one more condition of the loop, at the same model and graded by the same adapter. Their
calls, and MIMIR's, go through the meter, an OpenAI-compatible relay that records every
completion request by the key a run is given:

```bash
python -m mimir.evals.meter serve --upstream http://vllm-host:8000 --log meter.jsonl &
python -m mimir.evals run --adapter mimir.evals.benchmarks.scientific:Scientific \
    --agent mini-swe-agent --agent opencode --agent copilot \
    --meter http://127.0.0.1:8099 --meter-log meter.jsonl --model <model> --out cmp.json
python -m mimir.evals.meter summary meter.jsonl     # the log totalled per run
```

`--upstream MODEL=URL` routes a model to its own server. Each agent runs with its
configuration in a directory of the run's own (its XDG config, data and state); the flags
used are those the agents document, to check against the installed versions before a
graded run.

**The engine approves every tool without confirmation — only point it at trusted workloads in
a sandbox.**
