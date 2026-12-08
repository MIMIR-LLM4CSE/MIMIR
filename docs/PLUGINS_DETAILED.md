# MIMIR Plugin & Extension Guide

> **MIMIR docs** — [Overview](../README.md) · [Architecture](ARCHITECTURE.md) · [Setup](SETUP.md) · [Policy](POLICY.md) · [Client internals](CLIENT_DETAILED.md) · [Servers](SERVERS_DETAILED.md) · [Extension](EXTENSION_DETAILED.md) · [Plugins](PLUGINS_DETAILED.md)

The authoritative guide to **extending MIMIR without editing core code**. Every extension
type is a drop-in file, auto-detected by directory scan under `.mimir/` in your workspace.

A copy-to-customize example of each type ships in [`mimir/examples/`](../mimir/examples/).
MIMIR **never writes into your workspace `.mimir/` on its own** — that directory is
yours alone, and nothing is ever created there as a side effect. To add an extension,
create the file yourself under `.mimir/` (or point the matching `MIMIR_*_DIR` env var
elsewhere), using the examples as a template.

**Or ask MIMIR for it.** The bundled [`mimir-api`](../mimir/skills/mimir-api/SKILL.md)
skill authors an extension with you, and reads this API out of the running build through
the `mimir_api` tool — the capability vocabulary, the drop-in path *this* workspace
resolves, the shipped template — rather than from what a model remembers of MIMIR. That
write is an ordinary approval-gated one you asked for, which is a different thing from
MIMIR writing there by itself. `mimir_api(topic="index")` is also the quickest answer to
"what can I extend, and where does the file go?"; see
[SERVERS_DETAILED.md](SERVERS_DETAILED.md#agent_stateserver_mimir_apipy).

| Type | Drop-in location | Env override | On name collision with a bundled one |
|------|------------------|--------------|--------------------------------------|
| **Skill** | `.mimir/skills/<name>/SKILL.md` | `MIMIR_SKILLS_DIR` | user **overrides** bundled |
| **MCP server** | `.mimir/servers/server_<name>.py` (or `.js`) | `MIMIR_SERVERS_DIR` | user **skipped** (core protected) |
| **Policy** | `.mimir/plugins/*.py` | `MIMIR_PLUGINS_DIR` | additive (locked) |
| **Nudge** | `.mimir/plugins/*.py` | `MIMIR_PLUGINS_DIR` | additive (toggleable) |
| **Base prompt** | `.mimir/system_prompt.md` | `MIMIR_SYSTEM_PROMPT_FILE` | user **replaces the doctrine half** of the built-in default |

> **Golden rule for policies & nudges:** key off **capabilities**
> (from `mimir.client.tools.capabilities`), never literal tool names. This keeps a plugin
> robust across tool renames and makes it apply to any server that declares the capability.

---

## Skills

A skill is a reusable methodology prompt, loaded by name — it guides *how* the agent works
without replacing the base instructions, which stay authoritative. Its name and one line are
in the system prompt; the body arrives only when it is loaded.

`.mimir/skills/<name>/SKILL.md` — a YAML front-matter block (the `name` must equal the
directory name) followed by the methodology body:

```markdown
---
name: check-units
description: One line — when this skill applies. The model reads it to decide
  whether to load the body, so write the trigger, not a title.
disable-model-invocation: false   # true = /name only, never the model's own pull
---

Objective: describe the methodology the agent should follow for this kind of task.

Steps:
1. ...
2. ...
```

A skill earns its line in the system prompt by teaching a method the base instructions do
not already carry. One that restates them — make the minimum change, validate what you
modified — costs context on every query and buys nothing when it is loaded.

Triggered explicitly (`/check-units …`), which folds the body into the system prompt for the
whole query, or loaded by the model itself with `load_skill(<name>)` when its own reading
says the method applies — the index of names and descriptions is in the system prompt, the
bodies are not. A user skill whose name matches a bundled one **overrides** it. Example:
[`mimir/examples/skills/example-skill/SKILL.md`](../mimir/examples/skills/example-skill/SKILL.md).

---

## Workspace code is accepted first

`.mimir/plugins/*.py` is imported into MIMIR itself and `.mimir/servers/*` is started with
your rights, so a cloned repository that ships them would run its code the moment MIMIR
starts there. Before loading them, `mimir/client/extensions/trust.py` asks:

- **In VS Code**, the folder's trust answers: the extension only runs in a trusted folder
  and starts the server with `MIMIR_WORKSPACE_TRUSTED=1`.
- **At a terminal**, the files not yet accepted are listed and one `y` loads them all. Their
  SHA-256 is kept in `<global state>/trusted_extensions.json` (mode `0600`), so they load
  unasked afterwards, until one of them changes.
- **Nobody at the terminal** (stdin not a tty) loads only what was accepted before.

A write by the model to `.mimir/` asks too, in every mode (POLICY, *Out-of-workspace access
approval*).

## MCP servers

A custom server is any stdio MCP server; MIMIR auto-connects it at startup. The tool
namespace is the filename stem with any `server_` prefix stripped (`server_weather.py` →
`weather`). A name colliding with a bundled core server is ignored (the core is protected).

```python
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("example")

@mcp.tool()
def greet(name: str) -> str:
    """Return a friendly greeting."""
    return f"Hello, {name}!"

if __name__ == "__main__":
    mcp.run()
```

Declaring **capabilities** on your tools (see [Tool capabilities](#tool-capabilities) below)
lets MIMIR's safety policies, caching, and nudges treat them correctly. A foreign server with
no MIMIR metadata is still connected and classified from its standard MCP annotations
(`readOnlyHint` / `destructiveHint`). Example:
[`mimir/examples/servers/server_example.py`](../mimir/examples/servers/server_example.py).

### Sealing a file the model must run only through your tools

A server whose results are only valid when it runs the program itself (a benchmark that
seals its reference, a harness that checks invariants) seals that program. The client
then refuses a shell command that runs it directly, in your
words, and the evidence credits a run you record as having measured the files you name:

```python
from mimir.shared import exec_seals

exec_seals.seal("bench", "bench-solver", [source, binary], measured=[source],
                refusal="Running the benchmark directly is blocked.",
                hint="Run it through bench_run(); bench_end() lifts this.")
# ... and when the session ends:
exec_seals.unseal("bench-solver")
```

A seal is one file under the global state, named by its key: every conversation reads it,
since what it seals belongs to none of them, and any may lift it. Reading the file stays
allowed. See POLICY.md, *Sealed-execution guard*.

---

## Tool capabilities

When you declare a tool you can tag it with one or more **capabilities** — MIMIR's vocabulary
for *what a tool does*. Capabilities drive its safety policies, result caching, workflow
tracking, and nudges. Declaring them is **optional** (MIMIR runs any tool without them and
falls back to the standard MCP `readOnlyHint` / `destructiveHint` annotations), but
**recommended** — and **essential when you write policies or nudges that key off a
capability** (e.g. "block any `EXTERNAL_FETCH` call that carries a secret").

Declare them with `tool_caps(...)` on the server side; query them from a plugin with
`has_cap(tool, CAP, agent.tool_caps)` / `names_with_cap(CAP, agent.tool_caps)`:

```python
from mimir.shared.capabilities import tool_caps, READ, CACHEABLE

@mcp.tool(**tool_caps(caps=[READ, CACHEABLE], path_args=["path"]))
def read_note(path: str) -> str:
    ...
```

| Group | Capability | Meaning |
|-------|------------|---------|
| **Discovery** | `READ` | Reads a file's contents (exploration evidence; a read-before-edit precondition). |
| | `SEARCH` | Searches file contents / patterns (exploration evidence). |
| | `SEARCH_WITH_PATH` | A search whose results locate each hit by path and line. |
| | `CANDIDATE_SEARCH` | Finds candidate files by name / similarity (drives path clarification). |
| | `INSPECT_DIR` | Lists / inspects a directory (evidence for a safe delete). |
| | `CHECK_EXISTENCE` | Checks whether a path exists. |
| | `CODE_NAV` | Symbol navigation (definition / references / outline). |
| | `ENV_DISCOVERY` | Enumerates Python environments / interpreters (conda / venv). |
| | `CACHEABLE` | Read-only result MIMIR may cache within a query (invalidated on a write). |
| **Mutation** | `EDIT` | Edits / writes a file — enters the edit→validate workflow and dirty-tracking. |
| | `CONTENT_WRITE` | Creates or appends a whole file. |
| | `OVERWRITE` | Replaces an existing file's entire content (needs a prior read). |
| | `REMOVE` | Deletes a file (needs existence + directory context). |
| | `REPLACEMENT_TRACK` | A find / replace whose completeness MIMIR tracks across files. |
| **Validation** | `VALIDATE` | Validates code (syntax / lint / typecheck / test). The first-party stack validates through the `bash` server, but a plugin server may declare its own validator: a successful call marks its target file validated and clears the edit-loop streak. |
| **Planning** | `TASK_PLANNING` | Records a task plan / todo checklist. |
| | `CHECKLIST_STATE` | Its reply carries the whole checklist as it now stands. The system message shows the checklist as the turn started and is not rewritten within it, so the client pins the latest such reply against the history budget. |
| **Verdict** | `JUDGE` | Records the model's reading of what a run's output showed, settling a run that owed one. The tool executes nothing — the client reads its `verdict` / `verdict_reason` / `verdict_scope` arg-roles and applies the result to the blackboard. Declare it once: with several such tools connected, the name the model is pointed at is the first in sort order. |
| **Execution** | `CODE_EXEC` | Runs a program / shell command / code payload. Two consequences: the run is recorded as owing a **verdict** on its output (exit 0 alone never validates an execution), and it is a scoping signal for guards. Note the shell-reading guards (proxy direct-execution, out-of-workspace shell paths) key on the `command_prefix` **scope** instead — a tool that executes through structured arguments has no command line for them to parse. |
| | `BACKGROUNDABLE` | Launches a long detached run whose result may carry a `background_job` descriptor (status + summary ops), so a front-end with a worker watches it off the critical path and auto-resumes the agent on completion instead of having the model poll. |
| | `DIVERTIBLE` | Publishes a run channel under its own name while it blocks, so the user can move the run it is waiting on to the background mid-flight (see `shared/run_channel.py`). A strict subset of `BACKGROUNDABLE`: a tool that returns as soon as it has submitted has no wait to divert. |
| **Delegation** | `DELEGATE` | Runs a read-only sub-agent and reports back what it read. What the sub-agent opened is credited to `delegated_read_files`, which counts toward the plan-mode explore phase's evidence floor — otherwise the phase would punish the fan-out its own prompt asks for. It stays out of `read_files`, which answers the stricter question of whether *this* agent holds the lines it is about to edit. |
| | `MAIN_ONLY` | Reserved to the orchestrating agent; never granted to a sub-agent (the approved plan, the user's questions, the shared memory). |
| **Approval & mode** | `SENSITIVE` | Requires user approval before running. **Derived — do not declare it**: see *Reversibility* below. |
| | `NON_BATCH` | Must prompt immediately; never batched. |
| | `PLAN_BLOCKED` | Never callable in a read-only mode — plan **or ask** (writes / exec / mutations). Name kept for compatibility. |
| | `PLAN_READONLY` | Dual-use exec tool allowed in a read-only mode, but **only** for its read-only calls (the classifier decides per call — e.g. a shell tool running `grep` in plan mode, but not `gcc`). |
| **Reach & cost** | `EXTERNAL_FETCH` | Opens a socket to a host (network / remote API). Carried by the HTTP and GitHub tools. No core gate consumes it — it exists as the rename-proof handle an application policy keys off, which is why the drift guard scans the shipped example packs as well as `client/`. |
| | `CLUSTER_SUBMIT` | Expensive cluster launch (Slurm submit / batch run); held until local validation. |
| | `ENV_MUTATE` | Mutates a Python environment (pip install / create / delete). |
| **Panel** | `PANEL_REPORT` | Fills one section of the scientific-computing panel, declared with a `panel` spec (`section`, `order`, `args`, an optional `refresh_arg`, and an optional `choice_arg` carrying the reader's pick among the section's `choice`). |
| **Panel** | `CODE_MAP_STEPS` | Answers the optimisation session's steps for the map tab: per settled run, its axis, verdict, metric beside the incumbent's, and the files and dependencies it changed; with `root`, of a proxy living in that tree, with the tree drawn and the others it may move to. |
| **Panel** | `CODE_MAP_MOVES` | A call may change what the map tab draws (a run settled, a request recorded): after each successful one the client emits `code_map_stale`, and an open map tab maps the code again on its own. `map_moves_when={"arg": "op", "values": [...]}` narrows it to the invocations that write, so a polled read does not re-map. |
| **Panel** | `CODE_MAP` | Answers the workspace's code map: a summary by default, the whole map (`shared/code_map`'s dict, which the editor's map tab draws) when called with `code_map.FULL_ARGS`; another tree's with `root`. |

A server that has state worth showing publishes it as a **state resource**, data of a
versioned schema with no word for the screen (`shared/state.publish`, see *State
resources* in `SERVERS_DETAILED.md`); a frontend draws it, and one that does not know the
schema shows its fields. The `PANEL_REPORT` sections are being moved to it.

The vocabulary is defined once in `mimir/shared/capabilities.py` (the client re-exports
it from `mimir/client/tools/capabilities.py`), and the other docs point here rather than
re-listing it. This table is the **prose reference**; the **live list** is
`mimir_api(topic="capabilities")`, which parses it out of the installed build with the
note attached to each flag. `test_docs` holds this table to the vocabulary, both ways.
Note that `is_write` (= `EDIT`∪`CONTENT_WRITE`∪`REMOVE`) and
`clears_edit_loop` (= `READ`∪`VALIDATE`) are **derived helpers, not declarable flags**:
declaring `EDIT` is enough, there is no umbrella to forget.

### The work family (`kind`) — what your tool's row says

Alongside the flags, declare the **family of work** your tool belongs to. It is the word
its activity row shows, and the icon the UI draws beside it comes from the same word — so
the two cannot disagree:

```python
@mcp.tool(**tool_caps(kind="shell", caps=[CODE_EXEC], label="Running the benchmark"))
def benchmark(target: str) -> dict:
    ...
```

A family, never a tool's identity: several tools share one. The vocabulary is `TOOL_KINDS`
in `shared/capabilities.py`, read by the client and served live by
`mimir_api(topic="capabilities")` under `kinds` — ask the tool rather than trusting a
table here. Name a family of your own and your word still shows, with the generic glyph.

Declaring it is optional: omitted, a family is derived from your capabilities (`EDIT` →
`edit`, `CODE_EXEC` → `shell`, `READ` → `read`, …), so your tool renders sensibly either
way. Declare one when that derivation would be wrong or merely vague — which is why the
first-party `symbolic` tool declares it and nothing in its flags could have.

Beside the family, each row carries a one-line description **the model writes per call**.
That needs nothing from you: the client adds a `doing` parameter to every tool's schema
and strips it before your tool is called, so you neither declare it nor receive it.

### The skill your tool's work follows (`skill`)

When your tools serve a method one of the skills describes, name it:

```python
@mcp.tool(**tool_caps(skill="proxy-optimize", kind="proxy eval", caps=[CODE_EXEC]))
def evaluate(op: str) -> dict:
    ...
```

The first successful reply of such a tool in a conversation comes back with the skill's
body joined to it, pinned against the history budget like a skill the model loaded, so the
method is in context whether or not the model thought to load it. It arrives in the tail,
where it costs the prompt prefix nothing, and only once: not when the skill is already
loaded, invoked by the user, switched off or reserved to the user. Your tool's description
can then keep to its contract and leave the method to the skill.

### Reversibility (and why you never declare `SENSITIVE`)

State **how far your tool's effect can be taken back**; approval-gating follows from it.

```python
from mimir.shared.capabilities import tool_caps, PLAN_BLOCKED, IRREVERSIBLE

@mcp.tool(**tool_caps(caps=[PLAN_BLOCKED], reversibility=IRREVERSIBLE,
                      risk_note="posts to an external service"))
def publish(payload: str) -> str:
    ...
```

| Level | Declare it when… | Effect |
|-------|------------------|--------|
| `REVERSIBLE` | MIMIR itself can undo it (an in-workspace file write it snapshots), or it changes nothing | no approval prompt |
| `RECOVERABLE` | undoable, but by hand — a delete, an environment change, running a payload | approval prompt |
| `IRREVERSIBLE` | it leaves the machine or spends something real — cluster hours, an outbound POST | approval prompt, and no enforcement level can soften it |

Omit the field and MIMIR derives a level from your capabilities (`CLUSTER_SUBMIT` →
irreversible; `REMOVE`/`ENV_MUTATE`/`CODE_EXEC` → recoverable; otherwise reversible).
Declare it whenever the derivation would understate your tool — the derivation cannot
know that your HTTP tool *sends* rather than reads.

A server still passing the older `sensitive=True` keeps its prompt (read as
`RECOVERABLE`), but new tools should state a level: one fact about the effect, rather
than two that can drift apart.

The [`policy`](../mimir/examples/plugins/policy_example.py) and
[`nudge`](../mimir/examples/plugins/nudge_example.py) examples show capabilities in use.

---

## Policies, post-tool hooks and nudges (`.mimir/plugins/*.py`)

All three are Python modules that register descriptors as an **import side effect**, via the
public authoring surface `mimir.client.extensions`. One seam per moment in a call's life:

| | Policy (`PolicyCheck`) | Post-tool hook (`PostToolRule`) | Nudge (`NudgeRule`) |
|---|---|---|---|
| When | before a call runs | after a call succeeded | end of a turn with no tool call |
| Effect | **Blocks** the call (returns a violation string) | Appends text to the tool result; may write to the blackboard | Injects an advisory reminder, re-prompting the model |
| Runs at | `pre_mutation` (after registry) or `pre_approval` (after write policy) | after the built-in post-write ladder, under its own 60 s budget | `verification` layer (always on) or `guidance` layer (tier-gated) |
| Toggleable | **No — locked/mandatory** | No | Yes — via `/nudges`, persisted in `<STATE_DIR>/preferences.json` |
| Can it relax a core gate? | **No** — a check only ADDs constraints; `None` abstains | No — it cannot un-run a call | n/a |

The two `pre_mutation` / `pre_approval` slots, and the verification vs guidance layers, are
defined in [`POLICY.md`](POLICY.md) (with zoomable flowcharts). This guide covers *authoring*.

### A policy — block a call

A policy check returns a JSON error string to block, or `None` to abstain. Example:
[`mimir/examples/plugins/policy_example.py`](../mimir/examples/plugins/policy_example.py).

```python
import json, re
from mimir.client.extensions import PolicyCheck, register_policy_check
from mimir.client.tools.capabilities import EXTERNAL_FETCH, has_cap

_SECRET_RE = re.compile(r"(?i)\b(api[_-]?key|secret|token|password|bearer)\b")

def _no_secret_exfil(agent, tool_name, arguments, execution_context):
    if not has_cap(tool_name, EXTERNAL_FETCH, getattr(agent, "tool_caps", {})):
        return None                       # not an outbound-fetch tool → abstain
    if not any(_SECRET_RE.search(str(k)) or (isinstance(v, str) and _SECRET_RE.search(v))
               for k, v in (arguments or {}).items()):
        return None
    return json.dumps({"status": "error",
                       "error": "Blocked by policy: outbound request carries a credential."})

def register():
    register_policy_check(PolicyCheck(
        name="no_secret_exfil", check=_no_secret_exfil,
        stage="pre_mutation",             # or "pre_approval"
        order=10,
    ))

register()
```

### A post-tool hook — check what the call produced

A hook runs after a successful tool call and returns text appended to its result (`""` for
nothing). `run` may be sync or async. It cannot block — the call already happened — but it is
the one seam that can turn a **machine observation** into blackboard state, which the
turn-end gates then read: a recorded failure is what stops a conclusion, with no blocking
mechanism of its own. Example:
[`mimir/examples/plugins/post_tool_example.py`](../mimir/examples/plugins/post_tool_example.py).

```python
from mimir.client.extensions import PostToolRule, register_post_tool
from mimir.client.tools.capabilities import EDIT, has_cap

async def _project_checks(agent, tool_name, arguments, result, execution_context):
    if not has_cap(tool_name, EDIT, getattr(agent, "tool_caps", {})):
        return ""                                  # not an edit → abstain
    out = await agent._run_tool(
        "bash_run", {"command": "pytest -q"}, execution_context=execution_context,
    )
    return "" if '"status": "ok"' in out else "\n\nPROJECT_CHECK: the suite is red."

def register():
    register_post_tool(PostToolRule(name="project_checks", run=_project_checks))

register()
```

Running a command goes through the ordinary tool path, so the **approval gate still
applies** — a hook cannot execute shell the user never agreed to, and an "always" grant on
the command prefix covers the rest of the session. Keep a hook cheap: it runs after every
matching call, inside a 60 s budget, and one that raises is skipped rather than allowed to
cost the others their turn.

### A nudge — remind, don't block

A nudge fires at most once per step (subject to per-query caps and the enforcement tier). Its
`predicate` decides when to fire; `render` returns the reminder text. Example:
[`mimir/examples/plugins/nudge_example.py`](../mimir/examples/plugins/nudge_example.py).

```python
from mimir.client.extensions import NudgeRule, register_nudge
from mimir.client.tools.capabilities import SENSITIVE, names_with_cap

def _authz_predicate(agent, query, active_mode, execution_context):
    return bool(names_with_cap(SENSITIVE, getattr(agent, "tool_caps", {})))

def _authz_render(agent, execution_context):
    return ("Before invoking any sensitive capability, confirm the action is authorized "
            "and least-privilege; never transmit credentials in tool arguments.")

def register():
    register_nudge(NudgeRule(
        name="authz_reminder", layer="guidance",
        predicate=_authz_predicate, render=_authz_render,
        # (enforcement, mode) pairs where this fires; omit "off" to stay quiet there.
        tiers=frozenset({("strict", "agent"), ("strict", "plan"),
                         ("light", "agent"), ("light", "plan")}),
    ))

register()
```

Guidance nudges honour the enforcement tier (`strict` / `light` / `off`) via `tiers` and are
suppressed when their name is in `agent.disabled_nudges` (the toggle panel / `/nudges`,
persisted in `<STATE_DIR>/preferences.json` — agent state, not a workspace extension).
Verification-layer nudges (`layer="verification"`) run at every level.

---

## Base prompt (general context)

Give MIMIR your own persona and domain knowledge, by ONE of:

1. set `MIMIR_SYSTEM_PROMPT_FILE=/abs/path/to/your_context.md`, or
2. drop `.mimir/system_prompt.md` in the workspace root.

Resolution order: `MIMIR_SYSTEM_PROMPT_FILE` → `.mimir/system_prompt.md` → built-in doctrine.

The base prompt has two halves, and the resolved file replaces **only the first**:

| half | sections | overridable |
|---|---|---|
| **doctrine** | identity, style, scope, workflow, reasoning | **yes** — your file replaces it wholesale |
| **core** | non-negotiables, latitude, tool results, discovery, editing, validation, running code, planning & todo | **no** — appended after your file, always |

A section is core if it is (a) a mechanical fact about MIMIR's own tools, which you have
no way of knowing, (b) an obligation the loop checks at runtime — every verification-layer
nudge and `needs_incomplete_finalization` — so dropping it would make the loop enforce a
rule the model was never told, or (c) a rule whose violation is not self-correcting. There
is no opt-out, for the same reason policy checks have none.

Practical consequence: write persona, codebase map, house rules and vocabulary. Do **not**
restate validation tiers, approval handling, checklist rules or edit-tool mechanics — that
duplicates text already in context, as a copy that goes stale. The dynamic memory / todo /
plan sections are still appended on top as usual. Skeleton example:
[`mimir/examples/system_prompt.md`](../mimir/examples/system_prompt.md).

---

## Where examples live

All examples live solely in [`mimir/examples/`](../mimir/examples/) (the single source of
truth), mirroring the `.mimir/` layout with a short `README.md` per extension type. Nothing
is copied into your workspace `.mimir/` — create the drop-in files there yourself using the
examples as templates.
