# MIMIR Client Detailed Reference

> **MIMIR docs** — [Overview](../README.md) · [Architecture](ARCHITECTURE.md) · [Setup](SETUP.md) · [Policy](POLICY.md) · [Client internals](CLIENT_DETAILED.md) · [Servers](SERVERS_DETAILED.md) · [Extension](EXTENSION_DETAILED.md) · [Plugins](PLUGINS_DETAILED.md)

Where each responsibility lives under `mimir/client/`, how a query runs, and what the
headless engine does. Behavioural *rules* live in [`POLICY.md`](POLICY.md); this file is
about structure and flow. The VS Code frontend has its own file,
[`EXTENSION_DETAILED.md`](EXTENSION_DETAILED.md).

---

## Quick reference

### Where things live

| Package | Owns |
|---|---|
| `config/` | the vocabulary: `paths`, `limits`, `settings` (the closed sets of each user setting), `servers`, `models` and the model catalogue, the `preferences` store |
| `protocol/` | the shapes that cross a boundary: `events` (event types, the private answer extras), `messages` (chat-message invariants, `reconcile_tool_pairs`), `tool_call`, `tool_result`; `event_sink` (`emit()`: structured events to a bound callback (WS) or JSON on stdout (CLI)); `human_pause` (time spent waiting on a person, not charged to a tool's timeout) |
| `tools/` | what the client knows about tools: `capabilities` (the registry each server declares into), `bash_classify` (what a shell command does), `display` and the previews (how a call and its result read on screen) |
| `context/` | the `ExecutionContext` dataclass and its read-only `ContextView`, query signals, `@`-mention attach, the checklist file, the checkpoints a rewind reads, `current_call` (the tool call running in this context, which a card raised inside it names), `live_turn` (the running turn's steps on disk) |
| `core/` | the contracts: `ports` (`AgentPort`, `HumanIO`), `settings` (`apply_setting` / `read_setting`), `human` (`TerminalHuman`, `Unattended`) |
| `prompt/` | system-prompt construction |
| `extensions/` | everything the user drops in the workspace `.mimir/` — servers, skills, plugin packs |
| `integration/` | server lifecycle: spawn, tool discovery |
| `guardrails/` | behaviour governance — `policy/` blocks (a pipeline of gates), `nudges/` advises (one cascade), the root holds what both read |
| `llm/` | the LLM backends behind one `LLMBackend` interface, and the token calibration they share |
| `query_engine/` | a turn: the loops, tool dispatch, history and budget |
| `tool_execution/` | argument normalization, path rewriting, post-write checks, result formatting, `direct` (a tool call the user made themselves) |
| `session/` | a conversation independent of its front-end: `conversation` (`Conversation`, `Conversations`), `store` (`SessionStore`), `commands/` (the slash commands both front-ends share) |
| `ui/` | the front-ends — `ui/cli/` and `ui/ws/` |
| `agent_core.py` | **`MimirAgent`**, the engine every front-end pilots; implements `AgentPort`. Not UI |
| `mimir/runner/` | the headless batch engine. A sibling of `client/`, not under it |

### A turn

| Module | Owns |
|---|---|
| `turn.py` | `run_agent_query` and `run_loops`, the driver: a mode switch returned by a loop (`ModeSwitch`) selects the next strategy, without recursion |
| `loop_base.py` | `StepLoop`, the template every loop is: drain steering → budget → call the model (with retry and the draft hold) → text-only or tool-call step |
| `agent_loop.py` | `AgentLoop` — the autonomous strategy |
| `plan_loop.py` | `PlanLoop` — read-only exploration, the plan document, the approval that switches to agent mode |
| `readonly_guard.py` | `filter_readonly_tool_calls` — the call-time write/exec guard the read-only modes share |
| `dispatch/` | `ToolDispatcher`: `admission` (dedup, read-only, backstop), `execution` (one call, its timeout, its post-processing), `inject` (what is put back in front of the model) |
| `history.py` | context budgeting: trim → compact → force-fit → repair, plus the compaction marker |
| `context_budget.py` | `context_budget_for(model, mode)` — the window a model actually has |
| `streaming.py` | the model call (retry/backoff), `process_response`, the single `get_backend` handle |
| `jobs/background.py` | detached jobs: detect, register, await in-turn (a `RunWatcher` the turn follows itself, for the CLI), adopt a handover, `open_editor` |
| `jobs/poll.py` | `poll_until_terminal` / `read_summary` — the one poll loop every watcher uses |
| `jobs/watcher.py` | `RunWatcher`: registering a detached run, polling it to its end, building its `job_complete`, and the check-in cycle (`job_checkin`: 30 s, 2 min, 10 min, 30 min, then hourly, at once on a log alert); a subclass says where they go. A conversation's `JobWatcher` and a sub-agent's `ChildWatcher` are both one, and the package exports what a watcher outside the engine builds on |
| `deferral.py` | setting a turn parked on a card aside, and resuming it with the answer |
| `finalize.py` | `finalize_answer` / `record_turn` |

### Slash commands

One registry, `session/commands`: a `Command` parses its arguments and returns a
`CommandResult` — a setting's new state, a card (a listing, something irreversible), or
an error — and each front-end renders it (`ui/cli/chat_commands.render_text`;
`ui/ws/handlers/panel._send_command_result`). `/think` = `/thinking` =
`/thinking-depth`, `/stream` = `/streaming`.

| Command | Where | Does |
|---|---|---|
| `/help`, `/status` | CLI | usage; current mode, depth, approvals, trusted tools |
| `/mode [agent\|plan\|ask]` | both | switch session mode |
| `/thinking <depth>` | both | `off` · `auto` · `quick` · `medium` · `deep` · `max`, or the rung's index |
| `/temperature <0-2>\|default` | both | sampling temperature for the current model; `default` sends none |
| `/enforcement strict\|light\|off` | both | the guidance-nudge dial ([POLICY.md](POLICY.md#nudges-by-enforcement-level)) |
| `/approvals manual\|auto\|all` | both | who answers the approval cards ([POLICY.md](POLICY.md#policy-gates-by-approval-mode)) |
| `/batch on\|off` | both | queue write approvals until the end of the turn |
| `/streaming on\|off` | both | token streaming |
| `/context compact\|full` | both | window policy |
| `/subagents explore\|build` | both | how far a sub-agent may go |
| `/backend ollama\|vllm\|ray` | both | switch the LLM backend (process-wide) |
| `/memory list\|clear\|delete <name>` | both | the memory store |
| `/bench list\|status <name>\|usage\|end <name>\|clean <name>\|delete <name>\|doctor <name>\|import [path]` | both | each bench against its baseline, one bench, the disk the benches take, close a campaign, drop a bench's closed campaigns but the last, remove a bench once no campaign is open, its doctor's checks, what each proxy of a `proxy_bench/` becomes as a bench (`bench_setup(from_proxy=...)` sets it up) |
| `/modules [refresh\|<term>]` | both | module-catalogue status, rebuild, or search. Status never builds |
| `/trust <tool>`, `/untrust <tool>` | CLI | session-wide trust for one tool |
| `/servers`, `/skills`, `/nudges` | CLI | list or toggle, persisted in `preferences.json` (the webview has a panel) |
| `/resources` | CLI | what `@`-mention can attach |
| `/undo` | CLI | revert the last turn's writes |
| `/compact [threshold <N>]`, `/ledger` | CLI | compact now; expand the last answer's verification ledger |
| `/cancel`, `/diag` | WS | stop the run in flight; what the event chain has done |

A setting is checked by `core.settings.parse_setting` before anything changes, so a
value refused is refused at once — also before any agent exists, when the pool would
otherwise record it and fail at replay.

### Key constants

All in `config/limits.py`.

| Constant | Value | Bounds |
|---|---|---|
| `TOOL_CALL_TIMEOUT_SECS` | 120 | default per-call wall; a tool may declare its own |
| `TOOL_CALL_TIMEOUT_MAX_SECS` | 1200 | the clamp on a tool-declared wall |
| `VALIDATION_RETRY_BUDGET` | 5 | failures of one file, or one command, before release |
| `REPEATED_EDIT_FAILURE_LIMIT` | 2 | identical failed edits before the write gate refuses |
| `IDENTICAL_REPEAT_THRESHOLD` | 3 | identical successful results before `IDENTICAL_REPEAT` |
| `PLAN_EXPLORE_MAX_TURNS` | 8 | after which the document tool unlocks regardless |
| `LLM_RETRY_ATTEMPTS` | 8 | transient backend failures retried with backoff (1 + 8 attempts) |
| `LLM_RETRY_AFTER_MAX_SECS` | 60.0 | the longest `retry-after` a provider is granted |
| `OVERFLOW_SHRINK` | 0.85 | a prompt refused as too long is fitted to this share and sent again |
| `MCP_HANDSHAKE_TIMEOUT_SECS` | 60.0 | a server silent past this is left out |
| `MCP_RESTARTS_MAX` | 3 | restarts of a dead server, per agent |

---

## Purpose

The client orchestrates the local MCP stack:

1. starts MCP servers as child processes over stdio;
2. discovers their tools and JSON schemas at connect time;
3. exposes those tools to the selected backend (vLLM, Ray Serve, Ollama, Anthropic);
4. routes each call to the owning server;
5. applies the policy gates and the nudge cascade;
6. runs in `agent`, `plan` or `ask` mode.

---

## config

The vocabulary and per-model resolution. No logic beyond parsing.

### `paths.py`, `limits.py`, `servers.py`, `settings.py`

`paths` resolves where things are — `WORKSPACE_ROOT`, the workspace `.mimir/`
(`MIMIR_DIR`), the per-workspace `STATE_DIR` kept outside the repository, `SERVER_BASE`,
`SKILL_BASE`. It resolves them **as it is imported**, which is why the WebSocket entry
point applies `--cwd` before importing anything that imports it. `limits` holds the step,
timeout, history and nudge constants listed [above](#key-constants). `servers` is the
bundled server registry (`SERVERS`, `SERVER_DESCRIPTIONS`). `settings` is the closed set
of each user setting — `CONTEXT_MODES`, `ENFORCEMENT_LEVELS`, `APPROVAL_MODES` and the
spoken `all`, `BACKENDS`, the sub-agent rungs, the temperature bounds — and their
parsing; applying one to an agent is `core.settings`.

**The thinking-depth ladder.** `THINKING_DEPTH_LABELS` is `off · auto · quick · medium ·
deep · max`, with budgets `(-1, -1, 512, 4096, 16384, -1)` where `-1` means no token
budget. The default is **`auto`**: thinking is on, uncapped, and self-calibrated — a prompt
directive asks the model to keep the block short on a trivial turn and spend a long chain
only where the task is genuinely uncertain, rather than a classifier deciding for it. The
fixed rungs impose a budget instead, applied as set at every step;
`max` is on and unbudgeted *without* the calibration directive.

The depth is **live**: it travels in the backend payload and is read per step, so `/thinking`
mid-run lands on the very next one. `loop_base._sync_thinking_directive()` rebuilds
`messages[0]` only when the run enters or leaves the `auto` rung, since that is the only
rung whose directive lives in the system prompt — one deliberate prefix-cache miss on an
explicit user action, and a single comparison in steady state. `on` stays accepted as an
alias for `auto`. Sub-agents run at depth 0.

### `models.py`

Per-model and per-mode resolution, read from the matched vLLM profile.

`enforcement_level(model, backend)` → `strict` | `light` (**default**) | `off`, and `off`
on the Claude API (`anthropic` backend) whatever name it serves the model under, and on
GitHub Copilot (`copilot` backend), each nudge being a billed step more. It governs **only**
the guidance nudge layer and the plan-mode explore phase — never the verification nudges,
and never the approval or write guards. Which categories survive at each
`(enforcement, mode)` is the `GUIDANCE_BY_LEVEL_MODE` table in `guardrails/nudges/tiers.py`;
[POLICY.md](POLICY.md#nudges-by-enforcement-level) reproduces it with the reasoning.

Resolved **once** at construction into `self.enforcement` — the model is immutable for an
agent's life — and read through `resolve_enforcement(agent)`. A profile opts up with
`"enforcement": "strict"`; `/enforcement` overrides at runtime.

### `preferences.py`

Load and save of the soft-hide toggles: the disabled server, skill and nudge names,
written sorted and atomically to `<STATE_DIR>/preferences.json`. Only *disabled* names are
stored, so a newly added server or skill is visible by default. It is agent **state**, not
a user extension, which is why it lives under the state dir rather than the workspace
`.mimir/`.

The same file holds `temperatures`: the sampling temperature the user chose, per served
model name. A model absent from it sends **no** temperature, and the server applies the
model's own `generation_config`. The agent loads the value at construction and again when
the model is switched (`apply_setting(agent, "model", …)`), so each model keeps its own and a sub-agent of the same model starts from it.
Both loops read `agent.temperature` before each call, so a change lands on the next step.
Only vLLM, Ray and Ollama forward it. Anthropic's extended thinking requires 1, so the
webview hides the control there. Each save rewrites only its own keys and keeps the rest.

---

## core

The contracts the layers above agree on.

| Module | Holds |
|---|---|
| `ports.py` | The agent's ports, as `Protocol`s so a test hands in any object with their members: bricks by need (`ToolRegistry`, `WorkspacePaths`, `ToolRunner`, `Approvals`, `AgentSettings`, `TurnHost`, `Connections`), one composition per layer (`NudgeAgent`, `ObserverAgent`, `PolicyAgent`, `ExecutorAgent`, `ConnectorAgent`, and in the engine `DispatchAgent`, `JobsAgent`, `FinalizeAgent`), and `AgentPort`, every brick, for the loops and the turn. `HumanIO` — how the agent reaches a person: `approve_tool`, `approve_paths`, `ask` |
| `settings.py` | one table, `SETTINGS`: per setting, how to `parse` it (raising `ValueError` with the message to show), how to `store` it on an agent, how to `read` it, and what is in force with no agent. `apply_setting(agent, name, value)` and `read_setting(agent, name)` are the only way any front-end changes or reads a setting |
| `human.py` | the two `HumanIO`s that need nothing but the agent: `TerminalHuman` (stdin; EOF answers no) and `Unattended` (the benchmark runner) |

What a front-end lends the agent is one `AgentHost` (`MimirAgent.attach`): its `HumanIO`,
a watcher for the runs the agent detaches (a `RunWatcher`), the steer channel the user
types into while a turn runs, and where to say a state changed (`states_changed`). The
terminal lends a person only (`TerminalHuman`, `CliHuman`); the WebSocket worker lends its
`HumanBridge`, its `JobWatcher`, its steer queue, and its outbox for `state_changed
{names}`, which the journal does not keep; the sub-agent server lends the relay to the
delegating session, its `ChildWatcher` and that watcher's steers. `watched()` reads the runs
the watcher holds, [] when there is none or it cannot be read; `awaits_run()` is true when
one is held and the host opens a turn at its end (`resumes`, the WebSocket worker only).

---

## session

A conversation, independent of the front-end showing it.

| Module | Holds |
|---|---|
| `conversation.py` | `Conversation`: the working window (`history`), the untrimmed record (`history_full`), the transcript (`display`), what the running turn inherited (`submitted_len`), and what is owed between turns — finished runs not yet given a turn, the check-in held back, the live steering. `commit_answer` writes a finished turn by the one rule both front-ends use. `Conversations` hands every asker the same object per id. `trim_front` is the front-trim both front-ends fall back to |
| `store.py` | `SessionStore` — `<STATE_DIR>/sessions/<id>.json`, atomic writes, a revision that refuses a stale save, sub-agent cards |
| `commands/` | the slash commands ([above](#slash-commands)): `base` (`Command`, `CommandRegistry`, `CommandResult`, `CommandHost`), `settings`, `housekeeping`, `agent` |

**One copy per conversation.** The pool owns the `Conversations`; a connection holds a
reference to the one on screen, and both write the same object, on the server's one event
loop.

**The session file.** `<STATE_DIR>/sessions/<id>.json`:

| Key | Holds |
|---|---|
| `id`, `title`, `title_custom` | uuid4; the title, and whether the user chose it |
| `created_at`, `updated_at` | ISO-8601 |
| `preview` | the first 80 characters of the first user message |
| `summary`, `summary_msgs`, `summary_version` | the one-sentence description, the prose-message count it covers, the generator version |
| `llm_history` | the working window sent to the model |
| `llm_history_full` | the same, never trimmed: what a resume falls back to (a window carrying a compaction summary is reloaded instead) |
| `display_messages` | the transcript the webview renders |
| `carry_context` | the agent's `CarryContext` |
| `todos`, `todo_deps` | the checklist and its dependencies |
| `pending_interaction` | the card a deferred turn waits on (`query_engine.deferral`), or null |
| `context_mode` | `full` or `compact`, so a resume budgets the window before its agent exists |
| `rendered_seq` | how far the client has rendered the journal |
| `window_epoch` | bumped each time the window is rewritten from the front (compacted, trimmed): a checkpoint's window length cuts it only while this has not moved |

---

## extensions

The single home for everything the user drops into the workspace `.mimir/`. One module per
extension type, env-overridable, fail-open. `config/paths.py` keeps only the path
primitives (`MIMIR_DIR`, `resolve_extension_dir`, the `*_DIRNAME` / `*_DIR_ENV` constants).

| Module | Provides |
|---|---|
| `servers.py` | `all_servers()` — bundled `SERVERS` merged with `discover_user_servers()` (scans `.mimir/servers/server_<name>.py\|.js`, env `MIMIR_SERVERS_DIR`). A name colliding with a bundled server is skipped, so the core is protected. `all_server_descriptions()` does the same for the toggle panel |
| `skills.py` | `resolve_skills_dir()` — `.mimir/skills/`, env `MIMIR_SKILLS_DIR`. Loading itself is `MimirAgent.load_skills(..., merge=True)`, where a same-named user skill overrides the bundled one. Only names and one-line descriptions reach the prompt (`model_invocable_skills()`); a body is read on demand by the `load_skill` tool |
| `plugins.py` | `load_plugins()` / `resolve_plugins_dir()` — scans `.mimir/plugins/`, env `MIMIR_PLUGINS_DIR`, and imports each pack into an `ExtensionSet` (`core/extension_set.py`), loaded once per directory and shared by the agents of that workspace. A pack self-registers through `register_policy_check` / `register_nudge` / `register_post_tool` as an import side effect; registrations made outside a load (an embedding app) go to the ambient set every workspace set reads through |

Nothing is auto-created in `.mimir/` — it is the user's alone. Copy-to-customize examples
live in [`mimir/examples/`](../mimir/examples/), one `README.md` per type.


### Rewinding to a message

Any message that opened a turn can be edited in the chat. Sending the edit goes back to
just before that message: everything after it leaves the conversation, the files the
agent wrote since are put back, the runs it started since are stopped, and the edited
text is sent as a new query.

**Checkpoints** (`context/checkpoints.py`). `on_query` opens one per message, keyed by the
id of the bubble the client sent it under (`message_id`), before the message is added. It
holds the lengths of `history_full` and `history`, the `window_epoch`, the window itself
(`window_head`, what differs from the record such as compaction summaries, then the record
from `window_from`), the agent's carried context and the checklist. Until the next message it collects, from every turn (wake turns
included), the first content of each file the agent writes and the runs it starts. Kept
in the conversation's directory, under `checkpoints`: one small JSON file per checkpoint,
so a write rewrites only the current one, and the contents in a content-addressed `blobs`
directory. `Checkpoints.of(session_id)` hands every writer in the process the same object.

| What wrote | How its original is kept |
|---|---|
| an edit tool (`is_write`) | the executor reads the target before the call (`note_before`) and digests it after (`note_written`), whatever the approval mode |
| a shell command that is not read-only | `bash_effect.capture` also reads the repository's dirty and untracked files; after the call `keep_originals` takes a clean file's original from the index (`git show :path`), a dirty one's from those bytes, and a new file's as absent. Outside a repository, the scanned files' bytes. A file changed in the background after the call returned is not seen |
| a run (`JobWatcher.adopt` during a turn) | its descriptor, for its cancel op |

A file past `CHECKPOINT_MAX_FILE_BYTES`, or a dirty file past
`CHECKPOINT_SHELL_DIRTY_MAX_FILES`, is recorded as one whose original is not known.
The global memory, the bench store and anything that left the machine are
not covered.

**The plan** (`Checkpoints.plan`). Going back to message *k* needs, per file, the content
it had before *k*: the earliest of the checkpoints from *k* on that saw it. A file whose
content now differs from what the agent last left in it was changed by someone else (the
user, another conversation) and is left as it is, the same rule as the batch review's
revert. A file already at its original is skipped.

**The rewind** (`ui/ws/connection/handlers/rewind.py`), on the server's loop:

1. the pending wakes and the held check-in are dropped, so nothing starts a turn;
2. the turn in flight is cancelled and waited for: until `AgentWorker.turn_open` is
   false, which is once its answer is on the outbox (`is_busy` goes false before the
   answer is written). The cancel is sent again every 0.25 s, for a turn still being set
   up; `cancel` never stops the query loop's own task. The answer is then committed by one
   `pump_once`, and what the turn queued for this client dropped. A turn still running after
   5 s refuses the rewind (`rewind_plan` with `available: false` and a `reason`) before
   anything is touched: its answer would otherwise land after the cut;
3. the plan is worked out again; the runs are withdrawn all at once
   (`JobWatcher.withdraw`: the watch is dropped and the run marked reported before its
   cancel op is called, so its ending never wakes the conversation), waiting at most 2 s
   for their cancel ops;
4. the files are put back (`Checkpoints.restore`, a temporary file renamed into place) and
   the batch review forgets them;
5. `Conversation.rewind` cuts the record at its old length, and the window too while
   `window_epoch` has not moved, else puts back the window the checkpoint kept (one
   without it rebuilds the window from the record, and the next query's budget fits
   it again); cuts the transcript before the bubble; restores the carried
   context and the checklist, which are written back to the agent and the todo file;
6. the checkpoints from *k* on are dropped, a `rewind` line is journaled, and the rendered
   watermark moves past it, so a replay never brings back what was cut;
7. a note of what was done joins the transcript, and `rewound` carries the cut
   transcript to the client, which sends the edited text as a new query.

---

## context

The per-query state schema, the tool vocabulary, and the `@`-mention attach.

### `execution_context.py`

The `ExecutionContext` schema and its lifecycle. The context is nine records, one per
concern, plus one field read across all of them (`workflow_state`):

| Record | Holds |
|---|---|
| `discovery` (`Discovery`) | what was searched, inspected, read and found to exist |
| `edits` (`Edits`) | written files, the replace tracking, `edit_failures` (one `EditFailures` per file: the identical-patch count and the streak) |
| `checks` (`Checks`) | validated files, their tiers, failed checks, the built-in floor's findings |
| `execution` (`Execution`) | the run ledger, tests run, the exercise advice, scheduler ids nothing watches |
| `env` (`Environment`) | unresolved imports, the env probe, installs |
| `denials` (`Denials`) | refused calls and the escalation log |
| `plan` (`PlanState`) | the checklist and its file |
| `nudges` (`NudgeState`) | fire counts, transient reminders, one-shot correctives |
| `bookkeeping` (`Bookkeeping`) | the loop's own state: message↔file map, pins, skills, mode, workspace root, dispatch guards, images held for a result |

Each field declares its default, its types and its `traits`; `leaf_fields()` walks them
all, `ctx.get(name)` and `ctx.home(name)` reach a field by name, and `ctx.take(name)` reads
and resets a one-shot one. `validate_execution_context()` checks every declared type;
`ensure_execution_context()` refuses anything that is not a context.

**Field traits.** The `traits` frozenset on each field declares what it *is* — `CARRY`,
`FILE_PATH`, `KNOWN_FILE` — and `fields_with(*traits)` derives every list built
from them: the carry (a query starts from it and hands back what it ends with, so a pin a
skill reload moved does not come back; flags kept once raised), session serialisation, the delete purge,
`known_existing_files`. None is hand-maintained.

**Named predicates, not bare set membership.** `was_read()` / `is_known_to_exist()` /
`was_checked_for()` name the distinctions [POLICY.md](POLICY.md#what-each-field-means)
states, so a call site cannot reach for the wrong set. `was_read()` answers "was it read"
and deliberately *not* "was it read whole": reads are capped and targeted, so a window that
stopped at the cap is the normal case.

**Two axes, never mixed.**

- `validated_files` + `validation_tier_by_file` — the **check** axis. The tier ladder is
  `structural` < `syntax` < `static` < `compiled` < `measured`, raised monotonically and
  retracted wherever `validated_files` is, since evidence is about one revision. Every
  checked file starts at `structural`, which the in-process floor establishes with nothing
  installed — that is why the mandatory axis is never waived for want of a binary.
  `compiled` needs a toolchain and is demanded nowhere; `measured` has one route, a server
  that ran the file *and recorded which file it ran*. Report-only: it gates nothing and
  fires no nudge. A file not readable as text lands in `unverifiable_files` instead.
- `runs` + `VERDICTS` — the **run** axis, with `record_run()` / `unsettled_runs()` /
  `failed_runs()`. One entry per execution holding `completed` (the machine's half),
  `verdict` + `reason` (the model's half) and `failures` + `attempts` (the repair history).
  A run credits no file, and a file's check says nothing about a run. See
  [POLICY.md → Verdicts](POLICY.md#verdicts) for what each verdict reaches.

**Plan evidence.** `plan_evidence_ready()` holds once a file was read, by the model or by
a sub-agent that reported on it (`delegated_read_files`). Nothing seeds these fields, so a
fresh context carries no evidence.

**Notable fields.** `edits.edit_failures` (per file, consecutive failures *regardless of
patch* drive the `error_recovery` reminder, identical ones the hard block; the file stays in
the read sets — a wrong anchor is not missing content).

**Who writes what.** `execution_context.WRITERS` declares the units that may write each record, and `test_architecture` holds the code to it; this table names the modules.

| Record | Written by | Read by |
|---|---|---|
| `discovery` | `guardrails.observations` (discovery, files, shell), the carry merge | the policy engine, the nudges, the history budget |
| `edits` | `guardrails.observations.files` | the write policy, the nudges, the ledger |
| `checks` | `verification.ladder`, `observations.files`, `builtin_check` | the cluster guard, the nudges, the ledger, the completion report |
| `execution` | `verification.ladder` (`record_run`, `record_exercise_obstacle`), `verification.verdict`, `observations.shell`, `observations.runs` | the ledger, the completion report, the exercise and stuck-repair nudges |
| `env` | `observations.env`, `observations.shell` | the env nudges |
| `denials` | `observations.evidence` (`record_denial`, which the agent's approvals call; the clearing), `dispatch.inject` (`handback_told`) | the denial ladder, the completion report |
| `plan` | `observations.plan`, `query_engine.turn`, `plan_loop`, `dispatch.inject` | the commitments check, the checklist reminders |
| `nudges` | `nudges.cascade`, `nudges.reminders`, `observations`, `verification.ladder` (resets), `dispatch.inject`, `agent_loop` | the per-category caps, the injections |
| `bookkeeping` | `query_engine.dispatch`, `turn`, `loop_base`; `tool_execution.executor` (a result's images, until the dispatch takes them) | the history budget, the dispatch guards |
| `workflow_state` | `guardrails.workflow.set_workflow_state` | every state gate |

### `capabilities.py`

The single source of truth for tool *semantics*, and there are **no hardcoded
classification lists**: each server declares its tools' caps with
`@mcp.tool(**tool_caps(...))`, and `connect_server` builds the per-agent registry
`agent.tool_caps`.

**27 capability flags** today. The authoritative list with one line each is the
[capability table in `PLUGINS_DETAILED.md`](PLUGINS_DETAILED.md#tool-capabilities) — it is
deliberately not re-enumerated here, because two copies drift. Separate from the flags, the
three **reversibility levels** (`REVERSIBLE` / `RECOVERABLE` / `IRREVERSIBLE`) are their own
vocabulary; `SENSITIVE` is derived from them rather than declared beside them.

- `ToolCaps` — the descriptor. Besides `name` and `capabilities` it carries `arg_roles`,
  `fallbacks`, the status `label`, the approval `scope` spec, `risk_note`, `preview`,
  `reversibility`, `timeout_secs`, `readonly_when` and `run_outcome`. The last four are
  what let the loop read a per-tool decision instead of holding a name-keyed table.
- `is_write()` (= `EDIT` ∪ `CONTENT_WRITE` ∪ `REMOVE`) and `clears_edit_loop()` (= `READ` ∪
  `VALIDATE`) are derived **helpers, not declared caps**, so a server cannot declare the
  parts and forget the umbrella.
- `infer_tool_caps(tool)` resolves with three-layer precedence: our descriptor in
  `tool.meta["mimir"]`, then the standard `annotations` (`readOnlyHint` / `destructiveHint`,
  the coarse path for a foreign server), then a conservative default of empty caps plus
  path-arg inference from the input schema.
- Query helpers — `names_with_cap`, `has_cap`, `path_args`, `arg_role`, `fallbacks`,
  `label_for`, `kind_for`, `timeout_for`, `scope_spec`, `name_for_cap`,
  `unannotated_live_tools` — all
  take the per-agent registry, and **with no registry they resolve to empty**. There is no
  static fallback, deliberately.

The registry is strictly per-agent, because `spawn_agent` runs sub-agents concurrently with
a subset of servers.

### `signals.py`

Nothing in the client reads the wording of a request: a keyword match over natural language
guesses at intent, and a gate or a nudge has to rest on something checkable.

- `SOURCE_FILE_EXTENSIONS` — every spelling of every language MIMIR may write, independent
  of what this machine has installed, because the mandatory check runs in-process. This
  tuple decides only whether an edit is *recorded as produced work*. It also carries the
  structured-data extensions the floor holds a real parser for (`.json`, `.toml`, `.ini`,
  `.cfg`, `.xml` and dialects), and deliberately not YAML, which has no stdlib parser. A
  spelling missing here (`.f03`, say) is an edit never recorded as modified.

### `context_view.py`

`ContextView` and one read-only view per record (`DiscoveryView`, `EditsView`, …): the
same fields with `AbstractSet`, `Mapping` and `Sequence` for the containers and read-only
properties for the rest. `ExecutionContext` satisfies it as it is. A function that only
reads takes it, and mypy refuses a write through it; `test_architecture` holds each view
to its record's fields.

### Images a tool returns

`normalize_tool_content` leaves a note where an image block was, never its base64, and hands
the image (`{media_type, data}`, at most `IMAGE_MAX_BYTES`) to the executor, which holds it by
call id (`Bookkeeping.held_images`). The dispatch puts it on the tool message (`images`) when
the model is shown images — Claude always, a model served elsewhere with
`MIMIR_SEES_IMAGES=1` — and else says in the note that it was not shown. The Anthropic
backend sends it inside the `tool_result`, the OpenAI-compatible one as `image_url` parts of
the user turn after the results, Ollama as its own `images` field; a window counts an image
at `IMAGE_TOKEN_ESTIMATE` tokens.

### `resource_context.py`

User-attached context via `@`-mention — **context, not model-invokable tools**. Both
frontends call `augment_query_with_resources` to expand a raw message into an effective
query with the referenced content prepended.

- Two attach kinds: **MCP resources** (read-only, URI-addressed data a server exposes —
  `@memory://all`, or the `@memory` shorthand; the registry is populated at connect time,
  resource templates included: `@trial://solver/7`, or `@trial:solver/7`, is an instance of
  the bench's `trial://{name}/{number}` and is read from it, `template_match` reading each
  `{part}` as one path segment)
  and **workspace files** (`@src/foo.py`, or a slice `@src/foo.py:10-20`, read locally — no
  server needed).
- A mention is `@` plus a run of non-whitespace, resolved against the registry then the
  filesystem. **Unknown `@x` tokens are left untouched**, so ordinary prose uses of `@` are
  never swallowed.
- Whole-file attaches are soft-capped to protect the window; an explicit line range never is.

---

## prompt

### `system_prompt.py`

Builds the system prompt and the dynamic blocks appended to it.

**`build_base_system_content()` — doctrine + core.** A resolved `.mimir/system_prompt.md`
replaces `_DEFAULT_DOCTRINE_CONTENT` (identity, style, scope, workflow, reasoning) and
nothing else. `_CORE_SYSTEM_CONTENT` is appended after it either way, with no opt-out. A
section is core when it states a mechanical fact about MIMIR's own tools, or an obligation
the loop checks at runtime — which is why `CoreNudgeCoverageTests` maps every
verification-layer nudge to a phrase inside it.

The override goes first so its identity opens the prompt and the hard rules keep the
recency slot. `## Planning & todo` is core for a concrete reason: the loop refuses to
conclude while a non-optional checklist step is open, so an application prompt that dropped
that section would leave the loop blocking on a contract the model was never given.

The default persona is a scientific-computing / research engineer, with a
correctness-then-performance validation hierarchy. `## Validation` splits tier 1 into
**1a — executability** (the check, settled by the loop itself and named as such so the model
never claims to have run it; then build and run, both optional, both stated by capability
rather than by binary) and **1b — correctness**, required when an edit changes what the code
computes: compare against something independent of the code under test, assert the property
that defines the requirement rather than a weaker proxy, report results as `key=value` lines
so they are recorded rather than claimed, and — the required escape hatch — say so plainly
when no oracle is available instead of inventing one. Kept deliberately general; per-domain
technique lives in the on-demand `write-tests` skill so the permanent prompt stays short.
`test_context_file.py` guards both the length ceiling and the one-instruction-per-line shape.

**`build_system_content(...)`** assembles the memory, todo and plan sections on top of the
base. The one unconditional block is a pair of absolute paths — the **workspace root** and
the **scratchpad** — followed by the two rules that follow from scratch not counting as
produced work: nothing throwaway in the workspace, and what runs once does not become a file
at all. Neither path touches the disk to resolve, so the prefix stays byte-stable and
cacheable.

The root is a **prerequisite, not a safeguard**: file tools reject relative paths, so the
model needs it to construct any in-workspace destination. It is there to be *joined*, not
reasoned about. No phrasing makes an inferred root reliable — a bare-name root reads like a
subdirectory — so the prompt states the absolute path and infers nothing.

**The live checklist, and where state may not sit.** The system message says how the
checklist reaches the model and holds none of its state: in agent mode, the checklist is
said in the conversation, as a note (`checklist_note`, starting `[Task checklist]`) put
before the user's message by `query_engine.turn._say_checklist`, whenever it differs from
the last note the conversation the model reads holds — a tick, a new list, a list cleared
(said once as gone), or a note the history passes took out. A finished list is said as
finished, not as the plan of record, so a new task is not steered back to it. Within the
turn, the checklist tools reply with the whole list as it now stands (`CHECKLIST_STATE`,
rendered by `shared/checklist` as the note renders it), and `dispatch._pin_checklist` pins
the latest such reply, releasing the one before. In `messages[0]`, every tick rewrote the
system message, and a provider's cache of everything after it: within a turn at each step
ticked, and between turns at each turn that followed one.

> **The invariant: a block of STATE never occupies the last position of the prompt.**

Every chat template appends its generation prompt after the last message, so whatever sits
there is what the model is asked to respond to or continue — and a checklist has nothing to
answer. The symptom is template-dependent and the failure is not: one template continued the
block's own text until the run was stopped, another emitted a short reasoning block then
EOS. Measured on one backend: **37 empty turns / 108 draws** with the block in the tail,
**0 / 84** without, **0 / 40** with the same text in `messages[0]`. The numbers say where it
was quantified, not where it applies.

The corollary is the sorting rule: **pilotage** — nudges, reminders, the empty-turn retry —
belongs last, because that is its function, and it measured harmless there. **State** does
not. The placement is unconditional; nothing tests the model or the template. It *removes* a
per-model workaround: the block was a tail `user` turn specifically because a tail `system`
turn broke one template's generation prompt, a distinction that measured irrelevant to the
real failure (7/40 vs 8/40).

The block carries no discovery evidence (read files, existing paths, planned targets): the
paths are already in the transcript, and a bare list of them is a pattern the model
**copies** rather than uses.

**`rebuild_system_content(agent, active_mode, execution_context)`** is the single answer to
"what must `messages[0]` be after a rebuild": the mode's prompt. Four sites rebuild it —
mode switch, thinking-rung change, plan→agent handoff, initial build. No skill is ever in
it.

A skill the **user** invokes — every `/<name>` in the query, at its start or after
whitespace, naming a skill (`query_engine.skill_invocation`) — is joined to the query that
named it, in order, before the first step, and announced as `⊙ Skill invoked`. That is the
user's decision, never the model's: the body is there whatever the toggles or
`disable-model-invocation` say. In the request it came with, it stays in the conversation
for the follow-ups of the same task, and the query's opening message is never summarised
within the turn; one copy per conversation, so a skill an earlier query invoked is not
joined again. `skills_loaded` records it (with no call), so a tool declaring the skill does
not join it either. One the **model** loads mid-run with `load_skill` stays where it
landed — the tool result in the tail — and is protected there by a pin. Nothing
caps how many, and a skill may be loaded again: the reload moves the pin to the new result
(`skills_loaded` maps each skill to its pinned call), and the earlier copy becomes ordinary
history.

### `variants.py`, and `config/prompt_variants.py`

The prose is named: `system_prompt.SECTIONS` gives every section a stable id, and
`nudges.messages.MESSAGES` every constant message (the ones built from arguments are not
among them). The prompt and the messages read their texts through
`config/prompt_variants.text`, which answers the variant in force, else the code's.
`variants.load_variant(path)` reads a JSON variant (`{"name", "sections", "messages"}`)
and refuses an id the code does not have; `use_variant(variant)` puts it in force for a
block. It is how a wording is measured before the code is changed.

### The pin

One set of ids, `execution_context["pinned_call_ids"]`, and three passes that honour it. It
exists because the tail is where the context budget does its work: `_trim_tool_history`
evicts whole tool results, `_maybe_compact_intra_query` summarises the middle of the list,
and `force_fit_to_window` truncates largest-first. All three would carry off a skill body,
and the model has been told the method is in its context; or the latest checklist reply,
the only place the model reads the list as ticked within the turn. Three pinners, each moving
its own pin: `_pin_loaded_skill` (one per skill, `skills_loaded`), `_join_skill` (the skill
a tool declares with `skill=`, joined to its first successful reply in the conversation and
recorded in `skills_loaded` the same way, so a later load moves that pin) and
`_pin_checklist` (one in all, `PlanState.checklist_call_id`), all through `_move_pin`.

- `_trim_tool_history` skips pinned ids outright, by `tool_call_id` — the same structural key
  as `tool_msg_files`, never a substring scan.
- `_maybe_compact_intra_query` carves each pinned result out of the slice it is about to
  summarise, **together with the assistant turn that declared it**. The pairing is not
  optional: `reconcile_tool_pairs` drops any tool message not immediately preceded by that
  turn, so a body saved alone would be deleted by the very next repair pass — protection that
  looks like it works and does nothing.
- `force_fit_to_window` sorts pinned messages to the **end** of the reduction order rather
  than protecting them. Protecting them there could only turn an over-window prompt into a
  hard `ContextOverflowError`; ordering them last means a body is cut only once everything
  else has been, and usually not at all. Doing nothing was not an option either — the order
  is largest-first, and a skill body is the largest single message in the list.

---

## integration

### `server_manager.py`

`connect_server()` spawns the MCP server subprocess, initialises the `ClientSession`,
discovers its tools, registers them in `agent.tool_owner` / `agent.tools`, and builds
`agent.tool_caps[name] = infer_tool_caps(tool)` — the per-session registry every other layer
queries.

`connect_servers()` is the startup path, and connects a whole registry in two phases:
every server process is started first (immediate — the spawn does not wait on the child),
then the handshakes are awaited together. What a handshake waits for is the child
interpreter importing the MCP SDK, about two thirds of a second and the same two thirds
in each of the twenty, so done one after the next it *was* the startup — fourteen seconds
before a first query could be answered, against a little over one for the same registry
overlapped. The two phases also keep the asynchronous contract intact: each session is
entered on `agent.exit_stack` from the caller's own task, so the stack stays single-task
and `stdio_client`'s cancel scope is unwound where it was opened. Registration stays
sequential and in registry order — `agent.tools` is sent to the backend on every request,
so an order that depended on which child answered first would move the prompt prefix and
cost the backend's cache. A handshake not answered within `MCP_HANDSHAKE_TIMEOUT_SECS`
fails like any other. A caller that can do without a given server passes `on_error` and
gets the rest — the WS worker (which shows a card naming the server left out), the CLI and
`spawn_agent`; with no handler the first failure is raised and the caller closes the
half-built agent.

Every session is a `ServerSession`, which knows its server's name and script. A request
the client stops waiting for (Stop, a call past its budget) is cancelled on the server too
(`notifications/cancelled`), so the work behind it ends rather than running on unread.
A server's `notifications/resources/updated` naming a state goes to the front-end, its
name unread (`_make_message_handler`, `AgentHost.states_changed`).
`restart_server()` starts a server whose process died again, in a task of its own that
holds the new transport until the agent closes (a restart happens inside whatever call
found the server dead, and anyio's contexts must be left by the task that entered them).

---

## llm

The pluggable LLM backends behind one interface, plus token counting.

| Module | Is |
|---|---|
| `base.py` | the `LLMBackend` interface (`chat(...) -> dict`) and token counting |
| `factory.py` | `get_backend()` — the process-wide selector singleton |
| `ollama_backend.py` | Ollama adapter with streaming text / thinking / tool-call collection |
| `vllm_backend.py` | vLLM OpenAI-compatible adapter |
| `ray_backend.py` | `RayBackend(VllmBackend)` pointed at the Ray Serve router |

- **Token counting** (`base.py`): `count_text_tokens()`, `message_token_counts()`,
  `count_messages_tokens()`, with a per-content cache and an `allow_network` flag so an
  async loop can avoid a blocking tokenize call. The default `_tokenize_text()` is a
  chars-per-token heuristic that a subclass may override with an exact tokenizer.
- **Calibration that outlives the process** (`token_calibration.py`): the two figures
  measured against the server's own `prompt_tokens` — the per-call prompt overhead and
  the history's chars-per-token — are cached in `<state>/token_calibration.json`, so a
  session reopened against a fresh server is accounted for exactly as soon as its agent
  is up, instead of only once its first answer lands. The ratio is keyed by model; the overhead by a
  fingerprint of everything it is made of (model, context mode, system prompt,
  advertised tools), so a changed fixed part is a miss and the honest estimate answers
  rather than a stale measurement.
- `served_models()` reports the model ids an endpoint exposes, `[]` where a backend cannot
  enumerate itself. It is what lets the WS server resolve an unspecified model without
  testing which backend is active.
- `get_backend()` reads `LLM_BACKEND` (`vllm` / `ray` / `anthropic` / `ollama` / `copilot`). Note the
  `else` arm is Ollama, so an unrecognised name resolves there rather than raising. Shared
  process-wide, so token counts cached in the worker thread are reused by front-end budget
  checks.
- **vLLM** does strict OpenAI message normalization for replayed tool-call history,
  per-model `extra_body` from the profiles, and streaming tool-call delta merge by index.
  It overrides `_tokenize_text()` with an exact count from vLLM's `/tokenize` endpoint,
  falling back to the heuristic on any error. The endpoint is read through one overridable
  seam, `_config() -> (base_url, api_key)`, and the model-length cache is keyed by
  `(endpoint, model)` so two servers offering the same model name do not share a window.
- **Ray** inherits the request shaping, reasoning profiles and tool-call handling unchanged —
  Ray Serve orchestrates GPUs and drives vLLM engines behind the same API. What it overrides
  is what the *router* may not serve: `_fetch_context_window()` detects the router's
  `max_model_len` first and falls back to `MIMIR_RAY_MAX_MODEL_LEN` only when the plain
  `/v1/models` shape carries none, and `_tokenize_text()` latches after the first failure so a router
  without `/tokenize` costs one round trip rather than one per count. The `ray` package is
  not a client dependency — it runs on the cluster.
- **Copilot** (`copilot_backend.py`) reaches GitHub Copilot's models through the Copilot SDK,
  whose runtime runs an agent loop of its own. It is made to serve MIMIR's loop one step at a
  time: a session (SDK `mode="empty"`) gets MIMIR's system prompt in replace mode, MIMIR's
  tools as declarations without a handler, none of the runtime's own tools, no tool search,
  no large-output rewriting and no compaction of its own. A tool call the model makes pauses
  the runtime at `external_tool.requested`; `read_step` returns the step's text, reasoning,
  calls and usage once every call waits and its usage is read, before or after the requests
  (`_USAGE_GRACE_SECS` at most for a usage that does not come), or at `session.idle`, and the
  next call answers the pending calls
  with the results MIMIR appended (`handle_pending_tool_call`), so a whole turn runs on one
  session, natively, as one Copilot request. A `Conversation` keeps a session for as long as
  each call keeps the *shape* of the history it holds (`shape`: roles, call ids, the text of
  user turns), then adds the results of its pending calls and any user turns after them, or
  user turns alone. User turns after the results (a steer, a reminder) are sent mid-turn
  (`mode="immediate"`), which the runtime puts after the results, before the next step. Text
  MIMIR cuts in place — a failed call's digested arguments, an evicted result — and a
  reminder it takes back after its call change no shape: the session, which still holds
  them, is *drifted*, and is kept until its reported prompt passes `DRIFT_PRESSURE` of the
  window. A call that changes the shape (a compaction, a retry, another system prompt or
  tool list), or a drifted one past that pressure, gets a fresh session that imports
  MIMIR's history through `session.history.importConversation` — tool calls and results as
  native records — and is sent the last user message, or, when the history ends with tool
  results, `CONTINUE_PROMPT` as the application rather than the user; `reopened` counts
  them, and each is logged. A fresh session writes the whole prompt to the provider's cache
  again and, mid-turn, is billed as a request of its own, so keeping the session is what
  keeps a long turn fast and cheap. Up to `SESSION_CAP` sessions are kept, least recently
  used dropped and deleted. A side call runs on `MIMIR_COPILOT_SIDE_MODEL` (`auto`: the
  first included model, multiplier 0) when it is set; a session title (`summary`) does by
  default, since each side call is a request billed at its model's multiplier. The worker
  sends the panel's model picker `served_models` once its agent is up: a connect made before
  finds none, and the connect form has no endpoint to read Copilot's from. The SDK client
  lives on an event loop of its own thread (`Runtime`), since the loop calls the model from
  worker threads. Not being signed in is a `CopilotError` with status 401, never retried.
  The context window is the model's `max_prompt_tokens` from `list_models()`, unless
  `MIMIR_COPILOT_MAX_INPUT_TOKENS` pins it.

---

## guardrails

Behaviour governance. `policy/` blocks, `nudges/` advises, `observations/` writes the
blackboard, `workflow/` holds the state, `verification/` establishes what is verified. None of
them knows a server's domain: what a server forbids is a seal it publishes (`shared/exec_seals`). Rules live in [`POLICY.md`](POLICY.md) — this section says where the code is.
Paths below are relative to `mimir/client/guardrails/`.

### `workflow/` (root)

The workflow state model and the completion report — shared by policy **and** nudges, which
is why it sits at the root. `state`, `denials`, `commitments` and `completion`; the texts
the loop sends live in `nudges/messages.py`.

- `WORKFLOW_STATES`, `set_workflow_state()`,
  `pending_validation_paths()`, `has_pending_validation()`; against the retry budget,
  `check_budget_spent()`, `repairable_pending_paths()` and `every_pending_check_spent()`,
  the one reading of "nothing left to repair" the ladder, the nudges and the completion
  gate share. `commitments` gives `required_unchecked_steps()` the same way.
- **The denial ladder**: `denial_stage(ctx, scope)` / `worst_denial_stage(ctx)` /
  `handback_required(ctx)` / `handback_scopes(ctx)` / `approval_is_settled(ctx, scope)`.
  Counted from `denial_history`, which is append-only *precisely because*
  `denied_tool_calls` is cleared when an action later succeeds. `approval_is_settled` is the
  one predicate the policy engine consults to decline re-prompting. Thresholds in
  `config/limits.py`. See [POLICY.md](POLICY.md#if-approval-is-refused).
- `turn_made_commitments(ctx)` / `unhonoured_commitments(ctx)` — did this turn commit to
  producing something, and is some of it still undone? Three signals: an edit happened, a
  set of target files was declared, or a checklist was written and a step of it ticked. A
  checklist written and not started is a proposal: a turn may set out a plan and stop to
  ask, without being held to carry it out. Not
  `code_mutation_started`, which would read a turn that declared eight files and wrote none
  as pure discovery — the exact case the completeness guards exist for.
- `unchecked_checklist_items(ctx)` — the single reader of live checklist state outside the
  prompt builder. **Fails closed to `[]`** on a missing or unreadable file, so a run without
  a checklist behaves exactly as before rather than having an obligation invented for it.
  Optional steps are tagged, not filtered.
- The agent-loop and plan-loop copy, including the loop-control correctives, whose *firing*
  decision lives in the loops and `query_engine/dispatch/`.
- `finalize_incomplete_answer(answer, ctx, termination)` returns the model's prose followed
  by the report as a **marked block**, the same contract the ledger uses: the front-ends lift
  it off and render it collapsed. It picks one of three headlines — see
  [POLICY.md](POLICY.md#if-approval-is-refused). `is_incomplete_answer()` is the predicate
  the CLI's re-plan offer and the sub-agent `completed` flag read, off the marker's `status`.
- `_collect_completion_issues()` splits pending validation into three buckets —
  budget-exhausted, failing-but-retryable, fresh-unvalidated — and adds open checklist steps.
  It deliberately does **not** collect a missing verdict, nor a file the plan named and never
  wrote: both print under their own headings, reported and charged at nothing. Its
  "all validated" line is tier-qualified and governed by the **weakest** tier across the
  change; the label once said "highest" while printing the floor.
- **The report speaks only in the past tense.** The termination reason is computed where the
  loop exits and passed in, rather than inferred downstream from a retry budget:
  budget-with-room-left means "the loop would try again" only while the loop runs, and read
  from a final report it became a promise nobody was going to keep.
- `evidence_handback_message(ctx)` — once per query, before the report is assembled, the
  ledger is injected as a user turn so the model rewrites its summary having *seen* it.
  "Successfully implemented, complete and correct" printed above "Modified files never
  checked" is a missing fact at the moment the prose is written, not a rhetoric problem to
  police afterwards. The checklist's open steps are left out (`checklist=False`) when
  `unfinished_plan` said them this turn or while the turn waits on a run, and with nothing
  else to say there is no hand-back. `agent_loop._owed_handback` decides it, for the answer
  and for whether a draft is held back.

### `observations/`

The writer of the `execution_context` blackboard, shared by policy and nudges.
`record_tool_observation()` builds one `Call` and hands it to each observer of `ORDER`, a
fixed order pinned by `test_observations.py`. The observers live by domain: `files`,
`discovery`, `plan`, `env`, `shell`, `runs`, `evidence`.

- `files.edit_outcome` merges edit success and repeated-failure tracking.
- `shell.command` classifies each bash segment and credits the blackboard on success.
- `shell.bash_validation` runs status-agnostically and drives **two axes from one
  command, never mixed** — neither of them the mandatory one, which no command performs any
  more. A *checker* on a dirty file it names marks it validated on exit 0 and charges its
  retry budget on a non-zero one. A *reformat* credits nothing: it rewrites the file and
  exits 0 whether or not the code is correct. An *execution* validates no file at all.
- `runs.run_outcome` reads a server's declared `run_outcome` spec — the floor under a
  model's stated verdict, which withholds credit and never grants it.
- `ladder.register_run_failure` charges a run's failure against the repair budget and
  steers back to `edit`, but only where code was actually mutated. Past the budget it
  releases to `conclude` rather than wedging.

### `verification/`

| Module | Holds |
|---|---|
| `builtin_check.py` | the in-process check every modified file owes |
| `ladder.py` | what a check or a run that passed or failed does to the workflow state |
| `runner_output.py` | `judge_run`: did a run reach a good end |
| `verdict.py` | the model's verdict on what a run's output showed |
| `ledger.py` | the verification ledger: `build_ledger` / `render_ledger` / `split_answer_ledger` |

### `verification/verdict.py`

`apply_verdict()` — the model's stated reading of a run's output, applied to the runs it
addresses. Five verdicts, two target sets, and a deliberate reach asymmetry; the full rules
are in [POLICY.md → Verdicts](POLICY.md#verdicts).

### `verification/builtin_check.py`

The in-process check every modified file owes: a stdlib parser where one exists, a
structural scan otherwise. `sweep_builtin_checks()` runs it as **one sweep** where the loop
asks whether it may conclude, never after each write, so a file edited ten times is read
once — on the revision it will ship at.

### `policy/`

| Module | Holds |
|---|---|
| `engine.py` | `evaluate_tool_preconditions()` — the gate order and the two pack slots; async, since the gates that ask the person await the answer |
| `asking.py` | `ask_person()` — the answer to a gate, waited for off the loop when the front-end answers from another thread |
| `violations.py` | violation enrichment, path clarification |
| `gates.py` | `check_cluster_submit()`, `check_sealed_exec()`, `check_out_of_workspace_access()` |
| `write.py` | `check_write_policy()`, `has_delete_context()`, `write_policy_violation()` |
| `approval.py` | `ApprovalManager`: prompts, `always` grants, batch queue, snapshots, revert |
| `tools/bash_classify.py` (read here) | `classify_bash_command()` / `bash_command_is_readonly()` |
| `readonly_exempt.py` | the read-only dual-use waiver, in any mode |
| `plugins.py` | `PolicyCheck` descriptor + `register_policy_check()`; the checks run are the agent's `extensions.policy_checks()` |

Two details worth stating here:

- `_trusted_read_roots()` is the client mirror of the roots the servers admit silently. It
  shares `shared.paths.trusted_read_roots` with them, **plus `constants.STATE_DIR`
  appended explicitly**: the shared helper resolves the state dir from `MIMIR_STATE_DIR`,
  and `server_manager` places that variable only in the *server subprocesses'* env. Without
  the explicit append the agent could not read back its own plans without a prompt, while
  the servers — which do see the variable — would have allowed it.
- `enrich_violation_payload()` sets `policy_stage`, `tool`, `state` and `status`: what
  blocked the call, never what to do next.

Per-query tool-list construction is **not** here — it lives in `guardrails/policy/toollist.py`,
and withholds nothing but what the mode forbids.

`toollist.grantable_tools(agent)` answers a different question: what the orchestrator may
hand to a **sub-agent**, as `{tool: owning server}` (the child connects servers, not
tools). Four filters, in this order: the user's server toggles, already applied by
`agent.advertised_tools()`; the orchestrator's own mode, so a read-only mode has no write
surface to give away and delegation cannot be the way around plan mode; the **sub-agent
rung** the user set (`agent.subagent_level`, persisted in `preferences.json`), which at
`explore` leaves nothing that writes and no `CLUSTER_SUBMIT` tool (allocation hours); and
`tools.capabilities.reserved_for_main`, the tools a child is never granted — `MAIN_ONLY`
(the plan the user approved, writing the shared memory) and `DELEGATE` (no recursion).
`grantable_writers()` says which of the granted tools would change the tree, because the
spawning server holds names and has no registry until it connects the servers; a child
granted one of those works in a copy of the repository. All of it travels with the
delegating call only, in its `_meta`.

### The agent's own root

`MimirAgent.workspace_root` is the tree **this** agent works in — the module constant
`WORKSPACE_ROOT` for the agent the user drives, the worktree for a sub-agent given a copy.
Three places read it instead of the import: the out-of-workspace gate
(`guardrails/policy/gates.py`), the system prompt, and `connect_server`, which hands it to the servers as `MCP_FILES_ROOT` / `SEARCH_ROOT`.
`STATE_DIR` and `MIMIR_DIR` deliberately do **not** follow: memory, preferences and
`.mimir/` extensions stay the real workspace's — a sub-agent works on a copy of the code,
not in another project.

### The scientific-computing panel

The panel is the servers' **states** (`shared/state.py`; *State resources* in
`SERVERS_DETAILED.md`): `Panel.state()` reads every resource registered with a `schema`
(`published_states`), but those the frontend names in `skip`, with the frontend's args
per state (`reads`) and `refresh` on the reader's ⟳, all at once, and passes each on
unread as `{uri, name, schema, data}` in the report's `state`; `read_state` reads one. The
frontend words and lays them out; this end never reshapes them.

`Panel.code_map()` serves the map tab: it reads the state
`mimir://code_map` (`read_state`, below) and returns its data as the map, for the
`code_map` message; the lab's state `mimir://bench.map` is read at the same time,
with the message's `bench`, `combined` and `benches` as `bench_name`, `combined` and
`benches`, and its data rides along as `session`. A message
naming another tree (`root`, a sub-agent's copy) passes it to both; a map that tree
cannot give answers `{"unmapped": root}`, which the tab reads as the tree gone, apart from
no map at all.

The report carries the runs the watchers hold, and those the sub-agents still working
wrote of theirs, as they are (`runs`): the frontend places them on the machines its states
drew, since what a cluster is made of came from a server and what is running on it is this
client's own watcher state, which no MCP server can see. The calls a button may run are
those the report offered, a state's `actions` at any depth or a section row's `call`
(`connection/panel_actions.offered_calls`); `panel_call` runs one only if it is there,
exactly as offered. A prompt a state offers (`{id, prompt, args}`, the map's asks) is
kept per state, from the report and from the map tab's steps (`offered_prompts`);
`panel_prompt {name, args}` asks one only if a state offered it with every arg it fixed
unchanged (`prompt_offered`), of the server publishing that state
(`worker/panel.get_prompt`, `prompts/get`, any arg not a string sent as JSON, since MCP's
are strings), and answers `prompt_text` with what the server worded.

### `nudges/`

At most one reminder per step. `cascade.maybe_append_nudge()` walks the built-in table
`CORE_NUDGES`, then the packs' rules; both answer the `Nudge` protocol (`name`, `layer`,
`budget_key`, `fires`, `text`), and a nudge the user switched off is skipped in that one
place. `budget_key` defaults to the name and is what lets several rows ration one counter.
The package splits by role: `reminders` (inject and drop), `tiers`, `predicates`,
`exercise`, `cascade`, `messages`.

The full per-nudge table, with what each fires on and which survive at each level, is in
[POLICY.md](POLICY.md#nudges-by-enforcement-level). What belongs here is the shape:

- **Verification layer** — runs at every enforcement level: `error_recovery`,
  `stuck_repair`, `validation`, `regression`, `unexercised`, `unfinished_plan`.
  `test_nudge_table.py` asserts this set is disjoint from `ALL_GUIDANCE`, so a verification
  row can never be silently switched off by enforcement.
- **Guidance layer** — skipped entirely at `off`: `env_resolution`, `env_cleanup`,
  `unwatched_run`.
- **Order per step**: core verification → pack verification → *(stop if `off`)* → core
  guidance → pack guidance. The first row whose predicate holds wins.
- `tiers.GUIDANCE_BY_LEVEL_MODE` is the declarative `(enforcement, mode)` table, consulted
  through `guidance_enabled` inside each guidance predicate.
- `needs_incomplete_finalization()` blocks on the check axis, a hand-back, and open
  non-optional checklist steps — the last checked **first**, because the check axis concludes
  from validation alone, which is no evidence about steps the model never started, and set
  aside while the turn waits on a run that resumes the work (`waiting`). It reads
  `workflow_state` nowhere: that condition made the *recommended* axes mandatory, since a
  failed run sends the state machine back to `edit`.

**Every predicate reads recorded state, never the wording of the request.**

**A run nobody is watching.** `unwatched_run` is the row that rule shaped most. The failure
it guards is a job submitted outside MIMIR — through a site launcher, a submission script, a
shell on another host — which leaves no descriptor: nothing polls it, no wake is owed when it
ends, and the server stops on its idle TTL with the run still going. Silent at both ends, and
a night lost. The tempting predicate is a pattern over the command text, and it is a guess:
it fires on a `grep sbatch` and misses every wrapper ever written. So the fact is established
where it can be: a server that can ask the scheduler and read the submission directories —
and `runs.unwatched_runs` records it, payload-driven rather than keyed on a tool name (it
is not even handed one), so any server reporting the same field earns the same reminder.
Which is what makes it reach the *ordinary* case: the job goes out through a site launcher
and is checked with a `squeue` a second later, neither of them a typed cluster tool, so the
bash server answers with the gap on any command that just proved the scheduler answers. The twin half is the
clearing: an answer carrying a watcher's handle for an id has made that id watched, and an
array adopted under its base id clears the tasks the queue listed separately. It fires at the
conclusion, which is the last moment the record can still be written, and it is one of the
three rows kept at `light` — costly, hard to detect, and not self-correcting.

`nudges/messages.py` holds the message copy for every built-in row; its constant messages are read through `message(id)`, so a prose variant can reword them. `nudges/plugins.py`
holds the `NudgeRule` descriptor and `register_nudge()`; the rules run are the agent's
`extensions.nudge_rules()`;
pack guidance rules are tier-gated by `rule_tier_enabled()`, suppressed when their name is in
`agent.disabled_nudges` (toggleable via `/nudges`), and capped per query.

---

## query_engine

The step loop: call the model, dispatch tools, trim history, inject reminders. The module
split is [above](#a-turn).

### The loops: `turn.py`, `loop_base.py`, `agent_loop.py`

`run_agent_query()` (in `turn.py`) does the shared setup into a `TurnContext` — the agent
(as an `AgentPort`), the execution context, the messages, the callbacks, the options — and
`run_loops()` runs the strategy for the mode: an `AgentLoop` or a `PlanLoop`, both
`StepLoop`s. A loop that has to change mode (the plan approved, say) returns a
`ModeSwitch` and the driver starts the other strategy on the same turn; there is no
recursion between the two. Every exit path routes end-of-query bookkeeping through
`finalize_answer()`: annotate the answer, save carry context, stash the full messages. Nothing is written to memory there: that is the model's call, made during the run.

**Completion is `if not tool_calls:`** — the model emitted no tool call. There is no goal
check, so the honesty surface is the verification ledger appended to every answer. Full
format in [POLICY.md](POLICY.md#verification-ledger).

- **Setup** — reset the per-query tool cache, build a fresh `ExecutionContext`, apply the
  carry context, assemble the system prompt.
- **`stream_chat()`** — iterative streaming backend calls, retrying transient failures with exponential backoff and jitter, cancel-aware. Thinking
  blocks stream for live display, and the reasoning stays on its step's message (`reasoning`):
  the next steps of the turn read it back, and `finalize.record_turn` strips it from the
  turns before the one that ends. UI events go through `emit()`. A failure is judged by its HTTP status when it
  carries one (408, 409, 429 and 5xx are tried again, any other 4xx is not), else by its
  text; an error of MIMIR's own code (`TypeError`, `AttributeError`, `NameError`,
  `ImportError`) is never retried, and a call given up is logged with its traceback. The
  wait is the backoff, or the provider's `retry-after` / `retry-after-ms` when longer (up to
  `LLM_RETRY_AFTER_MAX_SECS`). The SDK clients retry nothing themselves (`max_retries=0`,
  a 10 s connect timeout built with the SDK's own `Timeout`), so this loop is the one place
  a call is tried again. What a failed attempt streamed is taken back: a `stream_reset`
  event (`text_chars`, `thinking_chars`) leaves the screen and the recorded prose before the
  status line announcing the retry. Stop closes a stream being read
  (`ChatTurn.closed_on_stop`), so a provider that went quiet does not hold the turn.
- **When the provider stops the step** (`StepLoop.call_model` and the loops):
  a prompt it refuses as larger than its window (`llm.base.is_context_overflow`) holds
  the turn under `OVERFLOW_SHRINK` of what was sent, is fitted to that and sent once more
  (`fit_after_overflow`, a `context` status of kind `overflow`); a refusal
  (`finish_reason` `content_filter`) ends the turn saying so (`on_refusal`) instead of
  being retried as an empty turn; and the calls of a reply cut by the output limit are
  answered, not run (`refuse_cut_calls`), with how to write a large file in parts.
- **The turn's steps on disk** (`context/live_turn.py`). Each step's messages are added to
  the conversation's `turn.live.jsonl` as the loop produces them, and the file goes when
  `run_agent_query` returns. A conversation loaded with one left behind — the server died
  mid-turn — takes those steps back (`Conversation.take_interrupted_turn`), its calls
  paired, with an answer saying the turn was interrupted.
- **`ToolDispatcher`** (`dispatch/`) — takes the model's per-call `doing` description out of the
  arguments first (the client adds that parameter to every tool's schema; no server declares
  or receives it), *before* the dedup key, so two identical calls with reworded descriptions
  stay one call instead of walking past the repeat guards. Then dedups `(name, args)` within
  a step, and across steps for writes. A call naming an argument its tool's schema does
  not declare is refused before it runs (`call_refused`, `why: unknown_args`), with the
  names the tool takes: a server's MCP layer drops unknown fields and answers `ok`, so the
  model would believe a setting it never made. A schema that sets `additionalProperties`,
  or a tool without named parameters, is not judged. Reads run concurrently through `asyncio.gather`; **writes are serialized**, so two
  edits to one file, or a read racing a write, cannot interleave. Each call is wrapped in
  `asyncio.wait_for` with the wall `capabilities.timeout_for` resolves — the tool's own
  `timeout_secs` if it declared one, else `TOOL_CALL_TIMEOUT_SECS`, clamped by
  `TOOL_CALL_TIMEOUT_MAX_SECS`.
- **A dead server is started again.** Any exception from a call becomes an ordinary tool
  error rather than killing the turn, with "retry once" as the advice — except one that
  says the server's process is gone (`executor.server_gone`: the connection closed under a
  pending request, or `ClosedResourceError` / `BrokenResourceError` / `EndOfStream`). The
  executor then starts that server again with the same tools (`agent.restart_server`, at
  most `MCP_RESTARTS_MAX` times per server). A call that is safe to repeat (no write, no
  card, a read-only invocation) is sent again once; any other is told its effect is
  unknown and to check it before repeating. A server that does not come back gets the
  dispatch's last word: it names the server, lists the other tools it has taken down, and
  tells the model to stop and report what is unfinished.
- **Step budget** — there is none. A query runs for as many steps as the work takes: it
  ends when the model delivers an answer, when a guard stops it (empty turns, validation
  budget), or when the user interrupts. Only a caller that asks for a bound gets one —
  the runner and `spawn_agent` pass their own `max_steps` (30), and the loop nudges the
  model to summarise two steps before that boundary. `max_steps` 0, the default, means
  no ceiling.

**Three cross-step repeat mechanisms**, all keyed on the call and its arguments:

| Mechanism | On | Does |
|---|---|---|
| write dedup | an identical write | collapses it |
| failing-call guard | an identical **failed** non-write call | corrects it at `SOFT_REPEAT_THRESHOLD`, hard-blocks at `HARD_REPEAT_LIMIT`, returning a synthetic error so the model gets feedback instead of spinning to the ceiling |
| identical-success annotation | the same result digest `IDENTICAL_REPEAT_THRESHOLD` times | appends `IDENTICAL_REPEAT`. Nothing is withheld |

**A repeated *successful* call is annotated, never guarded.** There was a redundant-success
guard — result hashing, a soft corrective, a hard block, and history surgery to keep one
copy — and it is gone. A repeated read is answered by the per-query cache: no round trip, no
refusal, no rewriting. What replaced it is upstream: a read says what it served and where to
resume, so the second identical read has less reason to happen. The annotation exists
because the spin it catches is invisible to everything else — the failing-call guard counts
only failures, and a nudge fires only once the model stops calling tools, which a spinning
model never does.

**`post_dispatch_inject()` is the mid-tool-loop channel**, carrying the five reminders the
end-of-turn table cannot reach, because that table only fires once the model *stops* calling
tools — and a model retrying against the wrong interpreter, chasing a moving test, or told
to hand back is by definition still calling tools. The five, and the fact that only
`env_resolution` carries an enforcement gate, are tabulated in
[POLICY.md](POLICY.md#loop-control-correctives).

### `plan_loop.py`

- **"Is a plan recorded"** is read from `plan_written` in the execution context, where
  `plan.todo_flags` sets it by telling the two `TASK_PLANNING` forms apart via the
  `plan_steps` arg-role. The prose document is the **only** form plan mode produces: the
  ordered checklist is written after the user approves, at the start of execution.
  `toollist.hidden_planning_tools()` decides by capability which writers a read-only mode
  exposes — **ask** hides both, **plan** hides the checklist tool — and
  `filter_readonly_tool_calls` re-applies the same set at call time,
  so a hallucinated call is answered rather than executed. Hiding a tool is what lets both
  prompts drop the matching prohibition: an absent tool needs no rule and no prompt tokens.

  The loop does not re-derive this from tool names: counting the checklist alone would miss
  a plan recorded in prose and send the model back to rewrite a plan it already has.
- **The explore phase.** Plan mode runs in two phases and the plan-document tool records
  nothing during the first. A call to it is refused
  (`PlanLoop._refuse_plan_document`, with the exploration nudge's own text) and the nudge
  asks for the exploration rather than for the plan. The phase flips the moment
  `plan_evidence_ready(ctx)` holds — a file actually **read**. The tool stays listed throughout: withholding it meant
  rebuilding the tool list when the phase flipped, and a changed list voids the prompt
  prefix for every step after.

  This replaced an after-the-fact advisory gate that fired *after* the plan was written and
  only appended a nudge: it never stood between the model and a plan written over file
  names. A plan mode that offers the document from turn 1, under a nudge calling the plan
  mandatory, makes a plan *to explore* the cheapest way out — so the fix refuses the tool
  until code is read rather than policing the plan's wording. Because greenfield work has
  nothing to read, `PLAN_EXPLORE_MAX_TURNS` unlocks
  the tool regardless and the model is told to state its gaps: plan mode always reaches a
  plan.

  Where a `DELEGATE` tool is connected, phase 1 is a **fan-out**: the nudge and the mode's
  prompt block ask for one to three read-only sub-agents in a *single* response. What they
  read comes back and is credited to `delegated_read_files`, which `plan_evidence_ready`
  counts — otherwise the phase would punish the fan-out it just asked for.
- **The anti-parroting guard.** A turn that calls tools never reaches the delivery branch,
  so a model that keeps re-reading or rewriting the recorded plan would loop to the ceiling
  and the user would never be asked to approve. After the plan is recorded the model gets
  `_PLAN_POST_RECORD_TOOL_TURNS` (2) further tool-calling turns; past that its calls are
  dropped and the turn falls through to delivery and approval on the prose gathered so far.
  The drop is **not** conditioned on prose having been emitted — a model stuck in this loop
  typically emits tool calls and nothing else, which is exactly the shape it exists for.

### `history.py`

Context budgeting: trim → compact → force-fit → repair, once before each model call.
Every count is per message (`message_wire_form`), cached by text with the least recently
used evicted first, and the tool schema is serialised once per turn (`tools_wire_form`); the
vLLM backend sizes the answer from the same counts rather than tokenizing the whole prompt
again. `enforce_context_budget` rewrites
`messages` **in place while the turn runs**, so a position the front-end measured before
submitting stops meaning what it meant. The loop records the message the turn opens on and
resolves it back to an index by **identity**, not equality, so two byte-identical job wakes
are not confused. A stale boundary re-archives whatever the rewrite shifted past, drops
whatever it shifted over, and cuts through an assistant↔tool pair on the way.

**What a compaction keeps.** The system message, the query's opening message and the newest
step stay verbatim. The tail starts at a pair boundary (`protocol.messages.pair_safe_tail_start`,
shared with the WebSocket front-end's compaction), so a step of many calls keeps its assistant
turn and never loses its results to the pairing repair. Of the history before the opening and
the steps after it, the heavier span is the one summarised.

**The compaction marker's count is cumulative.** `compacted_exchanges()` reads the count out
of the summary a second pass is about to swallow and adds to it, rather than counting that
message as one exchange. It is what the model reads to judge how much of its own past it
cannot see any more; counting per pass would make every pass announce less than the one before.
A second compaction feeds the previous summary back through the summariser, so the window is
always `[system, task, exactly one summary, last two exchanges]` and never a stack of them.

**A step is bounded before it is appended, not after.** `bound_step_results()` clamps one
step's tool results — per result, and per step together. The step loop owns the history, so it
owns this too (`StepLoop.bound_results`) and hands it to `query_engine/dispatch/`, which applies it
just before it appends the results: the dispatch runs calls and knows no token budget. Everything else here runs too late to help: `_trim_tool_history`
deliberately exempts the current step from eviction (a sub-agent's whole answer is one of
those results), so the only thing that could touch them was the force-fit backstop, and only
once the window was already over. That is how four parallel fetches took a 200k window to
215k in a single step, one of them a 131k-token HTTP 403 body, with nothing given the chance
to object.

The shares are set so that a tool returning its **own documented maximum** is never
what this cuts. Measured against every ceiling MIMIR ships, the largest legitimate
single result is `github_get_file` at 256 KB — about 65k tokens — so half of a 160k
usable window clears it, where the quarter share this started at (40k) would have cut
a file fetch doing exactly what it is designed to do. A backstop that fires in normal
operation is not a backstop; it is a second, worse ceiling that degrades results
silently. A test holds the line against re-tightening. On a window too small to hold
those ceilings at all — a served 32k, where one 128 KB page cannot fit whatever anyone
does — something has to give, and these shares only decide it earlier and more fairly
than the force-fit pass would have.

Both budgets are fractions of the usable window rather than fixed numbers — a 20k ceiling is
generous on 200k and catastrophic on 32k, and the served window is not known until the
backend reports it. Allowances are shared by water-filling (`_water_fill`): smallest first,
each taking either its whole size or an equal share of what is left, so a small result is
never cut to pay for a large one and the budget the small ones release raises the ceiling for
the rest. Truncation reuses `_truncate_text_to_tokens`, which keeps a head and a tail and is
guaranteed to land under the cap, and the note it appends is counted inside the allowance it
explains — bounding the result must not be the thing that breaks the bound.

This is a **backstop**, deliberately loose, not the main mechanism. The server-side ceilings
remain the first line: they cut knowing the shape of their own payload, where a head-and-tail
cut here leaves a JSON document unparseable. What this catches is what no server ceiling
covers — a third-party MCP server, or one of ours with a path that forgot to bound itself.
It should almost never fire, and it says so in the status line when it does.

---

## tool_execution

### `executor.py`

- **Continuation and orientation hints.** `_build_continuation_hint()` reads the server's
  own payload (`truncated`, `total_lines`, `next_start_line`, `line_cap`), **not** the
  arguments: reads are clamped by a default window and a per-call cap, so the range asked
  for is not the range served, and a caller not told the difference cannot tell "this is the
  file" from "this is its first page". `_build_outline_hint()` adds an `OUTLINE:` symbol map
  for a truncated read of a code file, obtained through a `CODE_NAV` tool once per file per
  query and **without** an execution context — the machine's own call must not clear a
  discovery gate on the model's behalf. The **end** of each span is the load-bearing half:
  with start lines alone the model cannot ask for "the block around line N" and crawls
  toward its end a few lines at a time.
- **Nothing tracks which lines are held.** A line-coverage ledger existed and is gone. It
  duplicated the redundant-success guard in a harsher form, short-circuited it (a read the
  client answered never reached the result-hash counter), depended on a shell parser to know
  which lines a search had printed, and bought only a slid window — for four context fields,
  an mtime stamp, a diff re-indexer and a crediting path per tool. What replaces it is
  stated at the source instead of inferred at the client.
- `_path_stamp()` — the `(mtime_ns, size)` every cache entry carries, so a hit can tell
  "unchanged" from "a `sed -i` moved it under us". The only place a file's identity is
  checked outside the edit tools.

### `bash_effect.py`

What a shell command changed, appended as `BASH_EFFECT`. `capture()` runs before the
dispatch and `observe()` after (the rewind's originals, then `report()`), both on a worker
thread: git and file reads stay off the event loop. The repository after the command is read
once, and the rewind and the report share it. The trigger is `bash_command_is_readonly` being **false**,
never the classified kind. Detection is a git delta, or a bounded scan outside a repo —
never a parse of the command, which is the guess the module exists to avoid. See
[POLICY.md](POLICY.md#what-a-shell-command-changed).

### `validation.py`

- `scratch_roots()` / `is_scratch_path(path)` — the client's view of the scratchpad, one
  definition read by the out-of-workspace gate (scratch never prompts) and by
  `observations/files.py`'s `record_code_edit` (scratch writes never enter `dirty_written_files`).
  Without the second exclusion the scratchpad would trade workspace clutter for ledger
  clutter and spurious validation obligations.
- `auto_validate_written_file()` — the post-write hook. The mandatory check is not here
  (it is `guardrails.verification.builtin_check`, swept at the conclusion gate); what is here are the two
  *completeness* checks with no bash equivalent: the replacement-completeness grep for leftover text after a replace,
  and the cross-file reference check for stale callers after a rename.

### `normalizer.py`, `protocol/tool_result.py`, `tools/display.py`

- `normalizer.py` — `normalize_tool_arguments()` and
  `rewrite_tool_for_context()`, which heals the `read_file` alias to `read_file_lines` and
  fills in the line range a bare read left out, so every read says what it asks for.
- `protocol/tool_result.py` — `normalize_tool_content()`,
  `json_error_payload()`, `parse_tool_payload()`. The path rules
  (`normalize_workspace_path()` and its kin) are `context/paths.py`; a path is inside
  the root as written or with its links resolved, and every file name the user reads
  (review bar, diffs, previews, rewind) is that form, from the agent's `workspace_root`.
- `tools/display.py` — `tool_status_message()` derives a human-readable status from
  the tool *name*, with no per-tool table: a verb is located in a reusable lexicon, rendered
  as a gerund, and the remaining tokens appended. `shorten_display_args()` reduces declared
  path arguments to their **file name** for display, capability-driven off the `path`
  arg-role, with a generic argument-name fallback for the write, edit and delete tools that
  declare no role. A row reading `Editing file: /home/user/projects/solver/.../observations.py`
  buries the one token the user is scanning for; it becomes `Editing file: observations.py`.
  Only **absolute** values are shortened, since a tool that names a workspace file is given
  an absolute path, while a repository path on a remote-fetch tool is already short and its
  leading segments are what identify it: basenamed, the GitHub row said `ci.yml` for a call
  on `.github/workflows/ci.yml`.

  It also strips a url's `user:password@` from the display copy. The label interpolates
  the url verbatim ("Fetching {url}"), and that label is the row's tooltip, the approval
  card's header and a line of the stored transcript — so the credential reached all four.
  The scheme and the query stay: a consent prompt asks about a precise call, and only the
  credential is never part of one. It does not make the credential *confidential* — the
  model wrote it into the call and the call is in the history either way — it removes the
  incidental copy, on screen and in the transcript the user shares.

  **Never applied where the path is the decision.** An out-of-workspace approval asks the
  user to authorise *locations*, so the card carries the paths verbatim and the CLI prints
  each absolute path on its own line. Readability wins in the activity log; precision wins
  in a consent prompt.

  `tool_arg_preview()` finds the call's **salient argument** — the url, the file, the
  verdict, the job id, the queried name — from argument *names* in priority order, with
  `op` last, since an op selects an action and the model's own description already
  carries that half. A url keeps its host and path and sheds its
  userinfo and query on both branches, parsed or not: a row is read over a shoulder and
  then stored. `dedup_row_detail()` drops the preview when the description already says
  it, matched on **word boundaries**: as a substring, a verdict of `pass` would be found in
  "recording the passing run".

  `clip_doing()` is the row's other half: the model's own description of the call, cut to
  its first line and bounded. The 15-word limit is asked of the model and not enforced —
  a sentence cut mid-word reads worse than a long one — and this only stops a model that
  ignores it entirely from pushing the rest of the row off screen.

  The row does not show the name-derived label: it shows the tool's declared
  work family (`kind_for`), that description and that preview; the label remains its
  tooltip, and is
  what approval cards and policy messages are written from. So all of the above is still
  live — just not in the activity row.

---

## Client root

### `agent_core.py`

`MimirAgent`: server lifecycle, mode and settings management, `run()`, `cleanup()`, and the
per-session registry `tool_caps`. Deliberately **not** under `ui/` — it is the engine the
frontends pilot, not a frontend.

- `seed_classification_from_caps()` — called once after all servers connect. Re-seeds the
  approval manager's sensitive / non-batch / fallback sets **in place** from `tool_caps`
  (in-place mutation preserves an alias), then reports connected tools that declared no caps.
- `carry` (`context.carry.CarryContext`) — `apply()` merges prior-query discovery sets into
  each new context, evicting stale reads by mtime; `update()` saves fields back after each
  query. Both iterate the trait-derived carry list.
- `compact_history()` / `compact_messages()` — the model calls MIMIR makes on **its own
  behalf**. Both go through `get_backend()`, whatever the backend. No model call picks a skill
  from the query: the model is given the index and loads a skill itself. Both pass a discarding token callback, because `chat` streams to
  stdout when given none — that default belongs to the CLI answer path, and without a sink a
  compaction summary is printed into the middle of the session. Both degrade quietly when the
  endpoint is down, so an unreachable backend costs a summary, not the turn.

### `protocol/human_pause.py`

Time spent waiting on a person, kept off the tool budgets measured on the same thread.
`human_pause()` is counted rather than nested: two coroutines of one loop may each wait on a
card and finish in either order, and the pause runs from the first entry to the last exit.
`wait_for_person(wait, *args)` runs a blocking wait in a thread, as human time on the
caller's thread, with the caller's context; the question callback (`server_manager`) and the
asking gates (`policy/asking.py`) go through it.

A front-end says whether its person answers from another thread (`HumanIO.answers_off_loop`).
The WebSocket card and the sub-agent relay do: while a card is up, the agent's loop goes on
with the step's other calls and the run watchers. The terminal does not: its prompt owns the
screen, and a call finishing meanwhile would print over it, so it is asked in place.

---

## ui

Two independent frontends that share nothing.

### `ui/cli/`

`main.py` builds the agent, connects servers, runs the session, cleans up; `main_sync()`
wraps it for the `mimir` console script. `chat_session.py` is the async REPL — nothing is
probed or scanned at startup, so it is ready as soon as the servers connect. It writes its
turns into a `Conversation` (in memory) by the same commit as the socket, and trims to the
budget `context_budget_for` gives the model. It also splits the ledger block off the answer
for a one-line summary, expanded on `/ledger`, while the block stays in history for the
model. `chat_commands.py` is the terminal's side of the [slash commands](#slash-commands):
its `CliHost`, `/compact` and `/ledger`, and the text rendering. `notices.py` words the
notices (`protocol/notices.py`: the facts, an id and its fields) in the terminal's
sentences; `chat_session.print_event` prints them, and any other engine event as its JSON
line.

### `ui/ws/`

The WebSocket / VS Code bridge. The message protocol and the React frontend are documented
in [`EXTENSION_DETAILED.md`](EXTENSION_DETAILED.md).

| Module | Holds |
|---|---|
| `server/main.py` | the entry point: the command line, `--cwd`, then `serving` |
| `server/serving.py` | `serve`: model resolution, bind, the shutdown path |
| `process/registry.py`, `process/detach.py` | this process as others see it: the registry of live servers other windows find it by; detaching from the terminal. Apart from `server/`, which builds the pool and the connections, since both of those read it |
| `connection/connection.py` | `Connection`, one connection: the handshake, the dispatch, the replay. Its handler groups in `connection/handlers/` — `conversations`, `turns`, `cards`, `detach`, `panel`, `rewind` — share its `ViewState`, `Sender` and `Screen` |
| `connection/router.py` | `EventRouter`: the connection's share of the stream, sent to its client, one handler per event type |
| `connection/commands.py`, `connection/panel_actions.py` | the socket's side of the slash commands (`WsCommandHost`, `/cancel`, `/diag`); the calls the panel may run |
| `pool/bus.py` | the pump: drains every worker, journals, hands answers and finished runs to the pool, fans out to subscriptions |
| `pool/pool.py` | `AgentPool`: one worker per conversation, built on demand, queued past the cap; owns the `Conversations` |
| `pool/lifecycle.py`, `pool/writer.py`, `pool/settings_record.py` | when an idle worker or the whole server goes; every write of a conversation (`commit_turn`, `submit_turn`, `save_conversation`); the settings replayed onto later workers |
| `pool/wakes.py` | `WakeRouter`: finished runs, bulletins, and unread steering, each to a turn of its conversation |
| `worker/worker.py` | `AgentWorker`: the agent's thread and loop, the query loop; `NoAgentWorker`, the worker of a conversation before its first query |
| `worker/outbox.py`, `worker/backend_wait.py`, `worker/review.py`, `worker/panel.py`, `worker/usage.py` | the outbox that wakes the pump; the wait for the backend; the review bar and checklist; the panel sections and resources; the context overhead and compaction |
| `worker/human.py` | `HumanBridge`: the worker's `HumanIO` — cards, answers, expiry, deferral |
| `worker/jobs.py` | `JobWatcher` (a `RunWatcher`): a conversation's detached runs and check-ins, delivered to the pool; their progress; the re-arming after a restart; `withdraw`, which stops a run without waking anyone (a rewind) |
| `worker/file_preview.py`, `runtime.py` | the diff a write would make; what the parts share (stdout router, todo file, context budget) |

What belongs here are the invariants that are not obvious from the protocol:

**Three lists, three audiences.** `display_messages` is the chat: never trimmed, never
compacted, and sent back in full on load — the person reading always sees the whole
conversation. `llm_history_full` is the record: raw turns only, carrying **no** summary, so
it stays the one account nothing was inferred from. `llm_history` is the model's window, and
the only one a compaction touches.

**What a resume restores** follows from that split. A window that already carries a
compaction summary *is* the conversation — the handoff note stands in for everything cut, at
a fraction of the tokens — so that is what the model resumes on. Absent a summary, the
window is only the tail a front-trim left, and the record is then the faithful resume.
Reloading the record over a compacted window is what handed the model a context that was
full before the user had typed.

**A resume is budgeted as the session it was.** The window is sized from the context mode,
which only the agent can answer for — and a resumed conversation has no agent until its
first query. So the mode is saved with the session (`context_mode`) and is what
`ctx_budget` assumes until an agent answers for itself; the pre-query budget check runs
*after* `_ensure_worker`, never before. Read too early, it answered compact for a full-mode
session, called a 60k window an overflow, and compacted and trimmed to fit 32k.

**Progress is pushed, never recorded.** A tool call that blocks the turn cannot report
on itself, so the router reads the blocking run's channel once a second while that turn
is live (`EventRouter._push_run_progress`, reading `shared/run_channel.py`) and pushes a
`tool_progress` for the row; once the run is detached, the watcher's own status poll
sends `job_progress` instead. Neither reaches `transcript` or any of the three lists
above: they describe a moment, and a watcher ticking for an hour would otherwise fill
the record with "still building". How a run actually ended is `job_complete`'s job.

**A divert names a row, not a tool.** `divert_to_background` carries the call id; the
session resolves it through `live_rows` (call id → tool name, kept only for rows the
registry marked divertible) and writes the request to that tool's channel. The webview
therefore never learns a tool name, and one tool's request cannot reach another's run.

**Compaction never blocks the event loop.** Summarising is an LLM call, so the session
schedules it on the worker and awaits the future. It keeps the opening user message and the
last two exchanges, replaces the middle with one summary, and re-runs the tool-pair
reconciliation because that slice can strand a tool call. Front-trimming the oldest turns is
the **fallback** — taken when the middle is too short to be worth a call, when summarisation
fails, or when the summary still does not fit.

**A background-job wake belongs to the session that launched it.** A two-hour build outlives
the conversation on screen, so the job records its session at launch and the completion event
carries it back. The pool's `WakeRouter` hands it to that conversation — steered into its
running turn, or as a turn of its own — whichever conversation is on screen, and whether or
not any window is open.

**A wake carries the record, not a paraphrase of it.** The client does not know what a job
does, so it hands over what the server wrote rather than interpreting it. What it chooses is
the shape: `compact_summary` renders one field per line under the server's own names, clips
each value on its own, and leaves out the fields the wake's head line already said
(`job_key`, `kind`, `state`). Per-value clipping is what keeps a long echo from spending the
budget — a sub-agent's record opens with the task the caller wrote itself, and as one line of
JSON those 2000 characters went on repeating the question while the answer was cut off whole.
Lines rather than JSON because a wake is read by a person as well as a model. When something
did have to be cut, the wake names the op that reads the whole of it, taken off the job's own
`summary_op`.

**A connection that drops does not end the turn.** An agent outlives the connections that
read it, so a socket that dies mid-run leaves a turn working with nobody reading it. The next
connection therefore only drains the event queue when the agent is **idle**: what is queued
under a busy one is that turn's own output, not debris. A turn parked on a person records the
card it is waiting on, which the next connection puts back — without that, an approval has no
timeout by design and no card left to end it, so every later query of that conversation
queued behind a wait nobody could answer and it read as hung.
The agent it runs on is resolved through the **pool, by that session** — never off
`self.worker`, which answers for the conversation being read. Aimed there, a wake either runs
behind another conversation's work with `is_busy` wrong about both, or reaches the detached
stand-in, whose queue no loop reads and whose own docstring says so.

**A wake is only off the pending map once a turn holds it.** The flush takes the wakes before
it can know whether it will succeed, and every way it fails — a session deleted under it, a
store that will not write, an agent released out from under it — is a finished run reported
to nobody. So each of those puts them back, `told` preserved, for the next flush to carry.

**A run that says nothing for an hour is a run going wrong unseen.** Check-ins break the
silence on a ramp — 30s, 2min, 10min, 30min from the first launch (`_CHECKIN_SCHEDULE`) —
and hourly from there (`_CHECKIN_INTERVAL`) for as long as the run lasts. The ramp widens
the way the watcher's own backoff does, and for the same reason: so does the cost of having
been wrong for that long. The hourly tail is the floor under it, because a schedule with a
last point goes quiet exactly where the stakes are highest — an overnight run is the one
with most to lose from four more unreported hours. Nothing but the run ending stops the
cycle. One cycle per conversation, not per job: a worker *is* a conversation, so jobs
launched in one step share a schedule and report together. It costs no status traffic —
each bulletin is built from `_Watch.status`, written by the poll the watcher is running
anyway.

**A check-in says only what is new.** A scheduled point whose bulletin matches the last
one sent, clock and log excepted (`_checkin_fingerprint`, ignoring `_CHECKIN_VOLATILE`), is
skipped. And the schedule is not the only trigger: the status ops of running bash and
Slurm jobs carry `log_tail`, the run's last five lines, which the watcher scans on each
poll (`jobs.poll.log_alerts`) for a non-finite value, an overflow, a traceback, a fatal
signal or running out of memory. A category not yet seen on that job triggers a check-in
at once; each is reported once per job.

Because that tail never runs out, a cycle can be asleep for an hour after its last job
ended, so **a registration that starts a wave replaces the cycle rather than joining it** —
otherwise a job launched into that gap would inherit the remainder of a schedule describing
nothing and wait out the hour for its first bulletin. Starting a wave means being the
conversation's only live run. The cycle clears its own slot on the way out only if the slot
still holds *it*: cancellation lands after the replacement is installed, and an
unconditional clear would erase the live cycle and let the next launch start a second one
beside it.

**A check-in never interrupts.** A wake carries a result the running turn needs; a bulletin
carries "nothing to report", and steering that in makes the agent answer about the job
instead of the question it was asked — while the silence it exists to break is not there at
all with the user watching it work. So an owner that is busy, or parked on a card a person
has to answer, gets nothing then: the bulletin waits in `Conversation.held_checkin`, one slot
per conversation so the next one replaces it, and goes out after the answer lands, its runs
read again from the watcher (`checkin_jobs`) rather than as they stood when it was held: the
turn that held it may have launched a run since, which the held text left out. It is dropped
rather than delivered if no run is left — their wakes say more — or if a wake of that
conversation is itself pending.

**And a check-in leaves no bubble.** A wake's notice is transcript — a run ended, and the
reader wants that where it happened. A bulletin is plumbing: the client is sent the
`job_checkin` event and renders the news that runs are still there, while the text the
session layer builds is the instruction asking the model for its one line. Stored as a
display message it was replayed on every reload, one full block per wake the conversation
had ever had, each above the answer it had produced. So only a wake writes one, and
`text_count` — the guard that keeps a freshly opened webview from blanking a stored
history — ignores the notices this layer wrote itself. It counted them, and since the
webview never received one, every transcript the client sent afterwards looked short by one
and was refused: the stored chat froze at the first notice and came back without a tool row,
a diff card or a reasoning panel from that point on.

**Asking where a run is at is what puts a watcher back on it.** A watcher lives on the agent
that made it and dies with it, which a window reload is enough to cause; the run carries on
in its own session directory, indifferent. Nothing re-arms at load — that would poll jobs
nobody is thinking about any more, in every conversation opened. Instead the status ops
answer with the handle as well as the state (`background_jobs`, plural, *these are still
going* — as against `background_job`, *this call launched it*, which makes the row a run and,
with no watcher, something to wait out in-turn), and `maybe_rewatch_background_jobs` picks
them up. It reads the payload's shape and no capability: `BACKGROUNDABLE` says a tool
*launches* a detached run, and hanging it on a reader to make a key legible would say
something untrue about the reader. What is checked instead is that each descriptor names an
op to poll and a job to poll it for — the whole trust boundary, and enough of one, since what
registration buys is a read-only poll of a named tool. Loading a conversation whose jobs
nothing is watching says so in one line, and leaves the asking to the person.

**A watcher's own tool calls have a deadline, because nothing beneath them does.**
`session.call_tool` takes no timeout and the MCP sessions are built without a read timeout, so
a status op that stops answering — a wedged server, a scheduler that hangs, a queue command
that never returns — blocks the watcher for ever. That is the one failure that genuinely loses
a run, and the quietest: the job stays in `watches`, so the agent is never released and never
woken, and the bulletins keep repeating a status frozen at the moment it stopped. A watcher
that *dies* at least says so. `poll.STATUS_CALL_TIMEOUT` (60s) is the line between "slow" and
"never", not a budget to work inside; a tick that crosses it counts as unreadable, which is a
case the loop already had, so `UNREADABLE_POLL_LIMIT` of them in a row end the run as
`unknown` with the reason — an honest "I lost track of it" in minutes instead of silence. The
summary call is under the same deadline, and there it matters more: the run is already over, so
a summary op that never answers withholds the wake itself, and better a wake with nothing in
it than no wake.

**A connection that drops does not end the turn, nor its record.** An agent outlives the
connections that read it, so a socket that dies mid-run leaves a turn working with nobody
watching, and that work is still drained, journaled and written back.

The WebSocket is not the bus. `EventBus` (`pool/bus.py`), owned by the pool and
started by `serve()`, is the one pump for the process: it drains every worker through
`drain()` — already the single choke point for everything the engine emits — writes each
event to that session's `transcript.jsonl` under a monotonic `seq`, hands each answer and
each finished run to the pool, and only then fans the event out to however many
subscriptions are attached, zero included. It is woken by every event a worker puts on its
outbox (`call_soon_threadsafe`), and otherwise ticks once a second for housekeeping.

```
worker.out_q ──(pump)──► seq ──► transcript.jsonl      (durable, authoritative)
                           │
                           ├──► the pool               (the conversation; a run's wake)
                           └──► 0..N subscriber queues ──► sockets
```

Three things follow. `out_q` is bounded by a pump tick rather than by how long the user was
away. The journal being authoritative means a subscription may *drop*: its queue is bounded,
overflow is reported as a gap, and the client closes that gap by replaying from its
watermark — the same path as a fresh attach, not a special case. And `seq` is assigned by
the pump and by nobody else, which is what makes it a watermark a reconnect can resume from;
anything else appending to a session's journal goes through `record_client_event` (a query,
a steer, a compaction record, a job wake).

Nothing is discarded on connect. The one thing not *recorded* is a
streamed delta (`token`, `thinking`, and the rest of `_SKIPPED_TYPES`): hundreds per turn, so
a replayed turn shows aggregates rather than keystrokes — which is what makes replay
affordable. A `stream_reset` goes with them: it takes deltas back, and the aggregates a
replay carries were already recorded without them (the worker drops the failed attempt's
text from its buffer before it is flushed).

**That left a real hole, reported from a real absence**: the tool calls came back and the
prose did not. Correct for the deltas, but the consequence was that everything the agent said
*between* its tools was gone, and that is most of what makes a turn legible — only the rows
and the final answer survived. So each streamed prose block is aggregated into one
`assistant_text` event as it closes, flushed at every boundary so the record interleaves what
was said with what was called, in order. It is **replay-only**: a connected client has already
had every delta, and sending the aggregate as well would print the paragraph twice, so the
pump journals it and does not fan it out. A replay feeds it to the webview's reducer as a
`token`, which is what makes a turn read back after an absence lay out the way it would have
been watched — the same draft-and-boundary logic decides where the block sits relative to the
cards that followed. `card_answered` is replay-only too: what the person answered to a card
(an approval's `choice`, a question's or a plan's `answers`), with the card's `id`, so the
transcript says what was decided and not only that the tool ran. Reasoning is still not kept: it is the one thing a replay deliberately
sacrifices, and the one the aggregate is not worth paying for.

**Who writes a finished turn down: the pool, always.** There is one copy of a conversation
(`session.conversation`): the pump hands every `answer` to `AgentPool.commit_turn` before any socket sees it,
attached or not, and `Conversation.commit_answer` writes it. A connection renders what is
already written; what the pool did travels to it in the event's extras (`_committed`: the
title, the interaction now awaited, the steering given a turn).

Two of the commit's inputs ride on the answer itself: the boundary (how long the history
was when the turn was submitted, recorded by the worker as it takes the turn off its queue)
and `context_mode` (of the agent that ran *this* turn — read off whichever worker is on
screen it was the wrong agent whenever the turn belonged elsewhere). The revision on the
session file stays as a belt: `save_session` refuses a save whose base is behind what is
on disk, raising `StaleSessionWrite` rather than overwriting newer history with older.

**Who starts the turn a wake asks for: the pool's `WakeRouter`, always.** A watcher outlives
every connection — a task on a worker's loop, and `releasable` refuses to free a worker that
holds one — so a detached run reports in whether or not a panel is open. The pump hands each
`job_complete` and `job_checkin` to `WakeRouter.consume` inside the tick that drained it,
before any socket sees it: the router writes the 🔔 the user finds on their return,
journals a `job_wake`, and starts a turn of the conversation that launched the run on that
conversation's own agent — then settles the run. A busy or parked conversation gets the
wake steered into its running turn instead, kept pending until the loop says it read it
(`steer_injected`); a bulletin is held rather than steered, because "nothing to report"
must not make the agent answer about the job instead of the work. Two make no turn at all:
a bulletin whose runs are all still queued (`nothing_to_judge`), and the end of a run the
agent stopped with its own `cancel_op` (`stops_a_watched_run` marks the watch, the event
carries `stopped`, `stopped_as_asked` settles it), whose stop already answered it. Whether a turn started
travels to the sockets in the extras (`_started`), which is what lets the chat mark itself
busy for a turn nobody pressed send for.

**Writing the answer down is only half of what a turn landing means.** The other half is
carrying on — the difference between a chain of steps that runs overnight and one that
stops at its first link. `WakeRouter.after_turn`, on every answer: the user's own steering
the loop never read gets a turn of its own (its live copies move to the end of the history,
by identity); the runs that finished meanwhile go out together, as one turn; and only if
neither started a turn, the bulletin it held back — dropped if its runs have since
finished. What the loop left unread is on the answer (`_unconsumed_steer`, the worker's own
record); a run steered in and not named there was read, and is settled.

The subscription is still released on every way a view ends (everything in `Connection.run`
from the subscription onward is under one `finally`): it is what tells the pool a client is
attached, which keeps a parked card waiting rather than set aside.

**And an agent is never released while anything of its is unresolved**, which is what makes a
wake for a closed agent impossible rather than merely handled. Idleness is counted from the
last time the pool was asked for the worker, so a conversation waiting on an overnight run has
been "idle" for hours throughout — the clock never protects it, and `releasable()` is the whole
of what does. Its clauses are the list of what *unresolved* means: on screen, a turn running or
queued, a job watched, a card up, a deferral owed, a wake owed, output undrained. The last two
close the window a watcher opens by dropping its job the instant
it reports it finished — the one moment at which the agent is needed most. Every emitter of a
durable event runs on a worker's own loop, so with those clauses a wake cannot arrive for a
conversation whose agent is closed; the router logs that case rather than rebuilding
anything, keeps the wake for the conversation's next turn, and leaves the run unsettled on
disk.

An owed wake also holds the process open. `idle_report` counts a finished run whose wake
nothing has taken in alongside one still going — the same debt one step later — so the server
cannot shut down owing a turn it never started. Only for sessions past their baseline: an
unbaselined one holds every run it ever finished with no marker on any of them, and reading
that as debt would leave a workspace permanently un-stoppable.

**Coming back is a window opening onto a run that never stopped**, and three things follow
from reading it that way. **Attaching is the take-back.** The claim was asked for by a user who
was leaving, and they are back, so `_restore_detached_autonomy` drops every claim on arrival
and tells the panel the server is attached — which is what makes closing the window end the run
again, through the sweep that stops a server no conversation asks to keep. A claim nothing
dropped on arrival made the process immortal: the window that attached held no child to kill,
so the deliberate departures ended nothing and the server was found again on the next connect,
having been promised dead. Leaving it running a second time is a decision, made with the same
button that made it the first time.

The conversation returns under the level it was left running on — the registry entry carries it,
read before the claim goes, and it is both applied and recorded pool-wide, because a worker
rebuilt during the absence would otherwise come up on the default and park at its next
sensitive call, silently dropping a run from `auto` to `manual` with nothing said. And a turn
still in flight keeps going: `session_loaded.turn_running` is what brings the chat back busy,
with a stop button that stops something, and — not cosmetically — knowing a turn is open so
the answer that ends it hands the finished transcript back.

Scoped to the run and not past it: the level is read from the registry entry, which a clean
stop clears and whose liveness is checked. That is what keeps this from becoming the thing the
approval mode is deliberately never persisted for — a mode that suppresses prompts inherited
by a later session that never asked for it.

**Coming back: replay, then live, by watermark.** The journal's `seq` is the watermark —
monotonic per session, resumed from disk, gap-free by construction — so nothing else needed
inventing. What a client has rendered is the client's own statement, because the rich
transcript is assembled in the webview and exists nowhere else: `transcript` carries
`through_seq` beside the messages, and it is stored on the session as `rendered_seq` rather
than kept per connection, so a fresh window or another machine can resume too. It only ever
moves forward, for the same reason the transcript itself is only ever taken when it is not
shorter than what we hold. The transcript is sent whole once per `epoch`, then as deltas
(`order` of every id, `changed` messages since `base_rev`); a delta on a revision the
server does not hold is answered with `transcript_resync`, and the webview sends it whole.

The no-duplicate / no-gap argument is an **ordering**, and `run()` is where it lives:

1. subscribe — *before* the handshake. From that instant nothing the agents produce can be
   missed; it accumulates behind the subscription while the rest of the setup runs.
2. greet, list the sessions, load the newest.
3. read the journal from the watermark and send it as `replay` frames, a few hundred events
   each: the frame cap is 32 MiB, which a long detached run's transcript can exceed whole,
   and chunking also lets the webview draw the first frame while the rest arrive. A cap on
   the total keeps the *end* of the run and says `truncated`.
4. **only then** raise the subscription's gate to where the replay ended. Events produced
   while step 3 was running are in both the file tail and the queue; the gate discards the
   copies at or below it, so the overlap collapses to exactly one. A gate raised before the
   frames were sent would have discarded those same events instead — which is why the order
   is not an implementation detail. A socket that dies mid-replay leaves the gate alone, so
   what it did not receive is still live.
5. resend the parked cards, last, so they land under a chat already on screen. A card is
   state, not a journal line — which is why `_resend_parked_prompt` exists beside the replay
   rather than being replaced by it.

A `replay` frame is a bundle of ordinary events and goes through the webview's ordinary
handler, which is what rebuilds the tool rows, diff cards and reasoning panels for a stretch
the window was not there for — one reducer for what happened live and what happened while
nobody was looking.

**One gate per conversation, because `seq` is counted per conversation.** Each chat has its
own journal and its own writer, so a number from one says nothing about another: a single
gate on the subscription, raised to the position of whichever chat the connection opened on,
discards every event of every chat whose journal is shorter — which on a socket that opens on
a long conversation is every new one, since its own `seq` starts again at 1. The symptom is
specific and worth recognising: the tool rows never appear **live** and all of them appear on
the next reconnect. A replay frame is written straight to the socket and passes no gate, while
the live copies were stamped and dropped — so the journal is complete, the chat is not, and
nothing about the connection looks wrong. The subscription therefore keeps a watermark per
session id, and `wants()` compares an event against its own conversation's.

**The gate is clamped to what the journal actually holds, and that is not a nicety.** The
watermark arrives from the client and is stored, so it can outlive the journal it counted — a
session whose log was removed, or a number inherited from another conversation. A claim to
have rendered more than exists cannot be true, and honouring it sets the gate above every
event that session will ever produce. The clamp is read against that conversation's own
journal, which is what makes it sufficient. What that looks like is worth knowing, because it is
not a dead connection: `token` and `thinking` are never journaled, so they carry no seq and
bypass the gate entirely, while everything stamped is filtered. The chat streams the answer's
opening text, reasons for ever, and shows no tool call, no diff and no answer. A filtered
event is counted and logged for the same reason — the failure is otherwise invisible from
outside.

**Re-making the promise to report a run, without being asked.** A background run survives
anything: its own process session, a trap that writes the exit code, a descriptor in its own
directory. The *watcher* does not — it is an `asyncio.Task` on a worker's loop, which
`shutdown()` cancels. The run carries on indifferent; only the promise is lost. That was
already recoverable through a status tool returning `background_jobs`, but it needed a turn
in which somebody asked where the job had got to.

`session/jobs_on_disk.py` removes the asking. It reads the descriptors directly — `meta.json`, the
`exit_code` the trap wrote, and the pid liveness contract — and sorts what it finds into two
piles. A run still going needs a watcher, which is put back when that session's worker is
built (on the loop, not in the constructor's executor: a task created off a running loop
polls nothing). A run that *ended* while nothing was listening needs its wake, and that is
handed to the pool's `WakeRouter` — deliberately the same routing, wake text and coalescing a
watcher's report goes through, so a run reported late is indistinguishable from one reported
on time. A conversation with no agent yet keeps the wake pending rather than losing it.

Two places look for the ended pile — a connection arriving (`report_ended_jobs`) and a
worker being built (`rearm_detached_jobs`) — through one scan (`needing_attention`, which
gives a first-scanned session its baseline) and one event (`ended_event`), the same
`job_complete` a live watcher builds (`query_engine.jobs.wakes.job_complete`). A marker file
in the run's own directory records what has been settled, outliving whichever process
settled it: a run delivered twice is a conversation woken twice for one build. Whether a run
on disk is still going is one rule too (`DetachedJob.live`), which also decides whether
deleting a conversation has to ask.

The files and words are the servers' own (`shared/jobs.py`, see
SERVERS_DETAILED.md): a run killed by a signal reads `unknown` on disk as the bash server
says, and a re-armed run keeps its kind and its summary op.

**A sub-agent's runs are in here too.** A child's session is stored under its parent's
(`<parent>/subagents/<child>`), so the scan walks that one named level as well — never
deeper, because a child cannot delegate and arbitrary depth would make the scan's cost a
property of someone's directory tree. The child is a session of its own for everything the
scan records: its own baseline, its own markers, in its own directory. What it is *not* is
the conversation to wake, since nothing can load a sub-session as one — `DetachedJob.
owner_session` is the parent, and that is what the wake is routed to. Whose run it is and
who gets woken are two different answers.

The descriptor carries the run's directory, in its ops' arguments too, for the same reason: a
job key alone resolves against the *reading* session, and a child's run does not live there. Resolved against the
wrong session it reads as "no such job", which the job layer spells `unknown` — a terminal
state — so a parent would announce a healthy build as lost on its first poll. `bash_job`
takes that directory and admits it when it is inside the reading session's own state
directory, which grants exactly this session's runs and its children's.

**Some runs name their own watcher.** A bench trial that runs on a scheduler's nodes is a
job of this workspace and that server's state machine both, so it is filed among the Slurm descriptors
— otherwise every reader asking "is anything watching this id" says no, and the remedy they
offer puts a second watcher on it. But the watcher put back here has to be *its* watcher:
re-armed with the stock `cluster_job_status` poll instead, the run would be held twice under
two different keys, which no dedup catches, and one result would wake the conversation
twice. So a descriptor may carry `watcher.json`, the owning server's own `background_job`,
and the scan re-arms that under that key. Liveness still comes from the Slurm record beside
it: the owner says *who* polls, never *whether it is over*. The marker follows the same
resolution, so the live watcher settling its own completion and a late scan finding the same
run write to one directory — spelled apart, a run reported while the window was open is
announced again when it comes back.

**A Slurm submission has to be told it is over.** Its state lives in the controller, not in
a pid here, so inspection cannot conclude anything: what the directory holds is a job id, and
an id never stops existing. Read on its own that is "there is a job, ask Slurm" for ever —
which is how a workspace that had submitted one job ended up with a server that could never be
idle, since the same scan answers "does this workspace still have work running". So
`cluster_job_status` writes the state into the submission's own directory the first time Slurm
has let the job go, and that record is this path's equivalent of the exit-code trap: the first
observation stands, because sacct's retention window expires and a later poll of the same job
reads `unknown`. `unknown` is recorded too — the scheduler forgetting a job is an ending, and
the one thing that must not be written is nothing at all. A submission nothing will ever
settle — no conversation left to poll it, or a machine whose Slurm tools have gone — ages out
of the live pile after `MIMIR_SLURM_STALE_AFTER` (a week), deliberately far longer than any
wall-time: while a server is up its watcher settles a finished job within one poll, so the
horizon only ever bites a job nothing is watching, and erring short would stop a server that
still owes a conversation its wake.

**The marker records delivery, not emission.** It is written where the wake enters a turn —
`mark_wakes_reported`, called by whichever consumer submitted it — and never where the event
is queued. A `job_complete` put on the bus with nothing ready to read it is a wake still
owed; settling it at that moment makes the only record of the debt say it was already paid,
and the run is then filtered out of every later scan. That is a conversation waiting for ever
on a job that finished hours ago, which is precisely the failure this path exists to fix. So
an announcement repeats until a consumer has taken the wake in, and the consumers dedup
instead: a run whose marker is already on disk is dropped (`jobs_on_disk.wake_reported`), and a
job already pending for a conversation is not added twice. Checking pending wakes alone
would miss a second announcement arriving after the first was delivered, and several
emitters — the reconnect scan, the worker-build scan, the watcher — announce one run. A steered wake
is settled when the loop confirms it was read (`steer_injected`): `WakeRouter.steered`
marks what it drops, since with the run no longer held by a watcher that marker is the only
guard against every later scan announcing it again. A sub-agent's run is marked and looked
for under the session the run lives in (`run_session` on the event), not the parent it
wakes. The marker is best-effort, because a duplicate wake is a nuisance and a missing one
is the bug.

**The first look at a session establishes a baseline rather than claiming a backlog.** A
detached job's directory is never swept, however old, so an existing workspace has every
build it ever ran sitting there unmarked. Read as wakes owed, that is a conversation woken for
a two-month-old build on the first attach, and unlike a missed wake it is unbounded. So a session with no
`.wake_baseline` has its finished history marked and nothing emitted; from then on a run that
ends is genuinely one nothing has spoken for. A run still *going* is re-armed either way: the
baseline is about what has ended. Slurm
jobs are never declared finished by inspection: their state is in the controller, not in a pid
here, so they come back as live and the watcher's first poll settles it.

The liveness check is `shared/processes.is_running`, the one the servers record against:
a pid is alive only if it exists, its start time matches the one recorded, and it is not a
zombie. The run channel's announcement is checked the same way.

**Being findable at all.** A spawned server's port is learned by regexing its stdout, which
works exactly as long as the extension host is the parent holding that pipe. One meant to
outlive that window has to leave its address on disk, so `process/registry.py` writes
`<STATE_DIR>/server.json` once the socket is actually bound — with `--port 0` the argument
was a placeholder and only the bound socket knows the answer. The choice of directory *is*
"one server per workspace": `STATE_DIR` is already `<state home>/<basename>-<sha1(realpath)[:8]>`,
so two checkouts sharing a basename do not collide and two windows on one workspace resolve
to the same file.

**One server per workspace is enforced, not assumed**, and this is the piece that matters
most. Two servers sharing a workspace share its sessions directory: both append to the same
`transcript.jsonl` and both derive `seq` from it, so the numbering collides, the watermark
built on it stops meaning anything, and a client attached to one sees nothing of the turn
running in the other. What that looks like from a chat window is a conversation whose tools
run and never appear — until a reconnect happens to land on the other server and replays
them. It was diagnosed from `/diag` reporting a running pump that had moved zero events, no
worker in the pool, and a journal already at seq 55.

So `serve()` takes an exclusive lock on `<STATE_DIR>/server.lock` **before binding**
(`shared/locks.py`), and a loser does not serve. A `flock`, because the kernel releases it
however the process dies — a crashed server must not keep a workspace locked. Where the
filesystem refuses `flock` (NFS without its lock daemon, Lustre without `-o flock`), the lock
is a directory made beside the file, naming its holder's host and pid, and a holder of this
host whose process is gone has left it. A loser that finds a live entry prints
`Listening on <the winner's url>` on the line the extension parses, so a caller that meant to
spawn connects to the server that already serves this workspace instead of adding a second;
a loser that finds no address refuses outright rather than serving unlocked, which is the
state that corrupts the journal. The extension asks the same question before spawning —
auto-connect already did, and the Connect button did not, which is how the second server came
to exist.

Liveness is three questions, and the third is the one the other two cannot answer: the pid
exists; its start time matches what was recorded, because a recycled pid wears the same
number; and the server at the port answers `GET /alive` with that pid, because a process can
be alive with its listener already gone, and another process can hold the port since. The
answer is plain HTTP, given before any WebSocket handshake, so a probe is a complete request
and the server logs nothing for it. A server from before `/alive` refuses the plain request
with 426, which both ends take as alive. The first two come from `session/jobs_on_disk`, which holds that contract for
detached runs. The entry is advisory throughout — a stale one costs a connection attempt that
fails and is then replaced, whereas trusting it is how a window ends up waiting on an address
nothing is listening at. It is removed on a clean shutdown and deliberately left behind by a
crash, since a reader checks liveness rather than the file's existence; `clear()` refuses to
delete a stranger's entry, because that would make a perfectly good server undiscoverable.

**Who may connect.** The server runs commands as its user, and a loopback port is open to
every other user of a login node and to any page a browser shows. So every handshake must
carry `Authorization: Bearer <token>`, a header a browser cannot put on a WebSocket; anything
else gets 401 before the handshake, and only `/alive` answers without it. The token is
generated at start (or comes from `MIMIR_WS_TOKEN`, then removed from the environment so the
tools do not inherit it) and is published in `<STATE_DIR>/server.json`, which `write_json` leaves `0600`.
It is never on a command line or in a log. A non-loopback bind prints a warning: `ws://` is
not encrypted, and an SSH tunnel is the way to reach a server on another host.

The extension reads the same file through `src/serverRegistry.ts`, and `workspaceId` there
must stay byte-identical to `state_paths.workspace_id` — disagree and each end looks in a
different file while both conclude there is no server. `serverRegistry.test.ts` pins it
against captured fixtures rather than recomputing the formula, which would pass even if both
ends changed together in the same wrong way. With a live entry the extension takes the attach
path `mimir.wsUrl` has always taken: nothing is started, `serverProcess` stays undefined, and
the server is never torn down — it is not this window's to kill, which is the right
relationship with one that was deliberately left running.

**Going on without the window.** Detaching is something the server does to *itself*, on a
`detach` message, and the spawn is never touched — which is what lets the decision be made
when the user is leaving rather than when they connected. At connect time there is nothing to
decide about; the question is whether anything is worth leaving running, and that is only
answerable once something is.

Two halves, and they are not equal. **The pipe is the real killer**: when the extension host
dies its end closes, and the next write here takes a SIGPIPE — a server that survives the
window only to die the first time it logs something has not survived. So `detach.py` re-points
fds 1 and 2 at `<STATE_DIR>/logs/server-<pid>.log` with `os.dup2`, and Python's `sys.stdout`
follows, because the file object writes through the descriptor rather than around it. That is
also what makes a detached server's output readable afterwards instead of lost. **Leaving the
process group is insurance**: `os.setsid()` succeeds only for a process that is not already a
group leader, and a child of `cp.spawn()` without `detached: true` inherits its parent's
group, so it is not one — but the extension host has no controlling terminal, so no group-wide
SIGHUP is coming either way. A declined `setsid` is logged and stepped over; it must never
cancel a detachment whose essential half already succeeded. Nothing here can be undone: a
detached server has no pipe to go back to.

**Detaching does not disconnect**, and that is the point of the shape: the socket stays
open, the turn goes on in front of the user, and what changed is who owns the process.
Which makes it revocable — `enabled: false` clears the claim of the conversations it
names, or of all of them, and a server nothing claims any more is mortal again. The process-level work is not undone and does not need to be: fds pointing
at a log file are harmless either way, and what makes a server survive a window closing
is that nobody kills it. The claim travels in the reply as an explicit flag rather than
being implied by the message's arrival, so the two directions cannot be confused.

The autonomy level rides on the message and is applied through the same seam `/approvals`
uses, so a turn already in flight picks it up at its next gate. Naming conversations sets only
those; naming none means all of them and also records the level pool-wide — the only form that
outlives a worker being rebuilt, since the pool records UI settings per pool rather than per
session. The registry entry is updated rather than rewritten: the address was settled at bind
time and has not changed, so only the claim and the log path are added.

**A claim is a conversation's request, not an agent's.** Built from the live workers, the
set came out empty for the one case that matters most: an agent is created on a
conversation's first query and released after ten minutes of idleness, and a conversation
whose work is a job the scan cannot see has nothing holding its agent — so it is asleep at
exactly the moment the user leaves. An empty claim is written as `detached: false`, so
`_nobody_asked_to_keep_it` stopped the process thirty seconds later, having just been asked
to keep it going. The set is now the conversations *named* (a level still needs an agent to
be applied to, which is a separate thing), and naming none claims the conversation on screen
as well — a window detached before its first query had no worker to enumerate and claimed
nothing at all. An id the store does not know is still refused: a claim nothing can come back
to take off would hold the process open for ever.

**The claim is per conversation; survival is per process, and it cannot be otherwise.** The
entry holds `detached_sessions: {session id: autonomy}`, so each conversation is left under
its own level and taking one back leaves the others running — one flag for the workspace both
restored a conversation left at `auto` under another's `auto_all`, and made a second
conversation's run mortal the moment the first was taken back. What stays indivisible is the
*process*: one server per workspace by construction (one journal, one `seq` writer per
conversation, one `flock`), `dup2` on fds 1 and 2 belongs to the process rather than to a
conversation, and each agent's ~19 MCP servers are its children. So the process lives for as
long as any conversation claims it, and `detached` is kept beside the map as "anybody at
all" — which is what the extension reads to decide whether to skip the kill, a decision about
the process that stays right.

The extension reads `detached` in the host, not the webview, because it is the host that does
the killing. `LocalServer` (`src/localServer.ts`) holds the three answers to who owns the
process: the child it spawned, the pid it attached to, and the detached flag. Its one path
that does the killing, `endUnlessKeptRunning()`, reached from `deactivate()`, a connect
releasing the previous server and the `disconnect` message, skips it when the flag is set. A
server this window attached to has no child, so the handle is the pid from the registry entry
it was found through, and it takes the same SIGTERM a child gets — the signal the
server's own handler turns into the exit that reaps the MCP servers. Only this workspace's own
entry: a server reached through `mimir.wsUrl` is the user's own statement about where a server
is, possibly one they run by hand for several windows, and is not ours to kill. Two servers are
not this window's to end — one that has detached, and one reached through that setting.

**Which leaves "disconnect" with one meaning, and that is the point.** A server exists
claimed — detached, asked to be left running — or owned by the window that started it. There
is no third: a server a window has merely attached to is one it has taken back, and what used
to sit there was the fragile case — nobody's to kill, still writing to a pipe whose reader had
gone. It kept working, unobserved,
and nobody had asked it to. So a server no conversation claims stops once its last client has
been gone for the grace, whoever started it — `AgentPool._nobody_asked_to_keep_it`, checked
ahead of the idle predicate because a server nobody wants has no reason to live whatever it is
in the middle of.

Server-side, deliberately: the only place that can decide this reliably is the process itself.
An extension host that is dying has no time to end a process it does not own and may be killed
before it tries. The grace is the one a parked card already uses (`MIMIR_DETACH_GRACE`, 30s),
because both are answering the same question — has the window actually gone — and a window
reload closes and reopens the socket. A server that has never had a client has lost nothing and
is left alone, which is what keeps a standalone run from stopping itself out from under the
window about to attach.

The run is not killed either way: it has its own process session and a trap that writes its
exit code, so what the shutdown ends is the *watching*, and the next agent built for its
conversation picks it up again. And the dialog can now say one true thing — disconnecting ends
the server and their turns with it — where describing two outcomes meant guessing which one
applied.

**A stop the conversation can read.** `request_stop(headline=…)` writes into every
conversation this process was keeping before the loop is asked to go: a wall-clock-stamped
system bubble in the stored session plus a `server_stopped` entry in its journal. Recorded at
that seam rather than at each deciding branch, so "the process decided to stop" is one fact in
one place and a stop added later cannot forget to say it — the user-requested stop passes
nothing, and should, since the user is there with the reasons on screen. The writing itself
goes through `Conversation.note` and the bus's `record_client_event`: the store is the half the user reads
on the way back in, the journal the half the mechanism is audited from, and the failure
handling (a session that will not load, a save that will not write) is the fragile part, so it
has one author.

The decision reaches the transcript, not only the process's log: a thread whose last line is
hours old reads as a night lost rather than a decision taken. What the notice says is only what `idle_report`
told it, and the wording of the clock has one author (`idle_stop_reason`, beside the TTL, in
both tenses because two layers say it). It names no remedy: a pool does not know whether this
workspace has a scheduler at all; that sentence belongs to the layer that knows one exists.

**And what a detachment promises is checked against that.** "This run keeps working with
this window closed" is a claim about what the process would still owe once the window has
gone, so `DetachHandlers.on_detach` asks `idle_report` with its own subscription excluded — the window asking what it
would leave behind being itself an attachment that would otherwise answer "yes, you" — and
only its own, because a second window of the same workspace really is keeping the process
alive. With nothing owed, the line says so instead: nothing is being watched yet, and unless
something starts it stops once it has had nothing to do for the whole TTL. Conditional on
purpose, and quiet rather than a warning — the click can land while a turn is one tool call
away from submitting the very job that would keep the process alive, and a warning that is
sometimes false is one the user learns to skip. What it names is the trap behind the whole
failure: a job MIMIR did not submit itself is never watched, and `cluster_watch(job_id)` adopts
one.

**A card nobody can answer is set aside, not waited out.** The wait behind an approval
passes no timeout, deliberately: nothing may proceed because the user was slow. That is right
while somebody is there and a deadlock once nobody is — a detached run meets its first
sensitive tool, holds the worker thread for ever, and the pool then reaps the agent out from
under it. So the condition added is *attached*, not *elapsed*, and `test_approval_wait` stays
green unmodified, which is the check that no timeout crept in.

The mechanism was already written and had no caller: `query_engine/deferral.py` parks a turn,
hands the call a placeholder result, and resumes it when the answer comes. `await_response`
already polled in quarter-second slices and already had a `_deferring()` branch; one condition
joins it. The grace period (`MIMIR_DETACH_GRACE`, 30s) is not decoration — reloading a VS Code
window closes and reopens the socket, and parking every card on that blink would put the
user's own question away under their nose.

**The order inside the loop is load-bearing**, and a test found it: the queue is read before
the grace is consulted. Checked the other way round, a reply that crossed with the grace
elapsing was discarded and the user had answered into a void.

The worker that needs to know is a *thread*, blocked in a queue poll; it cannot await
anything and must not touch loop state. So the pump pushes a plain timestamp onto every worker
each tick — including the ticks that move no events, since what it reports is the absence of
events. And `releasable()` gains a clause: a deferred turn has cleared its pending card, so
the parked-on-a-card clause no longer sees it, while the user still owes it an answer and
releasing the agent would throw away the ~19 servers that answer is resumed against. (Three
more clauses cover the same shape of debt one step later: see *Who is allowed to act*.)

**When a detached server stops.** The unclaimed case is settled above and never reaches
here. What remains is a server conversations *did* ask to keep: closing the window does not
kill it, so it needs its own answer to "am I still needed", and
`AgentPool.idle_report()` is that answer in one interrogable place — read by the idle shutdown and by anyone asking whether this window
has anything worth leaving running.

The criterion is **positive**. "Not busy" is not "has finished": a worker is also not busy
between queries, after a turn that broke, and while it waits behind a card, and an idle test
built on the absence of noise stops a server whose turn merely paused. So a conversation
counts as finished only once it has *concluded* — delivered a final answer, or ended in an
error, which is also an ending and is tracked as one lest a failed session look busy for ever
— which the bus records as it hands that event to the committer. And a run launched but not
collected is work in progress with no turn running at all: the "I submitted a two-hour build
and left" case, so a live job on disk holds the process open. Read from disk rather than from
the pool, because a run outlives the agent that launched it and its session may have no worker
right now; an unreadable state dir counts as busy, since erring the other way stops a server
mid-build. The remaining clauses are not activity but prohibitions — a client attached, a card
parked, a deferral owed, a turn queued for a slot, an agent being built.

The TTL (`MIMIR_SERVER_IDLE_TTL`, two hours) is measured from when the process *first* looked
idle and is reset by any activity, so the answer is "idle throughout" and not "idle at some
point" — the difference between stopping a forgotten server and stopping one between two turns
of a conversation the user is coming back to.

Three doors, one exit: a signal, an explicit `shutdown` from the client, and the pool deciding
it is no longer needed all resolve the same future, because what has to happen on the way out
— unwinding each agent's exit stack — is the same in every case and is the only thing that
reaps the MCP servers. A `shutdown` is *refused* while anything is still working, with the
reasons sent back, unless forced: an arrest that silently discarded a two-hour build would be
the worst answer this path could give. The asking client is not among those reasons (it is an
attachment, so counting it would refuse every request). The VS Code command asks over the
window's socket when that socket reaches the server: an idle server stops, a working one
names what runs and the user may stop it anyway (`force`). The window that wants the server
stopped may not be connected to it, though — the situation the command exists for — and
then, or when nothing answers, it signals after a confirmation: SIGTERM, never SIGKILL, for
the same reason the exit matters.

**Asking the chain what it did.** Every link of this was tested on its own — the pump, the
watermark, the committer, the approval wait — and that is exactly how three separate faults
reached a running install: each piece was right, and what broke were the joins. A chat window
cannot tell those apart. The pump never starting, the pump dying, a watermark swallowing what
it delivers, a turn belonging to a conversation that is not on screen, and the agent emitting
nothing all look like a conversation that went quiet.

So the bus counts what it does — ticks, events stamped, delivery attempts, pump errors, and
per subscription the watermarks (one per conversation), the filtered and the dropped — and `/diag` reports them beside
the active session, the stored watermark and each worker's queue depth. One answer, and the
candidates separate. `test_event_chain.py` is the other half of the same lesson: a coarse test
that builds a real session over a real bus and a real worker queue, runs the handshake, sends
a query and asserts that what the engine emitted arrived. It is the test that was missing.

What has not changed is that the drain loop *handles* a durable event before it sends it: the
event has already left the pump, nothing re-emits it, and a socket dying on the send must not
be able to take the handler with it. Nor has the rule about cards: every parked card comes
back, in every conversation — each wait has no timeout by design and no card left to end it,
so a card left out is a conversation stopped for ever with nothing on screen to say why. A
card is state, not a journal line, which is why `_resend_parked_prompt` still exists beside
the replay.

**Conversations run at the same time, one agent each.** `AgentPool` gives each conversation
its own agent, so leaving one leaves
its turn running; its output goes to its own transcript — written by the pump, so it is
written whether or not anyone is attached — which is what makes coming back show the whole
turn rather than only the answer that ended it.

What that costs is that "the running turn", "the parked card" and "the answer" stop being
questions with one answer, and each one got wrong fails silently rather than loudly. So
everything addresses a conversation: busy, cancel, steer, and the divertible tool rows —
two conversations can each have a blocking run, and one map between them would let a divert
click detach the other's command. **An answer to a card carries the conversation that asked**,
copied off the card; an answer naming none is dropped rather than handed to whoever is on
screen, which would settle a question another conversation asked with the user's approval
attached to a call they never saw.

Three things make an agent per conversation affordable. It is built on that conversation's
**first query**, not when the session is created — the backend wait plus some nineteen MCP
servers is a cost only a conversation that asks something should pay. The number alive is
**capped** (`MIMIR_MAX_LIVE_SESSIONS`, three): the binding constraint is processes, roughly
sixty interpreters at that cap, and past it a turn waits for a slot and is told so, because a
queue nobody can see reads as a hang. An idle agent is **released**, servers included — but
never one that is busy, parked on a card, watching a background job, or on screen. When
nothing may be released the turn queues rather than evicting: taking a slot from a
conversation mid-task trades a visible wait for silently lost work.

**A slot is admitted the moment a turn ends**, on the on-screen path and the detached one
alike — not only in the pool's thirty-second idle sweep, which left a conversation just told
it was next in line sitting out the rest of that interval after the slot it needed had
already freed.

**Releasing an agent closes its MCP servers, in the task that opened them.** `stdio_client`
anchors its anyio cancel scope to the entering task: exiting the exit stack from any other
task raises and leaves it half-unwound — the streams closed, the subprocess alive — so
nothing is reaped and a turn still running on that agent fails its next tool call on a dead
stream. `AgentWorker` therefore holds setup, the query loop and the close in one task
(`_live`), and the close runs in that loop's `finally`, which is after any turn. `aclose`
only sends the sentinel and waits, cancelling a turn in flight first so shutdown does not
cost the rest of a turn per conversation. Eviction asks `has_work_pending` rather than
`is_busy` for the same reason: a turn already submitted has not set `_current_task` yet, and
releasing in that gap closes the servers under a turn about to start.

**Stopping the server stops the MCP servers.** Each is spawned with
`start_new_session=True` — its own process group, which survives this process dying — so
only closing the owning agent's exit stack terminates one. `serve()` installs SIGTERM/SIGINT
handlers and closes the pool on the way out, every agent at once rather than one after
another. The VS Code extension kills and respawns the server on every connect, which makes
that the ordinary path rather than an edge case.

**Deleting a conversation that is working says so first.** A turn in flight counts as live
work, and so does a turn parked on a card — work waiting to continue — alongside the job
directories. The delete is refused once, naming what is running; asking again goes through.

**Who owns the rendered chat.** `display_messages` as the server assembles it is text bubbles
and nothing else; the tool rows, reasoning panels and diff cards are built by the webview's
reducer and exist nowhere else, so the client hands its rendered copy back under guard, and
not only when the turn ends: the client checkpoints mid-turn, a turn **parking on a question** counts as a fall of `busy`
like any other, and a reconnect keeps the **richer** copy rather than the stored one.

---

### The wire protocol

Every message is one JSON object per send.

```
  Server → Client
    {"type": "ready",          "model": "...", "context_mode": "...", "enforcement": "...",
                               "thinking": {"mechanism": "kwarg|directive|effort",
                                            "levels": [...], "can_disable": bool},
                               "temperature": {"supported": bool, "value": float|null}}
    {"type": "output",         "text": "..."}          # stray stdout, never read for meaning
    {"type": "notice",         "notice": "<id>", ...}  # what MIMIR tells of (protocol/notices)
    {"type": "enforcement",    "mode": "strict"|"light"|"off"}  # active guidance-nudge level
    {"type": "mode",           "mode": "agent"|"plan"|"ask"}    # server-driven mode switch
                                                                # (plan approval → agent),
                                                                # and the answer to /mode
    {"type": "thinking_depth", "depth": 0-5, "label": "..."}    # the depth the agent HOLDS,
                                                                # after /thinking[-depth]
    {"type": "streaming",      "enabled": bool}                 # after /streaming
    {"type": "temperature",    "supported": bool, "value": float|null}
                                                                # after /temperature; null =
                                                                # the model's own (none sent)
    {"type": "command_output", "command": "/memory list", "title": "3 memories",
                               "items": [{"label": "...", "detail": "..."}],
                               "note": "...", "tone": "ok"|"warn"|"empty"}
                                                                # answer to a session command;
                                                                # settings that own a control
                                                                # report state instead
    {"type": "approval",       "id": "...", "tool": "...", "server": "...",
                               "args": {}, "risk": "...", "scope": "...",
                               "session_id": "...", "session_title": "..."}
    {"type": "user_question",  "id": "...", "questions": [
                               {"question": "...", "header": "...", "multiSelect": false,
                                "options": [{"label": "...", "description": "..."}]}],
                               "session_id": "...", "session_title": "..."}
                                                       # Every card says which
                                                       # conversation raised it. Several
                                                       # run turns at once, so one may ask
                                                       # while the user reads another —
                                                       # and the answer must come back
                                                       # with that id (below).
    {"type": "prompt_expired", "id": "...", "kind": "user_question",
                               "timeout_secs": 300,
                               "session_id": "...", "session_title": "..."}
                                                       # the wait behind that card gave
                                                       # up: close it, here or in the
                                                       # foreign-prompt strip. The turn
                                                       # is producing again — it went on
                                                       # with the option it recommended
    {"type": "agent_starting", "session_id": "..."}
                                                       # this conversation's agent is being
                                                       # built (backend wait, MCP servers);
                                                       # the status line says so until the
                                                       # worker's `ready`
    {"type": "queued",         "session_id": "...", "position": 1, "text": "..."}
                                                       # every agent slot is taken; this
                                                       # conversation's turn starts when
                                                       # one frees. Rendered, not dropped:
                                                       # an invisible queue reads as a hang
    {"type": "tool_progress",  "id": "...", "phase": "...", "percent": 0.0}
                                                       # what a blocking run is doing,
                                                       # read off its run channel once a
                                                       # second. Transient: never
                                                       # recorded in the transcript.
    {"type": "tool_backgrounded", "id": "...", "job_key": "..."}
                                                       # a watcher took this call's run;
                                                       # the row settles but the work
                                                       # goes on under that key
    {"type": "job_progress",   "job_key": "...", "phase": "...", "percent": 0.0}
                                                       # the same, for a run already
                                                       # detached — from the watcher
                                                       # that polls it
    {"type": "job_checkin",    "jobs": [{"job_key": "...", "state": "running",
                               "phase": "...", "percent": 0.0}],
                               "resumes_active_session": false}
                                                       # a bulletin on runs still going,
                                                       # 30s / 2min / 10min after the
                                                       # first launch. Settles no row:
                                                       # the news is that they are still
                                                       # there
    {"type": "job_complete",   "job_key": "...", "state": "done", "summary": {...},
                               "resumes_active_session": false}
                                                       # a detached run reached a
                                                       # terminal state. The flag says a
                                                       # turn is starting in THIS
                                                       # conversation, which the client
                                                       # cannot work out for itself
    {"type": "answer",         "text": "..."}          # final answer for a query
    {"type": "todo",           "items": [{"text": "...", "done": false}]}
    {"type": "error",          "text": "..."}
    {"type": "sessions_list",  "sessions": [{"id": "...", "title": "...",
                               "created_at": "...", "updated_at": "...", "preview": "...",
                               "running": false,   # a turn of it is in flight
                               "parked": false,    # its turn waits on a card: no timeout,
                                                   # so it stays stopped until answered
                               "queued": false,    # waiting for an agent slot
                               "runs": 0}]}        # background runs still going, which
                                                   # a conversation has with no turn
                                                   # in flight — the detach case
    {"type": "session_loaded", "session_id": "...", "title": "...",
                               "display_messages": [...], "todos": [...]}
    {"type": "rewind_plan",    "session_id": "...", "message_id": "...",
                               "available": bool, "reason": "...",
                               "turn_running": bool,
                               "files": [{"path": "...", "action": "restore"|"delete"}],
                               "conflicts": [...], "unrestorable": [...],
                               "runs": [{"job_key": "...", "kind": "...",
                                         "cancellable": bool}]}
                                                   # what editing that message would undo;
                                                   # available false with a reason: a
                                                   # rewind asked for was refused
    {"type": "rewound",        "session_id": "...", "message_id": "...", "text": "...",
                               "display_messages": [...], "todos": [...],
                               "restored": [...], "failed": [...], "conflicts": [...],
                               "unrestorable": [...], "unstopped": [...],
                               "stopping": [...]}
                                                   # the conversation went back; the client
                                                   # sends "text" as a new query
    {"type": "shutting_down",  "forced": false, "reasons": [...]}
                                                       # the server is going. ``reasons``
                                                       # is what was still running, which
                                                       # a forced stop is ending
    {"type": "shutdown_refused", "reasons": [...]}     # it is still needed, and why
    {"type": "transcript_resync", "session_id": "..."}  # send the transcript whole
    {"type": "detached",       "detached": true, "log": "...",
                               "autonomy": "manual|auto|auto_all",
                               "sessions": [...], "pid": 0, "setsid": true}
                                                       # the answer to ``detach``, and
                                                       # sent again on attach to a server
                                                       # already claimed: it has
                                                       # re-pointed its output at ``log``
                                                       # and left the extension host's
                                                       # process group, so it survives
                                                       # the window. ``sessions`` are the
                                                       # conversations claiming it, and
                                                       # ``detached`` is whether any
                                                       # does — false means the next
                                                       # departure of the last client
                                                       # ends it
    {"type": "replay",         "session_id": "...", "events": [...],
                               "through_seq": 0, "more": false, "truncated": false}
                                                       # what this conversation produced
                                                       # while nobody was attached, read
                                                       # back from its journal past the
                                                       # client's watermark. Sent on
                                                       # attach, in frames; feed each
                                                       # event to the same reducer a live
                                                       # one goes to. ``through_seq`` is
                                                       # the watermark to send back on
                                                       # the next ``transcript``;
                                                       # ``truncated`` means older events
                                                       # were elided. Streamed deltas are
                                                       # not replayed — a resumed turn
                                                       # arrives as the aggregates that
                                                       # closed its blocks
    {"type": "context_usage",  "used_tokens": 0, "total_tokens": 0, "reserved_tokens": 0,
                               "overhead_tokens": 0,
                               "overhead_measured": false,  # true once server-reported
                               "history_messages": 0,        # in the window the model sees
                               "history_messages_full": 0,   # in the untrimmed record
                               "provisional": false}         # no agent yet: the fixed
                                                             # part is not counted in
                                                             # used_tokens, so the figure
                                                             # is a floor, not a verdict
    {"type": "resources",      "resources": [{"uri": "...", "name": "...",
                               "description": "...", "mimeType": "..."}]}  # attachable resources

  Client → Server
    {"type": "query",             "text": "...", "message_id": "..."}
                                  # @<uri> mentions are read & injected; message_id is
                                  # the bubble's id, under which a checkpoint is opened
    {"type": "rewind_preview",    "session_id": "...", "message_id": "..."}
    {"type": "rewind",            "session_id": "...", "message_id": "...", "text": "..."}
                                  # go back to just before that message (see "Rewinding
                                  # to a message")
    {"type": "transcript",        "session_id": "...", "messages": [...],
                                  "epoch": "...", "rev": 0}
                                  # the client's rendered chat, stored verbatim as the
                                  # session's display messages (see TurnHandlers.on_transcript)
    {"type": "transcript",        "session_id": "...", "delta": true, "order": [ids],
                                  "changed": [...], "epoch": "...", "base_rev": n,
                                  "rev": n+1}
                                  # only what is new or replaced since base_rev; a
                                  # server not holding it answers transcript_resync
    {"type": "list_resources"}                     # request the attachable-resource list
    {"type": "approval_response", "id": "...", "session_id": "...",
                               "choice": "y"|"n"|"a"}
    {"type": "user_question_response", "id": "...", "session_id": "...", "answers": [
                               {"selected": ["..."], "otherText": "..."}]}
                                  # session_id names the conversation that asked, copied
                                  # off the card. An answer without one is DROPPED rather
                                  # than given to whichever conversation is on screen:
                                  # that would settle a question another one asked, with
                                  # the user's approval on a call they never saw. An
                                  # answer to a card whose wait expired is dropped too.
    {"type": "shutdown", "force": false}             # stop the server. Refused while
                                                     # anything is still working, with
                                                     # the reasons, unless forced
    {"type": "detach", "autonomy": "manual|auto|auto_all",
                       "session_ids": ["..."],
                       "enabled": true}             # "continue without me": make this
                                                     # server survivable and set what it
                                                     # may do unattended. No session_ids
                                                     # means every conversation, and only
                                                     # that form outlives a worker rebuild.
                                                     # ``enabled: false`` takes it back:
                                                     # the window owns the server again
    {"type": "cancel_run",        "job_key": "..."}
                                  # stop a run this conversation's watcher holds, with
                                  # the descriptor's cancel_op, called directly (the
                                  # user's own action). The watch then polls at once, so
                                  # the ending wakes the conversation without waiting
                                  # out its interval. A failure comes back as a warn
                                  # command_output, never an error: a turn may be running
    {"type": "divert_to_background", "id": "..."}   # detach the run now blocking the
                                  # turn, keeping what it has already done. The id names
                                  # the row, whose tool name is the run channel its
                                  # server publishes under. Served on the WS loop, never
                                  # through the model: the agent is parked awaiting that
                                  # very call.
    {"type": "command",           "text": "/mode agent|plan|ask"}
    {"type": "create_session"}
    {"type": "switch_session",    "session_id": "..."}
    {"type": "delete_session",    "session_id": "..."}
    {"type": "rename_session",    "session_id": "...", "title": "..."}
```

## Headless run engine

`mimir/runner/` is the agent's **batch mode**: a library that drives the non-interactive
`MimirAgent.run` path over a list of tasks and returns a JSON summary. It does **no scoring
of its own** — a benchmark supplies the tasks *and* grades the result. Servers are spawned
with `sys.executable`, so it runs under whichever interpreter launches it, ARM or x86.

It is a **library, not a CLI**, and ships no benchmarks or adapters. An external package
imports `mimir.runner`, implements the `BenchmarkAdapter` contract, and calls
`run_benchmark(...)`. Two seams: `BenchTask.setup(workspace)` materialises the task
workspace, and `BenchmarkAdapter.score(task, answer, ctx)` grades the run by inspecting
`ctx.workspace` — never `ctx.agent`. So **`mimir` imports neither the benchmark nor the
integration**; only the integration knows both.

- `types.py` — `BenchTask` (`id`, `query`, `mode`, `max_steps`, `servers`, `setup`,
  `requires`, `meta`), `CheckContext` (workspace + live agent), and the `BenchmarkAdapter`
  protocol (`name`, `load_tasks(limit)`, async `score(...)`).
- `run_one(...)` — skips up front if any `task.requires` executable is missing; else creates
  a temp workspace, runs `setup`, `chdir`s into it (the file and search servers root at the
  cwd at spawn), and spins up a **fresh** `MimirAgent` so carry context, tool cache and
  history never leak between tasks. An `enforcement` argument overrides the model-profile
  default so a whole run is graded at one fixed nudge level. A per-task crash is recorded as
  a failed result with its traceback rather than aborting the suite.
- `run_benchmark(...)` — sets the backend, clears the factory singleton, runs every task,
  and builds the JSON summary. `pass_rate` is over **non-skipped** tasks.
  `get_backend_override` injects a backend factory for a model-free CI mode.
- **Unattended approval**: `_install_approver(agent, task.approval)` lends the agent a host
  whose human is nobody. `auto_all` (`Unattended`) approves *every* tool and path: without
  it execution and shell tools would block on input. **This runs every tool without
  confirmation — point the engine only at trusted workloads, in a sandbox.** `refuse`
  (`Refusing`) denies each request and records it, read back as `RunResult.refused`.
- **Measures**: `_CountingBackend` stands in for the backend in both places a call is made
  (`streaming` for the loop, `agent_core` for a compaction), telling them apart by
  `llm.base.call_purpose` (`side_call("compaction")`). It sums the usage every call reports
  (`CALL_USAGE_KEYS`: prompt, completion, prefix-cached tokens) and keeps each loop call's
  prompt size. `_measures` counts the `context` notices, by the pass of the
  history's fitting they name (`compact`, `trim`, `bound`, `elide`, `backstop`).
- **Context**: `_hold_context` applies a task's `context_mode`, `max_context_tokens` and
  `compaction` (`agent.intra_query_compaction`; off, `StepLoop.compact_fn` is `None`).

---

## Test coverage

Every test is **`unittest` + `asyncio.run`** — no pytest-only constructs, no `conftest.py` —
so either runner works on the same files. `pytest` is the documented command;
`python -m unittest discover mimir/tests` remains available when the `dev` extra is not
installed.

| Suite | Covers |
|---|---|
| `support/backend.py` | `ScriptedBackend`: a deterministic backend replaying canned responses, driving the streaming callbacks and recording per-call inputs. Shared by the loop and runner tests; dependency-light, so it runs on ARM and x86 |
| `test_agent_loop.py` | the loop functions — intra-query compaction, `post_dispatch_inject`, `finalize_answer` (including the turn boundary surviving an in-turn rewrite, and matching on identity so two byte-identical job wakes are not confused), plan mode, and the non-interactive path. Plus the failing-call guard and the identical-success annotation |
| `test_completion_honesty.py` | the end-of-run honesty surface: the ledger's rows and statuses, the marker contract, the tier-qualified completion sentence, `needs_incomplete_finalization`, the `unfinished_plan` nudge, and the checklist reader's fail-closed behaviour |
| `test_observations.py` | the observer dispatch order, bash classification and credit, run-ledger keying, verdict grammar, exit attribution, `ValidationTierTests` (per-checker tiers, an execution earning none however green, a printed invariant earning nothing, monotonicity, retraction), and `DeclaredEditSetTests` (a revised checklist retracts what it dropped) |
| `test_event_chain.py` | coming back to a running turn — the conversation restored under the level it was left on, a rebuilt worker coming up on it too, an ordinary connect deciding nothing about it, a turn in flight reported as running and an idle one not, and what the turn produced while away coming back — that an absence keeps the prose: the record interleaving what was said with what was called, the aggregate not being sent to a client that already had the deltas, a reconnect replaying both, and a blank block not recorded — plus the whole chain with the real objects: handshake, query, and the turn's `notice` / `tool_call` / `tool_result` / `answer` arriving, nothing lost to the watermark, the journal holding the same turn the client saw, a second turn arriving, a brand-new conversation not silenced by an inherited watermark, the approval card reaching the client and its answer coming back — plus the ways a chat *can* go quiet, pinned so each is deliberate |
| `test_event_bus.py` | the pump: that it drains and journals with nobody attached, that `seq` has one writer per session and no gaps, that the private answer keys reach the committer but neither the journal nor the wire, that an error writes nothing, that a streamed delta is delivered live and never recorded, that an overflowing subscriber is gapped rather than allowed to stall the pump, and what counts as a session having *concluded* |
| `test_conversation.py` | one conversation, one copy: `commit_answer` (the full transcript or the answer alone, a deferral stored as the card to put back, an empty answer adding no bubble), `Conversations` handing every asker the same object and saving a new one only once it has something in it, the resume window, unread steering moved by identity — and the pump committing every answer, attached or not, a cancelled turn included, once — then the store's revision guard |
| `test_reattach_replay.py` | that the gate cannot silence a stream — a watermark above the journal is not honoured, the stream still arrives after one, a filtered event is counted rather than vanishing, and a stream delta bypasses the gate (which is why the failure looks like a half-working chat) — and that a new conversation clears the watermark instead of inheriting it, and that one conversation's gate never silences another's live events while still holding for its own; then the watermark: everything replayed to a client that has seen nothing, only the tail to one that has seen some, nothing to one that is current; that the gate lands where the replay ended so an event is never both replayed and delivered live; that nothing produced between subscribing and reading is lost; framing, the cap keeping the end and saying so, a socket dying mid-replay leaving the gate alone; and that streamed deltas are absent while their aggregates are not |
| `test_job_rearm.py` | the baseline — a first scan reporting nothing while recording that it looked, a job ending *after* it reported, a live run re-armed either way, and a watcher's own report marking the run so a restart does not repeat it — then the scan: a live run reported live, a recorded exit code winning over whatever the pid looks like, a dead pid with no code reading `unknown` rather than `done`, a recycled pid not mistaken for the job, an ephemeral scratch buffer skipped, a Slurm job live until Slurm says otherwise and over once a poll has written down that it is — `done`, `crashed`, and the scheduler having forgotten it, which claims no outcome — an unreadable state word settling nothing, a submission nothing can settle ageing out, the status op naming a tool the HPC server really registers, and a marker landing in the submission's own directory while one written under the bare id still counts — then the re-arm itself, the wake going to the session that launched the run, a run already watched left alone, and the report-once marker — and finally a run watched by its own server: the scan re-arming the watcher it recorded rather than the stock poll, an ordinary submission still getting that poll, its end still settled by the Slurm record, the live watcher and a late scan settling one directory between them, and a local run keeping its own tree |
| `test_server_registry.py` | one server per workspace, with real contending subprocesses because `flock` is a kernel object a mock would not exercise: a second process is refused while the first holds the claim, the lock is free again once the holder is *killed* rather than stopped, and two workspaces do not contend — then the registry: a published entry reading back with its pid and start time, an unreadable or wrong-protocol file reading as nothing, a failed write leaving no half file — and liveness over real sockets and real pids: a live pid whose listener has gone is *not* alive (while the process-only answer still says yes), a recycled pid is not mistaken for the server, `clear()` retires our own entry and leaves a stranger's |
| `test_hot_detach.py` | detaching, exercised against the real system calls because a fake `dup2` would prove nothing about the thing that breaks: output following the descriptors into the log while the parent's pipe sees only what preceded the redirect, a child **surviving two hundred writes after its reader is gone**, a second detachment appending rather than truncating, `setsid` succeeding for a non-leader and declining for a leader without cancelling the redirect — then the handler: per-session autonomy touching only the sessions named, naming none recording it pool-wide, an unknown level refused with nothing detached, the registry entry keeping the address it was serving on, and that there is no terminal whichever conversations are named — then the claim, per conversation: each one coming back under its own level, taking one back leaving the others running, taking the last one back making the server mortal again — then coming back as the take-back: every claim dropped on arrival, the panel told the server is attached, and the level still restored when the registry refuses the write — and what coming back says: the level named, informatively rather than as a warning, with no explanation of a control already on screen, the ownership said even under `manual` where there is no level to name, and the notice not kept in the conversation — and what *leaving* says: what is being kept named row by row, a detachment with nothing owed saying that instead, conditionally and quietly, and the window never counted as the work it is asking about |
| `test_unattended_park.py` | the parking: a card with somebody there still waiting for ever, one with nobody there deferred through the pre-built mechanism, the grace period leaving room for a window reload, a wait with its own deadline left alone — **an answer already in hand, or landing during the poll, winning over the grace** (the bug this file found) — the pump publishing attachment on ticks that move nothing and not restarting the clock each tick, and `releasable()` refusing a session that holds a deferral |
| `test_wake_router.py` | that somebody always takes a finished run in: within the tick that drained it, with or without a view attached (which is told whether a turn started), settled as it is delivered, a run announced twice starting one turn, bulletins going the same way — then what a turn landing carries on: a steered wake the turn never read getting its own turn, one it did read settled instead of told twice, a burst arriving as one turn, the 🔔 of a steered wake, a held bulletin delivered after the answer or dropped once its runs have finished — then the release invariant (an agent watching a run, owed a wake or with output unread is never released; one with nothing outstanding gives up its slot) and the subscription released on every way a view ends |
| `test_event_router.py` | a connection that costs nothing idle: it waits on its subscription with no timeout, refreshes once a tick only while a turn on screen is live, and per event type keeps the divertible rows, pushes the review bar only when there is one, withholds another conversation's event and counts it, says whether a wake started a turn here, and sends the checklist only when its file changed |
| `test_session_commands.py` / `test_slash_commands.py` | the command registry: one grammar for both front-ends, the old spellings kept, a setting applied through the host and reported as state never as prose, a refusal or an invalid value an error with nothing changed, listings and erasures as cards; the webview's list matching the socket's registry both ways |
| `test_idle_predicate.py` | what counts as finished: a concluded conversation with no jobs idle, one that never answered *not* idle, an error counting as an ending, a live run on disk holding the process open even for a session with no agent, an unreadable state dir counting as busy, and a Slurm submission holding it open until a poll has settled it, still holding it while its wake is owed, and letting go when nothing can ever settle it — plus each prohibition (attached client, parked card, owed answer, queued turn, agent being built, a worker that cannot be asked), and the clock: it starts rather than stopping at once, stops on the TTL, and is reset by activity rather than shortened — then the state that must not exist, a server nobody claimed and nobody is watching: a window still here keeping it whatever the claims, a reload not counting as a departure, gone past the grace with no claim ending it, one conversation's claim being enough for the whole process, a server never yet connected to having lost nothing, and claims that cannot be read not reading as nobody, and that both stops are written into the conversations they were keeping — stamped, journaled, and saying what the idleness consisted of |
| `test_background_jobs.py` | the whole detached-run path: the server descriptor, the registration hook, `_watch_job`, the wake text, the detached resume and its coalescing — plus the check-in schedule and its never-interrupt rule, the three ways a finished run could wake nobody (the wrong agent, a store that would not write, a socket dying on the send), that a reconnect throws nothing away, and re-arming a watcher from a status result — plus the fourth and quietest way, a tool call that never answers: a status op that hangs ending the run as `unknown` rather than polling for ever, a timed-out probe reported as `unreadable` rather than as still running, and a summary op that hangs not withholding the wake |
| `test_policy_manager.py` | the gates and the state guard |
| `test_client_helpers.py` | the nudge predicates, token counting, eviction and `ContextOverflowError` |
| `test_capabilities.py` / `test_phase_b_servers.py` | `infer_tool_caps` precedence and the golden declared registry (`support/golden_caps.py` AST-parses the server decorators) |
| `test_capability_consumers.py` | drift guard — fails if a declared capability has no live consumer |
| `test_session_persistence.py` | the window/record split, WS compaction and its front-trim fallback, which one a resume restores, the turn boundary in both stale directions, and the cumulative marker count |
| `test_scratchpad.py` | home resolution, the standing grant being the home, `ensure_scratch_home` refusing a symlink / foreign owner, and scratch writes staying out of `dirty_written_files` |
| `test_absolute_paths.py` | every mutating tool rejects a relative path, names the resolved candidate, and writes nothing on rejection; every read server admits the scratchpad |
| `test_bash_classify.py` / `test_bash_coverage.py` / `test_server_contracts.py` | segmentation and the tokenization-invariance guard, the corpus-measured credit rate, and the `-exec` policy |
| `test_nudge_table.py` | the verification set is disjoint from the guidance set |
| `test_env_resolution.py` | the mid-loop cascade fires at the failing call, shares the row's budget, respects enforcement — and a successful execution retracts `unresolved_modules` |
| `test_internal_model_calls.py` | the two calls MIMIR makes on its own behalf go through the configured backend, supply a token sink, and degrade quietly |
| `test_runner.py` | the headless engine model-free: report shape, the auto-approve hook, per-task isolation, and the skip path |
| `test_builtin_check.py` | the in-process floor, run over every file this repository tracks |

---

## VS Code extension frontend

Documented in its own reference: [`EXTENSION_DETAILED.md`](EXTENSION_DETAILED.md). On the
Python side the emission paths are `emit()` / `protocol/event_sink.py` and the drain loop in
`server/main.py`; what MIMIR tells the user of goes as a notice (`protocol/notices.notice`),
which each frontend words.
