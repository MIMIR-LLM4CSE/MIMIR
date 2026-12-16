# MIMIR — Setup Guide

> **MIMIR docs** — [Overview](../README.md) · [Architecture](ARCHITECTURE.md) · [Setup](SETUP.md) · [Policy](POLICY.md) · [Client internals](CLIENT_DETAILED.md) · [Servers](SERVERS_DETAILED.md) · [Extension](EXTENSION_DETAILED.md) · [Plugins](PLUGINS_DETAILED.md)

Step-by-step instructions to go from a fresh clone to a running agent.

---

## 1. Prerequisites

| Requirement | Notes |
|-------------|-------|
| Python ≥ 3.10 | Any CPython distribution |
| Git | For cloning and the GitHub MCP server |
| Node.js ≥ 20 + npm | Only for the VS Code extension — [how to install it](#6a-get-nodejs-and-npm) |
| An LLM server | A running vLLM, Ray Serve or Ollama endpoint you can reach over HTTP, or an Anthropic API key (see §3) |

---

## 2. Install MIMIR

MIMIR is a normal Python package. Installing it pulls in everything the agent
**and all of its MCP servers** need and exposes two console commands: `mimir`
(interactive CLI) and `mimir-server` (WebSocket server for the VS Code extension).

### 2a. Quick install (recommended)

One script: it creates a virtualenv, installs the package for vLLM, the default backend
(the other backends are extras, named in `MIMIR_EXTRAS`), runs a smoke test, and — when
Node.js 20 or later is available — builds and installs the VS Code extension too.

```bash
git clone https://github.com/MIMIR-LLM4CSE/MIMIR.git
cd MIMIR
./install.sh                 # -> .venv-<os>-<arch>, `mimir` + `mimir-server`, VS Code extension
source .venv-linux-x86_64/bin/activate   # the name install.sh printed
```

**Which Python.** By default `install.sh` fetches a portable Python 3.10 with
[uv](https://docs.astral.sh/uv/) into `~/.mimir/pythons`, and installs uv into
`~/.mimir/bin` if it is missing. This build needs only glibc 2.17 or later and
brings its own OpenSSL and libcrypt. One venv therefore runs on every Linux x86_64
machine, old or new. A Python compiled on a RHEL 9 node, by contrast, fails on a
RHEL 8 node with `libcrypt.so.2: cannot open shared object file`. To use your own
interpreter instead, set `PYTHON=/path/to/python3.10 ./install.sh`.

**Several kinds of machines, one home directory.** The venv is named after the
platform (`<os>-<arch>`, e.g. `linux-x86_64`). Each platform records its venv in
`~/.mimir/python.d/<os>-<arch>`, and `~/.mimir/bin/python` starts the one that
matches the current machine. Run `install.sh` once per platform, not once per
machine. On a platform with no install, the launcher prints
`MIMIR: no interpreter installed for <os>-<arch>. Run ./install.sh on this machine.`
in the *MIMIR Server* output and exits with code 127.

Override the target venv, the extras, or skip the extension:

```bash
MIMIR_VENV=~/envs/mimir MIMIR_EXTRAS="vllm,anthropic,dev" ./install.sh   # + the Claude SDK and pytest/ruff
MIMIR_SKIP_EXTENSION=1 ./install.sh          # Python only
```

A failing extension step never fails the install — the Python side is complete on
its own, and the script prints the command to retry.

### 2b. Manual pip install

```bash
cd /path/to/mimir            # repo root (contains pyproject.toml)
python -m venv .venv && source .venv/bin/activate
pip install .                # or:  pip install ".[vllm]"  /  ".[ray]"  /  ".[ollama]"  /  ".[anthropic]"
# editable dev install + test tooling:
pip install -e ".[dev]"
```

What the base install covers:

| Group | Packages | Used by |
|-------|----------|---------|
| Core client + MCP | `mcp`, `httpx` | agent loop, all server transports |
| LLM backends | `openai` | vLLM (the default) and Ray Serve, both OpenAI-compatible |
| WebSocket frontend | `websockets` | `server/main.py` (VS Code extension) |
| Scientific / utility servers | `numpy`, `sympy`, `psutil` | `math`, `symbolic_math`, `platform`, `system` servers |

Optional extras (declared in `pyproject.toml`):

- **`anthropic`** — the `anthropic` SDK, needed only for the hosted Claude API
  backend. `install.sh` adds it when `MIMIR_EXTRAS` names it.

- **`ollama`** — the `ollama` client, needed only for the Ollama backend and its
  embeddings. `install.sh` adds it when `MIMIR_EXTRAS` names it.

- **`copilot`** — the GitHub Copilot SDK (`microsoft-copilot-sdk`), needed only for the
  `copilot` backend. It needs Python 3.11 or later: `MIMIR_EXTRAS="vllm,copilot"
  ./install.sh` fetches a portable Python 3.12 for it (an existing 3.10 venv must be removed
  first). The SDK downloads its runtime on first use.

- **`dev`** — `pytest` and `ruff`, the two checks CI runs:
  ```bash
  pip install -e ".[dev]"
  pytest                       # test suite (from the repo root)
  ruff check .                 # lint; `--fix` applies the safe fixes
  ```
  The tests are plain `unittest` cases, so `python -m unittest discover mimir/tests`
  also works without this extra; `ruff` has no stdlib equivalent. The rule set is
  narrow on purpose (`[tool.ruff.lint]` in `pyproject.toml`): the families that catch
  a defect, not the ones that impose a house style.
- **Code-intelligence & validation binaries.** The `code_intel` server uses external
  language servers / tools when present (`pyright`/`pylsp`, `clangd`, `ctags`) and
  degrades to a text scan when absent. The mandatory check needs nothing installed —
  it runs in-process. What the model *additionally* runs goes through the `bash`
  server, so install whichever validators you want on PATH — Python (`ruff`, `mypy`, `pyflakes`,
  `black`, `pytest`), the compilers (`gcc`/`g++`/`gfortran`/`nvcc`/`javac`), and CMake
  (`cmake`/`ctest`) for C/C++/CUDA projects. These are system/CLI tools, not Python
  packages, and all of them are optional: the agent names an optional check as unrun when
  its tool is absent, and the required one never depends on them.
- **Profilers (optional).** `lab_profile` profiles a bench's code, at a trial or as it
  stands, with what it finds where the bench runs: `py-spy` (`pip install py-spy`; it also sees the
  C/C++ frames of a Python process and the Python processes it starts) or the built-in
  `cProfile` for a Python command, and `perf` for a compiled one, or for a Python harness
  whose code runs in a compiled program it starts. `perf` needs `kernel.perf_event_paranoid` at 2 or below
  (`sudo sysctl kernel.perf_event_paranoid=1`); many desktop distributions set 4, and
  the profile then says it was blocked rather than failing. `perf stat` gives the
  hardware counters `lab_profile(level='counters')` reads. A run that uses a
  GPU is also traced: NVIDIA's Nsight Systems (`nsys`) and, for one kernel on request,
  Nsight Compute (`ncu`), both shipped with the CUDA toolkit; AMD's `rocprofv3`, shipped
  with ROCm 6.2 and later. On a cluster, load the module that provides them in the job's
  environment. `ncu` reads GPU performance counters, which the NVIDIA driver keeps to
  administrators unless `NVreg_RestrictProfilingToAdminUsers=0` is set; on AMD, the user
  needs the `video` and `render` groups. A tool that is missing or refused is named in
  the profile, with how to allow it. Where the memory goes (`level='memory'`) uses
  `memray` for Python (`pip install memray`; the built-in `tracemalloc` otherwise),
  and `heaptrack` (your distribution's package) or else `valgrind` for compiled code,
  and for a Python harness whose code allocates in a process it starts;
  massif, valgrind's tool, is many times slower. The memory controllers' traffic in
  `level='counters'` needs `kernel.perf_event_paranoid` at 0 or below (or root);
  otherwise it is estimated from cache misses. Code built without `-g` is still placed by
  function, whatever binds it to the harness (a program it starts, f2py, pybind11, ctypes,
  cffi; Cython needs `-g`): each symbol lands on the source file that defines it. Compile with `-g`
  (and `-fno-omit-frame-pointer`) for the time per line and whole call stacks.

> **Requirements file.** `pip install -r mimir/requirements.txt` installs
> the same core dependencies, but it does **not** register the `mimir` /
> `mimir-server` commands — prefer `pip install .`.

---

## 3. Point MIMIR at Your LLM Server

MIMIR does not start or schedule an LLM server — it talks to one that is already
running. You supply its HTTP address, and nothing else.

| Backend | What you provide | Default address |
|---|---|---|
| vLLM (default) | Address of the OpenAI-compatible endpoint | `http://127.0.0.1:8000` |
| Ray Serve | Address of the Ray Serve LLM router, route prefix included | `http://127.0.0.1:8000` |
| Ollama | Address of the Ollama API | `http://127.0.0.1:11434` |
| Anthropic (Claude) | An API key — no address | — |

In the VS Code extension (§6) you type the address into the Connect panel and the
model dropdown fills itself from the endpoint. For the CLI and for headless runs,
the same information comes from flags or environment variables (§4).

### vLLM (OpenAI-compatible endpoint)

Start vLLM wherever your GPUs are, binding to all interfaces so other machines can
reach it:

```bash
source /path/to/vllm/setup.sh   # load CUDA modules / venv, if you need one
vllm serve /path/to/model \
    --host 0.0.0.0 \
    --port 8000 \
    --tensor-parallel-size 1 \
    --enable-auto-tool-choice \
    --tool-call-parser hermes
    # add --reasoning-parser deepseek_r1 for thinking-capable models
```

Check it from the machine that will run MIMIR — this is exactly what the extension
asks for when it fills the model dropdown:

```bash
curl http://<host>:8000/v1/models
```

Then point the agent at it:

```bash
mimir-server \
    --backend vllm \
    --vllm-base-url http://<host>:8000
    # `python -m mimir.client.ui.ws.server.main ...` also works if not pip-installed, but
    # run it outside the project: `-m` puts the current directory first on `sys.path`
    # --model is optional; omit it to use whatever the endpoint serves
```

…or via environment variables:

```bash
export LLM_BACKEND=vllm
export VLLM_BASE_URL=http://<host>:8000
export VLLM_API_KEY=EMPTY      # leave as EMPTY unless your endpoint requires auth
```

The address is used exactly as given. If the endpoint is on the same machine,
`http://127.0.0.1:8000` is fine. In VS Code, an endpoint started with `--api-key` needs no
variable: the Connect form asks for the key when the address requires one.

> **HTTPS behind a private CA.** Internal routes often carry a certificate the
> system trust store doesn't know. Certificate verification is on by default: an
> unverified endpoint receives the API key and every prompt from whoever answers in its
> place. Name your site's CA file in `MIMIR_CA_BUNDLE` (or `SSL_CERT_FILE`): it is
> trusted beside the usual roots, by the model endpoint, the embedder, the Anthropic
> client and the web and GitHub tools alike. Only when no CA file is available, set
> `VLLM_VERIFY_SSL=0` (`mimir.vllmVerifySsl` unticked) to stop verifying the endpoint.

`--tool-call-parser` and `--reasoning-parser` are yours to choose here: MIMIR never
sends them, it only reads what your server produces. Consult vLLM's own docs for the
parser your model needs.

**Reasoning.** You choose nothing here — MIMIR works it out from the model the
endpoint reports:

1. it connects to the address you gave;
2. it reads the served model name from `/v1/models`;
3. it looks that name up in
   [`vllm_model_profiles.json`](../mimir/client/config/vllm_model_profiles.json) and
   applies the reasoning mechanism of its **family**;
4. it tells the panel which mechanism won, and the thinking-depth control adapts its
   rungs — no token budget where the family has none, no "off" where the family
   always reasons.

The default is `chat_template_kwargs.enable_thinking`, which thinking-capable vLLM
templates read and other templates ignore, so a model matching no family still gets
its reasoning. Family keys match on a prefix and treat `_` and `.` as the same
separator, so one entry covers every size and both spellings of a series.

Families verified against their published chat template or model card:

| Family | Mechanism | Rungs | Can turn reasoning off |
|---|---|---|---|
| Qwen3 and most others | `enable_thinking` kwarg | token budget | yes |
| DeepSeek-V4 | `reasoning_effort` + `thinking_mode` | `low` `high` `max` | yes |
| GLM-5.3 | `reasoning_effort` | `low` `high` | no — always reasons |
| gpt-oss | `reasoning_effort` | `low` `medium` `high` | no — always reasons |
| Llama-Nemotron 3.1 / 3.3 | `detailed thinking on`/`off` in the system message | on/off | yes |

The rungs are per family on purpose: `low/medium/high` is OpenAI's ladder, not a
standard. Sending `medium` to DeepSeek or GLM lands on their template's fallback and
silently ignores what the user picked.

Add an entry only for a family whose published behaviour differs, and record in its
`note` where you verified it — the default already works, so an entry added on a hunch
can only make things worse. That file also carries the optional per-model `enforcement`
knob, unset by default.

There is no per-model tool cap: every advertised tool is sent to every model. The list
is therefore constant, which is what lets a server started with `--enable-prefix-caching`
tokenize it once and reuse it for the rest of the session. Run the client at `INFO` to
see the hit rate reported per call (`vllm prefix cache: ... hit_rate=... tools=<digest>`;
`anthropic cache: ...` likewise); a rate stuck near zero across the steps of one query
means the prefix is being invalidated, or that the flag is not on. `tools` is a digest of
the tool list as sent: it renders before everything else, so a new digest where the rate
fell names the cause. Each server's line at start-up says what its tools add to every
request (`~N tokens per request`).

To see reasoning rendered as a thinking block rather than inline text, start vLLM with
the matching `--reasoning-parser`.

### Ray Serve LLM

Reach for this instead of a bare vLLM server when you want the cluster to own the
GPUs: `ray.serve.llm` places replicas across nodes, autoscales them, and can front
several models at once. The engines it drives *are* vLLM, and the router it exposes
speaks the same OpenAI API — so from MIMIR's side the only difference is the address.

Deploy your app on the cluster (`serve run`, or `serve deploy` on a running cluster);
`build_openai_app` is what mounts `/v1/chat/completions` and `/v1/models`. Replica
counts, `accelerator_type`, tensor-parallel size and autoscaling live in that
config — none of it is MIMIR's business.

Then point MIMIR at the router:

```bash
export LLM_BACKEND=ray
export RAY_BASE_URL=http://<head-node>:8000    # add the app's route prefix if it has one
mimir
```

or, for the WS server the extension starts:

```bash
python -m mimir.client.ui.ws.server.main \
    --backend ray \
    --ray-base-url http://<head-node>:8000
```

With no `--model`, MIMIR asks `/v1/models` and takes the first one served — so a
router hosting several models connects without you naming one.

Two things the router does not inherit from a vLLM server:

- **`/tokenize`** — token counts fall back to the chars-per-token heuristic. MIMIR
  tries once, then stops asking. Budgets stay approximate; nothing breaks.
- **`max_model_len` in `/v1/models`** — a router answering with the plain OpenAI
  shape omits it, and MIMIR then falls back to its static budget, under-using a
  large window. Set `MIMIR_RAY_MAX_MODEL_LEN=<tokens>` when the startup line says
  it could not detect the context window.

Reasoning works exactly as on vLLM: the per-family profiles in
[`vllm_model_profiles.json`](../mimir/client/config/vllm_model_profiles.json) describe
the engine, not the server in front of it.

### Ollama

1. Install Ollama: https://ollama.com/
2. Pull a model that fits your VRAM:

   ```bash
   ollama pull qwen3:8b                        # ~5 GB  — lightweight
   ollama pull qwen2.5-coder:32b               # ~19 GB
   ollama pull devstral-small-2:24b-instruct-2512-fp16   # ~48 GB
   ollama pull nemotron-3-super:120b            # ~86 GB — best results
   ```

3. Confirm it is serving:

   ```bash
   ollama list                              # pulled models
   curl http://127.0.0.1:11434/api/tags     # what MIMIR reads for its dropdown
   ```

4. Install MIMIR with the `ollama` extra (`MIMIR_EXTRAS="vllm,ollama" ./install.sh`,
   or `pip install ".[ollama]"`): the Ollama client is not in the base install.
5. Point the agent at it:

   ```bash
   mimir-server --backend ollama --ollama-base-url http://<host>:11434
   # or: export LLM_BACKEND=ollama OLLAMA_BASE_URL=http://<host>:11434
   ```

An Ollama server on another host needs `OLLAMA_HOST=0.0.0.0` in *its own*
environment to accept remote connections.

### Anthropic (hosted Claude API)

No server to run. It needs the `anthropic` extra (`MIMIR_EXTRAS="vllm,anthropic" ./install.sh`,
or `pip install ".[anthropic]"`). Export a key, or paste one into the
Connect panel (it is passed to the server process in-memory and never written to disk):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
mimir-server --backend anthropic --model claude-sonnet-5
```

### GitHub Copilot (Copilot SDK)

The models of your GitHub Copilot plan, through the
[Copilot SDK](https://github.com/microsoft/copilot-sdk). No server to run. It needs the
`copilot` extra (Python 3.11+, see [§2](#2-install-mimir)) and a GitHub account with
Copilot. The runtime signs in with, in this order: `COPILOT_GITHUB_TOKEN`, `GH_TOKEN` or
`GITHUB_TOKEN` (an OAuth `gho_`, GitHub App `ghu_` or fine-grained `github_pat_` token —
not a classic `ghp_` one), the account of `copilot login`, then that of `gh auth login`.
The VS Code extension passes the GitHub account you use in VS Code
(`mimir.copilot.useVSCodeAccount`), unless one of those variables is exported.

```bash
pip install ".[copilot]"
mimir-server --backend copilot --model claude-sonnet-5   # or --model auto
```

MIMIR keeps its own loop, tools and approvals: the Copilot runtime is given MIMIR's
system prompt and MIMIR's tools, and none of its own, and hands each tool call back to
MIMIR (see [CLIENT_DETAILED.md](CLIENT_DETAILED.md#llm)). Its sessions live
under `~/.copilot` (or `COPILOT_HOME`, or `MIMIR_COPILOT_HOME`), named *MIMIR*; MIMIR
deletes each one when done with it, but a server that is killed leaves its last ones there.

What the runtime still does on its own: it prefixes each user message with a
`<current_datetime>` line, picks the model's default reasoning effort unless
`MIMIR_COPILOT_EFFORT` sets one, and records every event of a session, tool results
included, under its directory until the session is deleted. Copilot bills each user
message, at the model's multiplier (15 premium requests for Claude Opus 5.5); the steps that
follow a tool result are not billed. A session title is a request of its own, run on an
included model (`MIMIR_COPILOT_SIDE_MODEL`). Every request carries MIMIR's whole tool list,
some 55k tokens with every server on: switch off the servers a project does not need.

**Disk.** The SDK is 17 MB, but on first use it downloads its runtime, about 230 MB, to
`~/.cache/copilot-sdk`. On a small home quota point it elsewhere before the first run —
`export XDG_CACHE_HOME=/scratch/$USER/.cache`, or `COPILOT_CLI_EXTRACT_DIR` for the
runtime alone (the VS Code extension passes either through `mimir.server.env`) — and keep
the venv out of a shared or system location: `install.sh` makes it beside the checkout.

---

## 4. Environment Variables

Set these in your shell profile (`.bashrc`, `.zshrc`) or in the job script. The
VS Code extension sets the backend and address ones itself from the Connect form, and
most of the others from its settings ([6d](#6d-optional-settings)).

| Variable | Default | Purpose |
|----------|---------|---------|
| `LLM_BACKEND` | `vllm` | `vllm`, `ray`, `ollama`, `anthropic`, or `copilot` |
| `MIMIR_DEFAULT_MODEL` | *(empty)* | Model selected at startup; overridden by `--model` flag or the UI |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama API endpoint (`--ollama-base-url` sets this and `OLLAMA_HOST` together) |
| `MIMIR_OLLAMA_NUM_CTX` | *(model's context length)* | Overrides the Ollama context window (`num_ctx`) |
| `VLLM_BASE_URL` | `http://127.0.0.1:8000` | vLLM API base URL |
| `VLLM_API_KEY` | `EMPTY` | API key for vLLM calls |
| `MIMIR_VLLM_MAX_MODEL_LEN` | *(unset)* | Context window to use when `/v1/models` does not report `max_model_len` |
| `MIMIR_VLLM_TOKENIZE` | *(on)* | `0` stops every call to `/tokenize` (vLLM and Ray Serve). Set it for a router that does not serve the endpoint or answers it slowly. Token counts then use an estimate calibrated against the `prompt_tokens` the server reports |
| `VLLM_VERIFY_SSL` | `1` | Verify the TLS certificate of the vLLM **or Ray Serve** endpoint — one switch for both. `0` turns it off; prefer `MIMIR_CA_BUNDLE` |
| `MIMIR_CA_BUNDLE` | *(unset)* | A CA file (PEM) trusted beside the usual roots, for an endpoint or a proxy behind a private CA. `SSL_CERT_FILE` is read when this is unset |
| `RAY_BASE_URL` | `http://127.0.0.1:8000` | Ray Serve LLM router URL, including the app's route prefix |
| `RAY_API_KEY` | `EMPTY` | API key for the Ray Serve router |
| `MIMIR_RAY_MAX_MODEL_LEN` | *(unset)* | Context window to use when the Ray router does not report `max_model_len` |
| `ANTHROPIC_API_KEY` | *(none)* | Key for the `anthropic` backend |
| `COPILOT_GITHUB_TOKEN` | *(none)* | GitHub token for the `copilot` backend; `GH_TOKEN` and `GITHUB_TOKEN` are read after it, then the account of `copilot login` and of `gh auth login` |
| `MIMIR_COPILOT_EFFORT` | *(model's default)* | Reasoning effort of the `copilot` backend's models that take one: `low`, `medium`, `high`, `xhigh` or `max`. With thinking off, `low` |
| `MIMIR_COPILOT_MAX_INPUT_TOKENS` | *(the model's prompt limit)* | Context window of the `copilot` backend's model, when the limit Copilot reports is not the one wanted |
| `MIMIR_COPILOT_SIDE_MODEL` | *(the loop's model; an included one for session titles)* | Model of the `copilot` backend's side calls (session titles, compaction): a model id, or `auto` for the first included one (multiplier 0) |
| `MIMIR_COPILOT_HOME` | `COPILOT_HOME`, else `~/.copilot` | The Copilot runtime's directory: its sign-in and the sessions MIMIR opens |
| `MIMIR_WS_TOKEN` | *(generated)* | The token a client must present to the WebSocket server. Set it for a server another machine reaches, with the same value in `mimir.wsToken`; at least 32 characters (`python -c 'import secrets; print(secrets.token_urlsafe(32))'`), or the server does not start; otherwise each server generates its own and writes it to `<STATE_DIR>/server.json` (mode `0600`) |
| `MIMIR_PYTHON` | *(none)* | Interpreter the VS Code extension starts the WS server with, when `~/.mimir/python` is absent or wrong |
| `MIMIR_BENCH_DIR` | *(unset)* | Where the benches live: their configuration, snapshots, references, trials and lab. Unset, under the state home (`MIMIR_STATE_HOME`), per workspace; never in the workspace. Set it to a filesystem with room, or one the compute nodes see |
| `MIMIR_BENCH_WARN_GB` | `5` | The size a bench reaches before a trial's answer warns about it, and says how to move or clean the store |
| `MIMIR_MEASURE_LOCK_DIR` | *(a private directory in the temp dir)* | Where the measure queue's lock lives: one timed measure at a time among every project and session of yours on a machine. Keep it on a node-local filesystem, so two nodes never wait on each other |
| `MIMIR_SSH_MULTIPLEX` | *(on)* | `0` stops sharing one ssh connection per scheduler host between MIMIR's own calls (a master kept 10 minutes after its last use). Set it where the cluster's sshd refuses sessions over a shared connection |
| `MIMIR_MAX_LIVE_SESSIONS` | `3` | How many conversations may hold an agent at once. The constraint is processes — each agent spawns some nineteen MCP servers — so lower it on a shared login node. Past the cap a turn waits for a slot and is told its place in line; conversations you only open or read cost nothing |
| `MIMIR_SESSION_IDLE_TTL` | `600` | Seconds a conversation's agent may sit unused before it is released, servers included (minimum 30). Never one that is busy, parked on a question, watching a background job, or on screen |
| `MIMIR_INIT_TIMEOUT` | `600` | Seconds to wait for a conversation's agent to come up — the LLM backend first, then its servers. A cold vLLM (model load plus `torch.compile`) can exceed three minutes |
| `MIMIR_EMBED_MODEL` | *(empty; `nomic-embed-text` on Ollama)* | Embedding model for semantic memory search & tool ranking. **Required for vLLM and Ray** (the served model name, e.g. `BAAI/bge-m3`). Empty on those ⇒ semantic path disabled, lexical fallback used. |
| `MIMIR_EMBED_BASE_URL` | *(falls back to the active backend's address)* | Serve embeddings from a separate endpoint than the chat model (vLLM and Ray only) |
| `MIMIR_EMBED_TIMEOUT` | `10` | HTTP timeout (seconds) for the OpenAI-path embeddings call |
| `MIMIR_MODULE_INDEX_BUDGET` | `600` | Wall-clock budget (seconds) for the background enrichment of the environment-module catalogue — Lmod's `spider`, then bulk `whatis`. Only the name-level pass runs on the request path, so raising or lowering this never changes how long a `platform_search` takes to answer; it changes how much of a very large module tree ends up with descriptions. |
| `MCP_FILES_ROOT` | current working directory | Workspace root. Paths a tool *names* are confined to it, and reaching outside prompts for approval — but a program the agent runs (`python`/`make`/`gcc`) is not itself constrained, so this is a guardrail on intent, not a sandbox ([scope](SERVERS_DETAILED.md#scope-of-the-sandbox-read-this-before-trusting-confined)) |
| `GITHUB_TOKEN` | *(none)* | Raises GitHub API rate limit from 60 to 5 000 req/h |
| `MIMIR_SYSTEM_PROMPT_FILE` | *(none)* | Path to a `.md` file that replaces the doctrine half of the agent's general context (base system prompt). See below. |

### Custom general context (base system prompt)

The agent's "general context" — its base system prompt — defaults to a built-in
profile, but you can supply your own `.md` file (e.g. for a different persona or
domain). The first match wins:

1. **`MIMIR_SYSTEM_PROMPT_FILE`** — an absolute path to any `.md` file, anywhere on
   disk. Needs no `.mimir/` directory; best for ad-hoc use.
2. **`.mimir/system_prompt.md`** in the workspace root. Nothing is auto-created —
   create this file yourself, using
   [`mimir/examples/system_prompt.md`](../mimir/examples/system_prompt.md) as a template.
3. Otherwise the built-in doctrine is used.

The file replaces the **doctrine** half of the base prompt (identity, style, scope,
workflow, reasoning). The **core** half — non-negotiables, latitude, tool results,
discovery, editing, validation, running code, planning & todo — is appended after it either way
and cannot be overridden: it carries facts about MIMIR's own tools and the obligations
the agent loop checks at runtime, so an override that dropped them would leave the loop
enforcing rules the model was never told (planning & todo is core for exactly that
reason: the loop refuses to conclude on an open checklist step). The dynamic memory /
todo / plan sections are still appended on top automatically. Details and the full section split:
[PLUGINS_DETAILED.md](PLUGINS_DETAILED.md#base-prompt-general-context).

The built-in default is structured as markdown sections (`## Non-negotiables`,
`## Workflow`, `## Validation`, …) with one instruction per line, which is what
mid-size open-weight models follow most reliably — an override is worth writing the
same way rather than as a single block of prose.

---

## 5. Run the CLI Agent

```bash
cd /path/to/your/project          # becomes MCP_FILES_ROOT
mimir                             # console command (after `pip install .`)
```

> Not installed as a package? The module form still works from the repo root:
> `python -m mimir.client.ui.cli.main`.

The model can be chosen at start; the mode is chosen at the prompt:

```bash
mimir --model nemotron-3-super:120b
/mode plan                        # typed in MIMIR: read-only tools, ends in a plan to approve
```

Type `/help` at the prompt for the in-session commands (`/mode`, `/think`,
`/enforcement`, `/servers`, `/skills`, `/context`, `/trust`, …); `quit` exits.

---

## 6. VS Code Extension (Recommended)

The extension provides a chat panel with model selection, streaming output,
approval dialogs, and tool-status indicators.

### 6a. Get Node.js and npm

The extension is built with npm, which ships with Node.js. Check what you have:

```bash
node -v      # want v20.0.0 or later
npm -v
```

If either command prints `command not found`, install Node.js first. Pick the row
that matches your machine:

| Situation | How |
|---|---|
| **No root access** (a cluster node, a shared workstation) — recommended | [nvm](https://github.com/nvm-sh/nvm), see below |
| Debian / Ubuntu, with sudo | `sudo apt install nodejs npm` |
| RHEL / Rocky / Fedora, with sudo | `sudo dnf install nodejs npm` |
| macOS, with [Homebrew](https://brew.sh) | `brew install node` |
| Windows | The installer from [nodejs.org](https://nodejs.org/en/download) (it includes npm) |

**nvm** installs Node into your home directory, so it needs no administrator
rights and never touches the system packages — the same reason `install.sh`
fetches its own Python:

```bash
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash
exec $SHELL -l              # or: source ~/.bashrc
nvm install --lts           # installs Node + npm into ~/.nvm
node -v && npm -v           # confirm
```

Distribution packages are often older than Node 20 (Ubuntu 24.04 ships 18) —
check `node -v` after installing, and fall back to nvm if it is behind.

**Two caveats.**

- `nvm` is a shell function, not a program, so it exists only in an interactive
  shell that sourced `~/.nvm/nvm.sh`. `command -v nvm` printing nothing after a
  fresh login usually means your shell reads `~/.bash_profile` rather than
  `~/.bashrc`; source it there too.
- The VS Code **integrated terminal** inherits the environment of the process
  that started VS Code. After installing Node, restart VS Code (not just the
  terminal) or `node` will still be missing there.

You do not need Node.js to run the agent itself: `install.sh` skips the
extension when npm is absent and the CLI works regardless. Install Node and
re-run `./install.sh` (or §6b) whenever you want the panel.

### 6b. Install It

```bash
cd mimir/vscode-extension
npm install
npm run deploy
```

`npm run deploy` builds the bundle and then either installs the extension (first
run: it packages a `.vsix` and installs it with the `code` CLI) or copies the new
build over the installed one (every run after that). Either way, reload the VS Code
window afterwards: `Ctrl+Shift+P` → *Developer: Reload Window*.

`./install.sh` (§2a) already does this — run it by hand when you have rebuilt the
extension and want the change live.

Other scripts: `npm run dev` rebuilds on save, `npm test` runs the unit tests, and
`npm run package` produces a `.vsix` without installing it (for `code
--install-extension mimir-*.vsix` on another machine). For extension development,
opening `mimir/vscode-extension` in VS Code and pressing `F5` launches a second
window running it from source.

### 6c. Connect

Open the MIMIR panel, and in the Connect form:

1. **Backend** — vLLM, Ray Serve, Ollama, Anthropic (Claude), or GitHub Copilot.
2. **Address** — where that server is running, e.g. `http://10.0.0.4:8000`. The
   model dropdown fills itself from it; the ⟳ button re-reads it. When a vLLM or Ray
   Serve address requires an API key, or answers without a model list, a field opens
   under it for the key.
3. **Model** — one of the models the endpoint reports. For Anthropic, an API key
   field replaces the address. GitHub Copilot needs neither: it signs in with the GitHub
   account you use in VS Code (VS Code asks once for consent), and offers the models of
   `mimir.copilotAvailableModels` until the connected server lists your plan's.
4. **Remember this address** (optional) — tick it and the next VS Code window
   reconnects to this endpoint by itself, at startup, whether or not the MIMIR
   panel is open: the extension probes the address first and only connects when
   it answers, so an endpoint that is down just leaves you on this form,
   pre-filled. Untick and connect again to forget it.
   The address and model are stored, and the address's API key, when it has one, in
   VS Code's secret storage. An Anthropic key or a GitHub token never is, which is why the box only
   appears for the backends you give an address for.
5. **Connect** — the extension starts the WS server locally and attaches to it.

That is the whole configuration: a working setup needs **no `.vscode/settings.json`**.

### 6d. Optional Settings

Everything has a usable default. *Settings → Extensions → MIMIR* groups the settings
by section; each setting the server reads names the variable of
[section 4](#4-environment-variables) it sets. The extension passes them to the server
when it starts it, so a running server keeps the old values until it is stopped
(*MIMIR: Stop Detached Server*). A setting left at its default sets nothing: a
variable exported in your shell then still applies.

The settings that say where to connect, which release to install from and which
directories the agent may use without asking (`mimir.wsUrl`, `mimir.releaseHome`,
`mimir.workspace.scratchDir`, `mimir.workspace.stateHome`, `mimir.subagents.copiesDir`, `mimir.hpc.sharedDir`, `mimir.customization.pluginsDir`,
`serversDir` and `skillsDir`) are read from your user settings only, not from a workspace's
`.vscode/settings.json`: a repository could otherwise send your conversation elsewhere,
install an extension, or open your home to the agent. The state directory
(`~/.mimir` by default) is made `0700` when MIMIR starts.

| Section | Setting | Variable |
|---|---|---|
| Connection | `mimir.backend`, `mimir.vllmBaseUrl`, `mimir.rayBaseUrl`, `mimir.ollamaUrl` | — (the values the Connect form starts on) |
| | `mimir.anthropicAvailableModels` | — (models offered for the Anthropic backend when the key's own cannot be listed: the connect form asks the Models API with the key typed, else `ANTHROPIC_API_KEY`) |
| | `mimir.copilotAvailableModels` | — (models offered for the Copilot backend before a connected server lists your plan's) |
| | `mimir.copilot.useVSCodeAccount` | `COPILOT_GITHUB_TOKEN`, the VS Code GitHub account's token, unless `COPILOT_GITHUB_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN` is exported; unticked, the runtime signs in with `copilot login` or `gh auth` |
| | `mimir.vllmVerifySsl` | `VLLM_VERIFY_SSL=0` when unticked |
| | `mimir.wsUrl` | — (attach to a server you run yourself) |
| | `mimir.wsToken` | the value of `MIMIR_WS_TOKEN` on that server; a server on this machine needs none |
| Model | `mimir.maxModelLen` | `MIMIR_VLLM_MAX_MODEL_LEN`, `MIMIR_RAY_MAX_MODEL_LEN` |
| | `mimir.vllmTokenize` | `MIMIR_VLLM_TOKENIZE=0` when unticked |
| | `mimir.ollama.numCtx` | `MIMIR_OLLAMA_NUM_CTX` |
| | `mimir.anthropic.effort` | `MIMIR_ANTHROPIC_EFFORT` |
| | `mimir.anthropic.thinking` | `MIMIR_ANTHROPIC_THINKING=off` when unticked |
| | `mimir.anthropic.maxTokens` | `MIMIR_ANTHROPIC_MAX_TOKENS` |
| | `mimir.anthropic.maxInputTokens` | `MIMIR_ANTHROPIC_MAX_INPUT_TOKENS` |
| | `mimir.copilot.effort` | `MIMIR_COPILOT_EFFORT` (`default` sets nothing) |
| | `mimir.copilot.maxInputTokens` | `MIMIR_COPILOT_MAX_INPUT_TOKENS` |
| Embeddings | `mimir.embeddings.model` | `MIMIR_EMBED_MODEL` |
| | `mimir.embeddings.baseUrl` | `MIMIR_EMBED_BASE_URL` |
| | `mimir.embeddings.timeout` | `MIMIR_EMBED_TIMEOUT` |
| Sessions and Server | `mimir.sessions.maxLive` | `MIMIR_MAX_LIVE_SESSIONS` |
| | `mimir.sessions.idleTimeout` | `MIMIR_SESSION_IDLE_TTL` |
| | `mimir.sessions.initTimeout` | `MIMIR_INIT_TIMEOUT` |
| | `mimir.sessions.backendWaitTimeout` | `MIMIR_BACKEND_TIMEOUT` |
| | `mimir.sessions.backendPollInterval` | `MIMIR_BACKEND_POLL_INTERVAL` |
| | `mimir.subagents.maxConcurrent` | `MIMIR_SUBAGENT_MAX_CONCURRENT` |
| | `mimir.subagents.copiesDir` | `MIMIR_SUBAGENT_COPIES_DIR` |
| | `mimir.server.idleTimeout` | `MIMIR_SERVER_IDLE_TTL` |
| | `mimir.server.detachGrace` | `MIMIR_DETACH_GRACE` |
| Customization | `mimir.customization.systemPromptFile` | `MIMIR_SYSTEM_PROMPT_FILE` |
| | `mimir.customization.skillsDir` | `MIMIR_SKILLS_DIR` |
| | `mimir.customization.pluginsDir` | `MIMIR_PLUGINS_DIR` |
| | `mimir.customization.serversDir` | `MIMIR_SERVERS_DIR` |
| | `mimir.workspace.extraReadRoots` | `MIMIR_EXTRA_FILE_ROOTS` |
| | `mimir.workspace.scratchDir` | `MIMIR_SCRATCH_DIR` |
| | `mimir.workspace.stateHome` | `MIMIR_STATE_HOME` (state root, default `~/.mimir`) |
| HPC | `mimir.hpc.moduleIndexBudget` | `MIMIR_MODULE_INDEX_BUDGET` |
| | `mimir.hpc.slurmStaleAfter` | `MIMIR_SLURM_STALE_AFTER` |
| | `mimir.hpc.sharedDir` | `MIMIR_CLUSTER_SHARED_DIR` |
| Installation | `mimir.pythonPath` | — (see below) |
| | `mimir.releaseHome` | — (shared site release root) |
| Notifications | `mimir.notifications.enabled`, `mimir.notifications.duration` | — |
| Advanced | `mimir.server.env` | any variable, as `{"NAME": "value"}`; wins over the settings above. User settings only, never a workspace |

API keys have no setting, so they never sit in plain text in your VS Code settings: the
Claude key and the key of a vLLM or Ray Serve address go through the Connect form, or
through your environment like the others.

**Which Python runs the server.** The extension starts it with `bash -c`, which is
neither a login nor an interactive shell: it sources no `.bashrc`, no `.bash_profile`,
and no setup script. The child process inherits the VS Code server's environment and
nothing else — so `python3` on that PATH is usually the system one, not your venv.
The interpreter is therefore resolved in this order:

1. `mimir.pythonPath`, if you set it;
2. the `MIMIR_PYTHON` environment variable;
3. `~/.mimir/python` — **written by `install.sh`**. It points at the launcher
   `~/.mimir/bin/python`, which picks this machine's platform. That is why a plain
   `./install.sh` needs no configuration at all. It stays there when the state home is
   moved (`mimir.workspace.stateHome`, or `MIMIR_STATE_HOME`): only sessions, memory,
   plans and logs move;
4. `python3` from `PATH`.

A consequence of (2): a variable you export in `.bashrc` only reaches MIMIR if it was
already set when the VS Code server started. After editing your profile, close the
remote window and reconnect — reloading the window is not enough.

---

## 7. HPC / SLURM

MIMIR runs where you run it and talks to an LLM endpoint over HTTP; it does not
allocate nodes to connect. On a cluster, start your vLLM, Ray Serve or Ollama server in a job
as usual, then give MIMIR the address of the node serving it (§3).

Scheduling is instead something the **agent** can do on your behalf: the `hpc` MCP
server exposes `cluster_allocate`, `cluster_submit`, `cluster_cancel` and job-inspection
tools, so you can ask MIMIR to submit, monitor and cancel *your* jobs. See
[SERVERS_DETAILED.md](SERVERS_DETAILED.md) for that tool catalog.

### Where MIMIR runs, and which machine it optimizes for

| MIMIR runs on | What it detects | Target machine by default |
|---|---|---|
| A workstation, no Slurm or LSF | `none` | this machine |
| A login node | `login` | a compute node, or this machine if you say so |
| A compute node, inside an allocation | `in_allocation` | this node |

On a login node, "optimize for the architecture" means the compute node's. Slurm
does not know a node's CPU model, SIMD flags or native `-march`. MIMIR reads them on
the node with a short job (a few seconds, one approval). It keeps the result until
Slurm's description of that node changes.

The probe job needs a Python 3.10 or later that starts on the node. It looks for one
there: MIMIR's own (`~/.mimir/bin/python`, the checkout's `.venv-<os>-<arch>`, the
server's interpreter), the `python3.X` and `python3` on the job's `PATH`, then the site's
environment modules that provide a Python (`module -t avail`). When none fits, the job's
log lists each candidate and why it did not. Without one, the probe still reads CPU, `-march`, GPU and OS
through the shell, but not toolchains or Python environments.

A bench's trials on the nodes need nothing of MIMIR there: each job runs a shell script
(`trial.sh`, written with its plan in the bench's store) that builds, runs every case and
its checks, and records each step's exit code, time and peak memory. What the build and
the run need on the node (modules, environment) is the bench's `[build] env` and commands.
MIMIR reads the outputs back and checks them against the reference here.

A `srun` that MIMIR runs from a login node counts as a job submission. It asks for
approval, and waits until a local check has passed if MIMIR edited code this session.
Inside an allocation, `srun` only starts a step and asks nothing more.

### LSF

MIMIR recognises LSF the same way: `bjobs` on the `PATH` makes a host `login`, and
`LSB_JOBID` with this host in `LSB_MCPU_HOSTS` makes it `in_allocation`. The
`execution_context` says `scheduler: lsf`.

From a login node, the agent submits to LSF through the same tools as to Slurm.
`bench_try` sends a bench's trials, and `cluster_submit` sends any
other command. Both write a `#BSUB` script and pass it to `bsub`. `cluster_job_status`,
`cluster_watch` and `cluster_cancel` follow the job with `bjobs` and `bhist`, and cancel
it with `bkill`. The arguments keep Slurm's names: `partition` is the queue,
`constraint` becomes a `select[]`, `account` a project (`-P`), and `wall_time` is
rounded up to the minute. A build sent to its own queue runs ahead of the measurement:
the run job waits on `-w "done(<build>)"`, and `-ti` kills it if the build fails. A
remote LSF login node is learned like a Slurm one, after one `ssh <host> bjobs`, or
with `cluster_schedulers(add=...)`. The listings read LSF too: `cluster_partitions`
lists the queues (`bqueues -l`) open to the user (their `USERS`, groups expanded with
`bugroup`), `cluster_nodes` the batch hosts (`lshosts`, `bhosts`, `lshosts -gpu`) in the
queues whose `HOSTS` take them (host groups expanded with `bmgroup`), `cluster_queue`
the jobs (`bjobs`), and the Cluster drawer and the node profiles read the same.
`cluster_allocate` opens an interactive `bsub -I`. A host's state is given in Slurm's
words (`IDLE`, `MIXED`, `ALLOCATED`, `DRAIN`, `DOWN`), its own `bhosts` status beside it.
In the shell, `bsub` and `bkill` are refused, like
`sbatch` and `scancel`, so every submission is tracked.

You can also work from an allocation you open, with MIMIR started inside it:

```bash
bsub -Is -q <queue> -n 32 -x -W 8:00 bash      # an exclusive node, interactively
export MIMIR_WS_TOKEN=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
python -m mimir.client.ui.ws.server.main --port 8765 --cwd <workspace>
```

From your machine, `ssh -J <login> -L 8765:localhost:8765 <node>` (the server stays
bound to the node's loopback), then point `mimir.wsUrl` at `ws://localhost:8765` and
`mimir.wsToken` at the token. There, a bench with a `local` target measures on the node.
A campaign keeps its baseline across allocations as long as the nodes have the same
hardware: it compares the machine signature, not the host name.

### Sub-agents on the cluster

At the "build & run" level, a sub-agent may be given the Slurm submitters too. It
works in a copy of the repository of its own, `sub-xxxxxxxx` on branch
`mimir/sub-xxxxxxxx`, so two sub-agents never share a build tree or a job's output.
Each of its submissions asks for approval like yours.

Its jobs run from that copy, so the compute nodes must see it. Copies go in
`mimir.subagents.copiesDir` when set, else in a scratch directory (`$SCRATCH`,
`$CCCSCRATCHDIR`, `$SCRATCHDIR`…) a node probe saw the nodes write to, else under
`$SCRATCH`, else in the local temp directory; in the last case the copy lands on the
login node's disk, and the sub-agent is told its jobs cannot read it. A copy is kept while a job submitted from
it may still be running.

### When the compute nodes do not see the workspace

A workspace on an automount only the login nodes have (`/appli_RD/...` mounted by
`autofs`) is one no job can start from: the job dies before writing its log. MIMIR
does not give up there:

1. `cluster_probe_node` records, from a node, whether the workspace, the bench store,
   MIMIR's installation and the usual shared directories (`mimir.hpc.sharedDir`, `$WORK`,
   `$STORE`, `$SCRATCH` and their per-site names, `$HOME`) are there;
   `cluster_node_profile` reports it (`paths_seen`). A batch submission a probe showed the
   nodes cannot start is refused before the queue wait: the workspace or the bench store
   out of their sight (`MIMIR_BENCH_DIR` moves the store to a filesystem they see).
   MIMIR's installation out of their sight is no obstacle to a bench's trials, which run
   nothing of MIMIR's on the node.
2. The refusal points the agent to the `run-on-cluster` skill, which says how to move
   the work: it picks a directory the nodes see with room for the project (it tells you
   where; the site's quota tool says what is left) and copies the project there with
   the shell, a git clone on a branch of its own carrying the uncommitted changes and
   untracked files.
3. The work is done in the copy. An optimisation runs from the current session: the
   bench is set up in the copy (`bench_setup(root=<the copy>, ...)`), and its trials and
   batch jobs work there. Other work there is a new MIMIR session's, opened in the copy;
   the agent first writes the copy a MIMIR.md, read at start, with the work to
   continue, so that session does not begin from zero.
4. The work goes back as the copy's branch, pushed to the original repository (the
   copy's remote); you merge it. From a scratch copy, the agent pushes after each kept
   best, before the site purges it.

The agent's scratchpad, where it writes throwaway scripts and test files without
asking, follows the same rule: `mimir.workspace.scratchDir` when set, else
`$SCRATCH/mimir-<uid>-<workspace>`, else the same under the temp directory. A job can
therefore run a test script the agent wrote there. Give the setting a directory of its
own (`$SCRATCH/mimir-scratch`, not `$SCRATCH`): everything under it is writable without
approval. For the same reason MIMIR refuses to put a sub-agent's copy inside it.

---

## 8. GitHub Token (Optional but Recommended)

The `github` MCP server uses the GitHub REST API. Without a token it is rate-limited
to 60 requests/hour.

```bash
export GITHUB_TOKEN=ghp_...
```

Or add it to the SLURM job script / shell profile. The server reads it from the
environment automatically — no config file needed.

---

## 9. Quick Smoke-Test

```bash
cd /tmp/test-project && mkdir -p src
mimir --model nemotron-3-super:120b   # or: python -m mimir.client.ui.cli.main --model <model>
# At the prompt:
> list the files here
```

If you see tool calls being dispatched and a final answer returned, everything is
working correctly.
