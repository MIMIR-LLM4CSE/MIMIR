# MIMIR Extension Detailed Reference

> **MIMIR docs** — [Overview](../README.md) · [Architecture](ARCHITECTURE.md) · [Setup](SETUP.md) · [Policy](POLICY.md) · [Client internals](CLIENT_DETAILED.md) · [Servers](SERVERS_DETAILED.md) · [Extension](EXTENSION_DETAILED.md) · [Plugins](PLUGINS_DETAILED.md)

The authoritative reference for the **VS Code extension frontend** — its layers, the
WebSocket message contract with the Python client, the React file map, and step-by-step
recipes for extending the UI. For installing and configuring the extension as a user, see
the [extension README](../mimir/vscode-extension/README.md) and [`SETUP.md`](SETUP.md) §6; for
the Python agent core it talks to, see [`CLIENT_DETAILED.md`](CLIENT_DETAILED.md).

## Layers

The VS Code extension lives in `mimir/vscode-extension/`. It has two independent layers:

| Layer | Path | Language | Role |
|-------|------|----------|------|
| Extension host | `src/` | TypeScript (Node.js) | Spawns the Python WS server, reads the endpoint's model list, bridges WebSocket ↔ webview postMessage |
| Webview (React) | `webview/src/` | TypeScript + React | Chat UI, approval cards, diff bars, session panel |

The host is built from components; `chatView.ts` decides when to attach, spawn or
reconnect and holds the others:

| Module | Owns |
|---|---|
| `extension.ts` | activation: the chat view, the `mimir-diff:` documents, the commands; `deactivate()` |
| `chatView.ts` | `MimirAgentViewProvider`: the webview, its message handlers, auto-connect and attach |
| `connection.ts` | `ServerConnection`: the socket, its retries by generation, what is queued before it opens, and a request the host itself puts to the server (`ask`, `dials`) |
| `localServer.ts` | `LocalServer`: the server this window is responsible for (spawned child, attached pid, detached flag), its log mirror, the start and stop commands (the stop asks the server over the window's socket when it reaches it, else signals) |
| `serverEnv.ts`, `selfUpdate.ts` | the interpreter and environment the server runs with; the shared site release |
| `serverRegistry.ts` | the server a workspace already has, read from its registry entry |
| `diskFull.ts` | telling a start that died of an exceeded quota or a full disk, from its log or a probe write |
| `modelProbe.ts`, `modelList.ts`, `directHttp.ts` | the model list of an endpoint, fetched past the editor's proxy |
| `workspaceFiles.ts`, `fileIndex.ts` | the "@" autocomplete's file list and its ranking |
| `notifications.ts` | native notifications while the chat is not in front of the user; `showToast`, which every MIMIR notification goes through, hides them after `mimir.notifications.duration` |
| `editors.ts`, `patch.ts`, `planPreview.ts` | opening files, diffs and patches; the plan panel |
| `endpoints.ts`, `endpointKeys.ts` | the endpoint remembered for unattended reconnects, and its API key |
| `serverChannel.ts` | the window's one "MIMIR Server" output channel |
| `webviewHtml.ts` | the chat webview's page, under a nonce-locked CSP |
| `shared/` | what the host and the webview both read: the default addresses, the frame ceiling |

After changing any file under `webview/src/` run:
```bash
cd mimir/vscode-extension
npm run deploy       # production bundle + install/update in VS Code
# or
npm run dev          # incremental rebuild on every save
```
The bundle is written to `dist/webview.js` which the extension host injects into the webview HTML.
`npm run deploy` then copies it over the installed extension; reload the VS Code window to
pick it up.

---

## Message flow

```
User types query
   │
   ▼
webview (React)  ──postMessage({type:"ws_send", payload:JSON})──▶  extension host (chatView.ts)
                                                                         │
                                                                         ▼
                                                                   Python server/main.py
                                                                         │  (WebSocket)
                                                                         ▼
                                                                   MimirAgent core
                                                                         │
                                                          streams token/status/approval/answer
                                                                         │
extension host ◀──postMessage({type:"ws", payload:JSON})────────────────┘
   │
   ▼
webview handleServerMessage() → React state update → render
```

Every Python→frontend message is a JSON object with a `type` field. The full set is the `ServerMessage` discriminated union in `webview/src/types/index.ts`; each message is declared in the family file it belongs to (`types/turn.ts`, `types/tools.ts`, …).

These message types never reach Python — the extension host answers them itself, before
any server exists:

| Message | Direction | Meaning |
|---|---|---|
| `get_config` | webview → host | Send the connect form its starting values |
| `config` | host → webview | Those values: `backend`, `vllmBaseUrl`, `rayBaseUrl`, `ollamaBaseUrl`, `anthropicModels`, `remembered` |
| `fetch_models` | webview → host | `{backend, baseUrl, apiKey?}` — read the model list from that endpoint |
| `models` | host → webview | `{backend, models, error?, key?}` — the result, or why it failed; `key` is what the endpoint said of an API key (`KeyState`), never the key |
| `connect` | webview → host | `{model, backend, baseUrl, apiKey?, remember?}` — start the WS server and attach; without `remember`, what is remembered is left alone |
| `auto_connect` | host → webview | `{backend, baseUrl, model}` — the host reconnected on its own; show "connecting" |
| `file_search` | webview → host | `{query}` — the workspace files matching what has been typed after an "@" |
| `file_results` | host → webview | `{query, files}` — the ranked workspace-relative paths, with the query they answer |

### The API key of an endpoint

`ModelProbe.list` finds out whether a vLLM or Ray Serve address needs a key by asking it for
its models: a 401 or 403 is a key missing, or the one sent refused. Any other answer without
a model list (an empty one, another status, a page that is not JSON) is `unclear`: some
gateways turn a request away without naming the key. The form opens its **API key** field on
all of these, and not when nothing answered. Both the form and the startup reconnect go
through it, with the key typed, else the one given for this address before
(`EndpointKeys.recall`), else the backend's variable (`API_KEY_ENV` in `shared/apiKey.ts`),
which names no address and is therefore sent only once a request without a key has been
refused. A gateway that lists its models to anyone and guards the chat alone is not
detected: export the variable there.

`EndpointKeys` gives a key back only for the backend and address it was given for, and the form
clears the field when either changes, so a key never follows the user to another host. The
key last connected with is held in memory for Reconnect; a remembered one is the secret
`mimir.rememberedEndpointKey` (`vscode.SecretStorage`, on the user's own machine under
Remote-SSH). The webview is told a key's state, never a stored key. The server receives it
in its environment, never on its command line or in the output channel.

### Remembering an address

The connect form's **Remember this address** checkbox is what makes MIMIR come back on
its own. Ticked, `connect` carries `remember: true` and the host stores
`{backend, baseUrl, model}` under `mimir.rememberedEndpoint` in `globalState` — an
address and a model name. The endpoint's API key, when it has one, goes to VS Code's secret
storage instead (see below). The Claude API key is never stored, which is why the checkbox
is hidden for the Anthropic backend. Unticking it and connecting forgets the stored address
and its key.

The extension activates on `onStartupFinished` and probes that entry there, once per
window, with the same `/v1/models` (or `/api/tags`) request the form makes, key and 30 s
timeout included. Only a reply starts the server; an address that doesn't answer — laptop off the
VPN, compute node released — leaves the user on the connect form, pre-filled with the
remembered values and nothing spawned. This is the one path that connects without a
click, and it stays deliberate: no probe, no server.

Probing at activation rather than at the first `resolveWebviewView` is what makes the
panel already connected when the user first opens it. It also means the socket can open
before any webview exists, and the `ready` frame the Python server sends on connect goes
to nobody. So the first view to resolve re-attaches — close the socket, connect again —
and is greeted with a fresh `ready`; `ServerConnection`'s close handler ignores a socket
it no longer holds, so the replaced one drives no retry. A startup connect also
keeps the "MIMIR Server" output channel closed instead of popping it over the editor.

The host starts the server from the extension's directory, never the workspace: `python -m`
puts the current directory first on `sys.path`, where a project's file named after a standard
module would run.
`--cwd` then moves it to the workspace. It is spawned without a shell (`serverArgs`): the
model name comes from the endpoint's own model list, which whoever listens on its port
writes, and each value reaches python as one argument whatever it holds. The log is a file
opened `0600` and handed to the child as its stdout and stderr. The extension declares
`untrustedWorkspaces` unsupported, so it stays off in Restricted Mode: a workspace's plugins and tool
servers under `.mimir/`, and `mimir.pythonPath`, run code by design, and that takes a trusted folder.
The server is told so (`MIMIR_WORKSPACE_TRUSTED=1`), and loads them without the
terminal's question (PLUGINS_DETAILED, *Workspace code is accepted first*).

The shared site release installs a newer `.vsix` and runs the interpreter its
`PYTHON_COMMAND` names; a file of either, or the directory holding it, that any user may
write is refused (`selfUpdate.writableByAnyone`), since whoever writes the release runs code
in every window of the site. The plan panel opens `http(s)` links only, loads no remote
image, and reads local images from the workspace and the plan's folder alone.

The host starts the server with `--port 0` and reads the address and the token from the
`<STATE_DIR>/server.json` it publishes, in the state directory the server's own environment resolves
(`mimir.server.env` included). `ServerConnection` presents the token on every connect, and a
401 stops the retries with a message naming `mimir.wsToken`; `tokenFor` gives a `mimir.wsUrl`
this workspace's token only when it dials that server on this machine. With `localhost`, the
server binds 127.0.0.1 and ::1 on two
different ports. The line names the literal address of one socket, never `localhost`, so
the host dials the port that socket owns. It names the IPv4 socket when there is one:
`no_proxy` rarely lists `::1`, and a client that honours the proxy variables sent
`ws://[::1]` to the corporate proxy, which closed the connection.

`fetch_models` runs in the host rather than in React because the webview's CSP allows
only `connect-src ws://localhost:*`; the fetch itself lives in `src/modelList.ts`
(`modelsUrl` / `parseModels` are pure and unit-tested in `src/modelList.test.ts`).

That request goes through `src/directHttp.ts`, which speaks HTTP/1.1 over a `net`/`tls`
socket instead of calling `http.get`. VS Code patches http/https in the extension host to
route through the proxy it resolves (`http.proxySupport`, `"override"` by default —
it replaces even an agent the caller passes). A corporate proxy has no route to a cluster
address: it accepts the CONNECT and holds it, so a proxied probe hangs until its own
deadline and the form reports "did not answer in time" about a server that answers in
under a second. `net`/`tls` are off that patch's path. It is the same posture the Python
side takes at every cluster call (`httpx.Client(trust_env=False)`, an opener with an empty `ProxyHandler`),
and any future host-side request to an endpoint belongs on `directGet` for that reason.
The deadline is 30 s: these endpoints are often slow to *answer*, not absent.

The model picker does not depend on that probe getting through. Once connected, the agent
server — which holds the address and the key — reports what its endpoint serves as a
`served_models` message (`_send_served_models`, off-thread so a slow endpoint never holds
the event loop), and the webview prefers it over the host's own answer.

The Python `ready` message then carries a `thinking` descriptor —
`{mechanism, levels, can_disable}` from `thinking_profile()` in
`client/config/models.py` — and `AgentSettings.buildScale()` turns it into the depth
control's rungs. The rungs are the served family's own (a token ladder for
`enable_thinking` models, the family's named effort levels otherwise), and the value
sent back is always a `THINKING_DEPTH` index, so the rest of the protocol is
unchanged.

There are two emission paths into the WS layer. Messages originated by the connection itself (session lifecycle, errors, todos, context-usage) are sent directly through its `Sender` or placed on the worker's `out_q`. Structured events originated by the **engine** (`notice` / `tool_call` / `tool_result` / `diff`, plus streamed `token` / `thinking`) flow through callbacks instead of stdout: `_run_query()` binds an `event_callback` (and the token callbacks) that put the event dict straight onto `out_q`, which the pool's `EventBus` drains and each connection's `EventRouter` forwards to its WebSocket. The engine calls `emit()` (`protocol/event_sink.py`); the CLI binds its own callback (`ui/cli/chat_session.print_event`), which words a notice and prints any other event as a JSON line. The `sys.stdout` router (`ui/ws/runtime.py`) is a catch-all for stray prints, sent as `output`.

**What MIMIR tells the user of is a notice, never a sentence.** The engine and the harness emit `{"type": "notice", "notice": <id>, ...fields}` (`protocol/notices.py`, whose `NOTICES` is the vocabulary): a reply cut at the output limit, a model call retried or given up, a call blocked by the mode or refused by the loop, a turn that ended early and what it left, a plan phase, what a context pass did, an attachment, an agent slot freed. The webview words it in `notices.ts` (`noticeCard`: the sentence, a tone, whether it is kept in the stored transcript, or `null` for one it does not show — a background run's ticks, which its row already draws, and the empty-turn diagnostic, which is for the log) and draws it as a command card with no command: a rule across the thread, or a warning with its rows. A notice it does not know is shown by its fields. Stray `output` is never read for its meaning: it only closes the bubble in progress (`noteActivity`). A sub-agent's activity log keeps a notice as data (`nt` rows), worded by the same table.

---

## Frontend file map

```
webview/src/
├── index.tsx                 ← React entry point
├── types/                    ← the shared TypeScript types by family (connection, settings, turn,
│                               tools, prompts, jobs, session, panels, editor, chat); index.ts
│                               holds the ServerMessage and ClientMessage unions and re-exports all
├── hooks/
│   ├── useWebSocket.ts       ← postMessage bridge; send(), connect(), createSession(), …
│   ├── useEndpoint.ts        ← the connection: socket state, endpoint, models, connect,
│   │                           rejoin, cancel
│   ├── useAgentSettings.ts   ← mode, reasoning depth, streaming, context, enforcement,
│   │                           temperature, approvals: each change sent as its command
│   ├── usePanels.ts          ← what the drawer's Sub-agents and Science tabs show, and
│   │                           their polling
│   ├── useComposer.ts        ← the message box: draft, "@" and "/" dropdowns, history,
│   │                           keys, what Enter sends
│   ├── useSessions.ts        ← the conversations: the list, the one on screen, the cards
│   │                           other ones raised, replay, journal positions
│   ├── useTranscriptSync.ts  ← handing the rendered chat to the server, at turn ends,
│   │                           at checkpoints and on demand
│   ├── useWorkspaceState.ts  ← the checklist, the batch review, the toggles, the context
│   │                           usage
│   ├── useUserQuestion.ts    ← the question a turn parks on, answered or expired
│   ├── useRewind.ts          ← editing a sent message: the bubble open, what going back
│   │                           undoes, the rewind and the query sent after it
│   ├── useApprovals.ts       ← answering approval cards, and the mode switch that answers
│   │                           the standing one
│   ├── useDisconnect.ts      ← leaving the server, asked first when work would end;
│   │                           detaching
│   ├── useThreadScroll.ts    ← where the chat pane is scrolled, and the run dock
│   ├── useElapsed.ts         ← ticking elapsed-time counter for a running turn
│   ├── useStickToBottom.ts   ← follow a pane's bottom while it streams, and let go when
│   │                           the reader scrolls up. Used by the transcript and by the
│   │                           live reasoning panel
│   ├── useRowChoice.ts       ← what the reader opened or closed in the steps of the thread
│   └── useOffscreenRows.ts   ← which tool rows have scrolled out of the thread, found by
│                               `data-tool-id`; what decides when the progress dock shows
├── state/
│   ├── chatState.ts          ← the chat state: every message, tool row and thinking block
│   │                           the transcript holds, and the actions that change it
│   ├── chatReducer.ts        ← the reducer: one table of handlers gathered from reducer/.
│   │                           It never mutates, which is what makes identity a valid
│   │                           change test
│   ├── reducer/              ← the handlers by family (turn, stream, tools, jobs,
│   │                           session), and the transcript and tool-row helpers they share
│   └── serverMessages.ts     ← routing a server message to the handler tables of the
│                               hooks that hold its state
├── App.tsx                   ← root component: wires the hooks, the reducer and the layout
│                               (EmptyState, ReconnectPanel, EndpointForm)
├── notices.ts                ← the notices worded as cards (`noticeCard`)
├── approvalSubject.ts        ← what an approval is about (`subjectOf`: the tool's `subject`
│                               arg role first) and whether it runs a shell (`isShell`, by kind)
└── components/
    ├── StatusBar.tsx          ← the line above the chat: the drawer's button, the
    │                            conversation's title, detaching, disconnecting,
    │                            a new one
    ├── DetachButton.tsx       ← keeps the run alive without this window, and says it is so
    ├── DisconnectPrompt.tsx  ← asked before disconnecting on work in flight
    ├── disconnectUtils.ts    ← which conversations that would abandon (unit-tested)
    ├── Composer.tsx           ← one card: the attachments, the message box, and under it
    │                            the mode, the approvals, the context, the settings, send
    ├── ModelSwitcher.tsx      ← the model, a choice when the endpoint serves several
    ├── modelName.ts          ← a model's name as shown: the last segment of its path
    ├── SettingsMenu.tsx       ← the composer's one settings button: a line per setting
    │                            with where it stands, each opening its view
    ├── ChatThread.tsx         ← the scrolling transcript
    ├── threadBlocks.ts        ← the transcript laid out as messages, rails of steps and
    │                            folded turns, and what a fold must not hide (unit-tested)
    ├── StepsFold.tsx          ← a finished turn's steps on one line, which opens on them
    ├── tokens.ts              ← how a step's tokens are written (unit-tested)
    ├── toolKinds.ts           ← a work family's word on its row and the tone of its dot
    ├── ChatMessage.tsx        ← one message (text / thinking / approval / tools / error)
    ├── MessageEditor.tsx      ← a sent message reopened for editing, and the card saying
    │                            what going back to it undoes (RewindConfirm)
    ├── MarkdownContent.tsx    ← markdown renderer used inside a message
    ├── mathDelimiters.ts      ← normalises LaTeX delimiters for remark-math
    ├── ThinkingPanel.tsx      ← collapsible reasoning block
    ├── StreamingStatus.tsx    ← the live "working…" indicator
    ├── ToolActivityList.tsx   ← the tool rows under a turn, a command's IN / OUT panel among them
    ├── CommandResult.tsx      ← the answer to a session command (`/memory list`), a line or a card
    ├── FileDiff.tsx           ← unified-diff renderer
    ├── diffUtils.ts           ← diff parsing helpers
    ├── ledgerUtils.ts         ← lifts the ledger block off an answer (unit-tested)
    ├── CompletionReport.tsx   ← the collapsed completion report
    ├── completionUtils.ts     ← its split/parse helpers — mirrors guardrails/workflow/completion.py
    ├── GlobalApprovalBar.tsx  ← approval banner (allow / always / deny), for sensitive
    │                            tools and out-of-workspace paths: one card per call,
    │                            listing every outside path it names
    ├── approvalUtils.ts      ← which approval mode answers for a card (unit-tested)
    ├── ForeignPromptStrip.tsx ← the cards other conversations wait on, above the chat
    ├── BatchReviewBar.tsx     ← the files changed and not yet kept, at the thread's end
    ├── batchUtils.ts         ← what a diff does to that list (unit-tested)
    ├── ApprovalSwitcher.tsx   ← approval-mode picker (manual / auto / all), beside the
    │                            mode rather than in the settings menu, since an auto mode
    │                            answers cards for the user
    ├── ModeSwitcher.tsx       ← mode button and picker; the active mode colours the chat
    ├── UserQuestion.tsx       ← a structured question the agent asked (elicitation)
    ├── questionUtils.ts      ← the question card as the panel holds it (unit-tested)
    ├── PlanBar.tsx            ← the plan in progress, one line above the composer
    ├── Drawer.tsx             ← the one drawer beside the chat: its tabs (History,
    │                            Sub-agents, Science), beside the chat or over it
    ├── drawerUtils.ts         ← where the drawer goes, and the History tab's days and
    │                            search (unit-tested)
    ├── SessionsPanel.tsx      ← the History tab: sessions by day, a search, switch /
    │                            rename / delete; each row shows a model-generated
    │                            one-sentence description, and a hand-picked rename wins
    │                            over it
    ├── TogglesPanel.tsx       ← the switches of the servers, the skills or the nudges
    ├── SubAgentsPanel.tsx     ← the Sub-agents tab: the sub-agents this session started,
    │                            one open at a time (its checklist's progress, its steps as
    │                            a timeline); opening a card is also what fetches its detail
    ├── subAgentLevels.ts      ← the rung a sub-agent may be given (unit-tested); read by
    │                            the settings menu, since it is an agent setting
    ├── subAgentPanelUtils.ts  ← what a sub-agent card says, by its state (unit-tested)
    ├── SciencePanel.tsx       ← the Science tab: each server's own section as a card,
    │                            nearest machine first
    ├── PanelGroups.tsx        ← a section's nested half, rendered without being read:
    │                            scheduler → kind of machine → what a probe found, with
    │                            the runs in flight as badges on the machine each is on
    ├── panelGroupUtils.ts     ← opening a row, and what a badge says (unit-tested)
    ├── PanelResizer.tsx       ← the grab edge of the drawer: its width is the reader's,
    │                            and remembered
    ├── panelWidthUtils.ts     ← clamping and storing that width (unit-tested)
    ├── Picker.tsx             ← a choice drawn like the other menus (a button and a
    │                            listbox, the keys a select has, a filter past 8): the
    │                            backend and the model to connect, the model in use
    ├── AgentSettings.tsx      ← the settings menu's views on the agent's settings
    ├── ConnectForm.tsx        ← connection form (backend · address · model)
    ├── ContextRing.tsx        ← context-window usage, the figure written past 70%
    ├── MentionAutocomplete.tsx / mentionUtils.ts   ← the `@` attach dropdown: the MCP
    │                            resources, then the workspace files the host ranked
    ├── MentionText.tsx / mentionHighlight.ts       ← the `@`-attachments of a sent
    │                            message, drawn as chips; a file one opens the file;
    │                            a `/skill` it invokes, a purple chip of its own
    ├── DraftHighlight.tsx     ← the mention and skill tints drawn behind the input's text
    ├── DraftAttachments.tsx   ← what the draft will attach, as chips above the input
    ├── historyUtils.ts       ← recalling sent messages with the arrows (unit-tested)
    ├── caretLine.ts          ← whether the caret is on the first or last line shown
    ├── icons.tsx             ← the line icons of the controls
    ├── SlashAutocomplete.tsx  / slashUtils.ts      ← the `/` command dropdown
    ├── subAgentUtils.ts       ← sub-agent row grouping
    ├── RunProgressDock.tsx    ← runs still going whose rows have scrolled away, as small
    │                            cards at the bottom-left of the thread
    ├── runDockUtils.ts        ← which runs are still in flight, across the live step and
    │                            the frozen transcript (unit-tested)
    ├── liveStreamUtils.ts     ← puts the turn in flight — prose, reasoning, tool rows,
    │                            and a message that landed mid-step such as a steer —
    │                            back in arrival order, for the live view and the freeze
    ├── transcriptUtils.ts     ← the transcript handed back to the server
    └── MimirIntro.tsx / MimirMark.tsx              ← brand assets injected by the host
```


### Chat input autocomplete ("@" and "/")

The chat textarea (`Composer`, driven by `useComposer`) drives two Copilot/Claude-style dropdowns that share the
same mechanics (a pure `detect*/filter*/apply*` helper module + a presentational
component + keyboard nav with `wrapIndex`):

- **"@" mentions** — attach MCP resources or workspace files/line-ranges as context.
  `mentionUtils.detectMentionQuery` fires whenever "@" starts a token (start of input or
  after whitespace), anywhere in the message. Picks insert `@name ` at the caret.
  The rows are the matching MCP resources first, then the matching workspace files
  (`mentionUtils.buildMentionItems`): a handful of resources against a repository's
  thousands of files, and a name shorthand like `@memory` is otherwise indistinguishable
  from a half-typed path. The file names come from the extension host — the webview has
  no filesystem and its CSP reaches nothing else: each keystroke inside a mention posts
  `file_search`, and the host answers `file_results` with the ranked paths
  (`src/fileIndex.ts`; one cached `findFiles` scan per window, dropped when a file
  appears or disappears). The reply echoes the query it answers, so one overtaken by
  further typing is dropped rather than listed under a narrower query.
- **"/" slash commands** — invoke a skill explicitly (e.g. `/debug-numerics …`).
  `slashUtils.detectSlashQuery` fires when "/" starts a word: at the start of the input
  the dropdown offers session commands and skills, anywhere else after whitespace skills
  alone (a "/" inside a word is a path). The backend loads every skill a query names
  this way (`client/query_engine/skill_invocation.py`), so the dropdown mirrors it; picks insert
  `/name ` where the slash was. A known `/name` is tinted purple in the draft and drawn as
  a purple chip in the sent message (`mentionHighlight.splitMentionSegments` with the
  skill names `useWorkspaceState.skillNames` builds, every skill, switched off or not),
  apart from the blue of an `@`-attachment.

Both are wired identically in `hooks/useComposer.ts`: `syncMention`/`syncSlash` (on change/select),
`pickMention`/`pickSlash`, and a shared `handleKeyDown` (Arrow/Enter/Tab/Esc) that routes
to whichever dropdown is open. Helper logic lives outside React so it is unit-tested with
vitest (`mentionUtils.test.ts`, `slashUtils.test.ts`, `fileIndex.test.ts`).

A mention is marked while it is still being typed, too. A `<textarea>` holds characters
and not elements, so nothing inside it can be coloured — and the input has to stay a
textarea, because the caret arithmetic behind both dropdowns, the history browse and the
steer path is `value` + `selectionStart`, which a contenteditable does not have. So
`DraftHighlight.tsx` draws the draft a second time in a div underneath, paints the
mentions there, and the textarea sits on top with a transparent background. The mirror
takes its box from the textarea's own `clientWidth`/`clientHeight` (a `ResizeObserver`
plus the scroll event keep them in step) because those exclude the scrollbar: a width
that disagrees by a pixel wraps a line early and slides every tint below it. Nothing is
rendered when the draft carries no mention.

A textarea's text cannot be clicked through to anything either, so `DraftAttachments.tsx`
lists the same mentions as chips above the input: a file one opens the file, "×" removes
the token from the draft (`mentionHighlight.removeMention`, which takes one flanking space
with it). The chips are derived from the text on every keystroke and own no state — the
message is the only record of what it attaches, so a hand-typed path and one picked from
the dropdown behave alike.

Once sent, the mentions are marked in the bubble rather than left in the prose: what was
attached is the part of a message the user comes back to, and as plain text it is the
hardest part to find again. `mentionHighlight.splitMentionSegments` re-reads the message
with the backend's own rule (`(?<!\S)@(\S+)`, trailing sentence punctuation peeled off)
and `MentionText.tsx` renders each mention as a chip. A file mention is a button: it
posts `open_file` with the attached line range, the same host handler the edit cards use,
so clicking it opens the file in an editor tab at those lines. A resource mention
(`@memory://all`) is marked the same way but is not a link — it addresses a server, not
a path.


---

## Where the panel's state lives

`App.tsx` wires the hooks and the reducer. Each hook owns its state and answers the server
messages about it through a handler table (`state/serverMessages.ts`); what no table answers
goes to the chat reducer, whose handlers are grouped by family in `state/reducer/`.

| Hook | Holds |
|---|---|
| `useEndpoint` | `connection`, `agentReady`, `model`, the endpoint addresses, `endpointModels`, `remembered`, `runningServer` |
| `useAgentSettings` | `agentMode`, `thinkingLevel`, `thinkingProfile`, `streaming`, `contextMode`, `enforcement`, `temperature`, `approvalMode` |
| `usePanels` | the sub-agents, `panelSections`, `panelPending`, `panelAgentReady`; told whether the Science tab is shown |
| `useComposer` | the draft, the `@` and `/` dropdowns, the sent-message history, the active editor chip |
| `useSessions` | `sessions`, `activeSessionId`, `sessionLoading`, the foreign cards, how far each journal has been rendered |
| `useTranscriptSync` | what the server was last sent of the transcript |
| `useWorkspaceState` | `todos`, `batchFiles`, the server, skill and nudge toggles, `contextUsage` |
| `useUserQuestion` | the question card the turn on screen is parked on |
| `useRewind` | the message being edited, the plan of what going back undoes, the edited text awaiting confirmation |
| `useDisconnect` | `detached`, the disconnect held while the user is asked |
| `useThreadScroll` | whether the pane follows the bottom, and the runs in the dock |

The chat reducer's state (`state/chatState.ts`):

| State variable | Type | Purpose |
|----------------|------|---------|
| `messages` | `ChatMessage[]` | Full chat history (persisted in memory across reconnects) |
| `draft` | `string` | Prose of the turn in flight, held **out** of `messages` until the loop accepts it. A turn is only an answer once it ends with no tool call and no guardrail sends the model back to work; streaming it straight into the transcript is what made a finished-looking answer appear and then vanish. Committed on the next step's cards, on an approval/diff/error, or superseded by `answer`; dropped on `nudge_injected`. The drop is now the backstop rather than the norm: the client holds a turn's prose off the wire entirely when a guardrail could still refuse it (see `DraftHold` in POLICY.md), so the draft mostly carries turns that will be kept. |
| `liveThinkingBlocks` | `ThinkingBlock[]` | Currently-streaming "Working…" blocks |
| `busy` | `boolean` | True while the agent is running (input disabled) |

---

## The look

One visual language across the panel, written once in `main.css`'s tokens: accents that
read on a light theme as on a dark one (`--ui-blue`, `--ui-violet`, `--ui-cyan`,
`--ui-coral`, `--ui-green`, `--ui-red`, `--ui-yellow`); surfaces and lines mixed from the
theme's own foreground (`--ui-card`, `--ui-hover`, `--ui-line`), so they follow whatever
theme VS Code has; rounder corners (`--radius-sm` to `--radius-xl`) and one easing
(`--ui-ease`). The menus are lifted and open with a short rise. The code map's tab has its
own sheet (`codemap/style.ts`) in the same language. A reader who asked the system for
reduced motion gets none of the motion.

The chat itself is flat, and colour means one of two things there:

- **The mode** (`--mode-accent`, from `data-mode`): blue for agent, red for plan, green for
  ask. The mode in force colours the mode's dot, the composer's focus, send and the plan's
  progress. A sent message keeps the mode it was sent in (`ChatMessage.mode`, stored with
  the transcript by both sides), so switching modes never recolours what was said; a
  message stored without one is neutral.
- **What a step does** (`data-tone` → `--step-tone`): cyan reads, violet thinks or
  delegates, yellow edits, coral runs or measures. Red is a failure's alone, with a ✕, and
  none of these is a mode's colour.

**A turn's steps are a rail**: tool calls, reasoning and edited files, a dot and a line
each, joined by a thin line; the step at work is a ring that beats. While the turn works,
the rail is open. Once it is over, `layoutThread` (`threadBlocks.ts`) folds its steps, with
the prose between them, into one line: how many, how many failures were retried, the last
verdict, the time, the tokens they cost the context (a sub-agent's own steps apart, since
they fill its context). Three things stay under the closed line, since a fold must not hide
them: a failure that no later call of the same tool made good, a last verdict other than
pass, and a job still running in the background. The answer, an approval card and what the
user said are never folded. This is how the transcript is drawn, not how it is stored.

**The composer is one card.** Under the text: the mode, the approvals, the model, the context ring,
the settings, and send or stop. Everything set once in a while is behind the one settings
button (`SettingsMenu`): the thinking depth, the context memory, the sub-agents,
the servers, the skills. Detaching (`DetachButton`, coloured while on) and disconnecting are
in the header, one click away, which stays when a question of the agent stands in for the composer.

---

## The drawer, and its width

One drawer sits beside the chat (`Drawer`), its tabs the session list (History), the
sub-agents and the scientific-computing sections (Science). `App` holds which tab is
shown, or none; the button at the left of the header opens the drawer on the tab it was
last on, or closes it, and counts the sub-agents at work. One drawer rather than one per view, so opening a second
view swaps the tab instead of adding a column the chat pays for.

It sits beside the chat while the chat keeps `CHAT_MIN_WIDTH` (420px) next to it
(`drawerDocks`), and over the chat otherwise, behind a scrim: in a narrow view (VS Code's
side bar, say) opening it never squeezes the conversation, and nothing has to be
resized to read either. Over the chat, a click on the scrim or Escape closes it; beside
it, Escape closes it from inside. Opening it slides it in, switching tabs fades the new
one in, and an opened card or row reveals its body; a reader who asked the system for
reduced motion gets none of it.

Its width is the reader's (`usePanelWidth("drawer")`, with a `PanelResizer` at its right
edge — drag, or arrow keys once focused, `shift` for a bigger step). It is clamped against
the live window (`clampPanelWidth`: a 240px floor, where its three tabs still read, and a
0.8-of-the-window ceiling, re-applied on resize) and stored in `localStorage`, once per drag
rather than once per move. During the drag the element is sized once per animation frame,
outside React; the chat's width is frozen and its pointer events are off until release,
and the release always cleans up.

The look is the whole panel's (see *The look* below): cards, an accent per tab and per
section (a glyph, a lit top edge), states as tinted pills, bars for what fills up. Text is never cut mid-word: a narrow drawer shows
one line with an ellipsis and the full text on hover; past 360px, values and titles wrap at
word boundaries, clamped to two lines, while labels stay on one. A sub-agent's task is
always two lines.

**History** groups the sessions by the day each was last touched (Today, Yesterday,
Earlier) and filters them as the reader types, on what a row shows and on its title
(`groupSessions`); Escape in the search clears it. A dot says what each conversation is
doing (running, waiting on you, queued), and the History tab itself carries a dot when
another conversation waits on the reader. **Sub-agents** counts those at work on its tab
and names each by its `title` (`taskTitle`: the caller's sentence about the call that
started it, else the task's first sentence cut at a word);
an opened card shows how far its checklist got as a bar, its steps as a timeline, and what
it was asked and handed back as Markdown cards folded to a few lines (**Show all** opens
one). An opened card scrolls past `min(60vh, 520px)`, as a delegating call's rows do in the
chat past `min(45vh, 360px)`, so neither takes the whole place.

---

## A long session

`ChatThread` renders the tail of the conversation, `THREAD_WINDOW_STEP` (120) messages at
a time, and grows by that much when the reader reaches the top or asks, anchored so
nothing jumps. The last user message is found in one pass rather than a scan per message,
which was quadratic in the history and paid on every render.

The end-of-turn transcript handed back to the server (`transcriptUtils.ts`) is sent whole
once per `epoch`, then as deltas: `order` names every stored message by id and `changed`
carries only the messages new or replaced since `base_rev`. A server that does not hold
that revision answers `transcript_resync`, and the next send is whole.

Loading a session advances the reducer's `seq` counter past every stamp the stored
messages carry. Restarted at 1 after a window reload, new live rows were stamped below
the last stored message, which then sorted as part of the step in flight and stuck
below it.


## Editing a sent message

A user bubble that opened a turn carries `opensTurn` and the id its query was sent under
(`startQuery` in `App.tsx` makes the id, the reducer's `submit_query` puts it on the
bubble). A double-click on it (or Enter once it has focus) opens `MessageEditor` in place
of the text; a deeper tint on hover is what says it can be. Selecting a word on the double-click is
prevented, since the editor replaces the text at once. Being edited, the bubble becomes a
card the width of the thread, ringed in the mode's colour: the text at the chat's size,
growing with it up to half the window, the keys under it, and everything after the message
in the thread dimmed (`.chat-thread > :has(.message-body--editing) ~ *`), since sending
removes it. The confirmation takes the same card. `useRewind` asks for
`rewind_preview` as the editor opens, so the plan is usually there by the time the edit
is. Sending the edit shows `RewindConfirm`: the files put back or removed,
the runs stopped, the turn in flight stopped, and the files left because someone else
changed them or no copy was kept. With nothing of that to show, the rewind goes without
asking. A refused rewind (the turn in flight did not stop) comes back as a `rewind_plan`
with a `reason`, shown on the card; nothing was changed. On `rewound` the panel replaces its transcript with the one the message carries
(a `session_loaded` of the same conversation would keep the longer copy on screen),
updates the checklist, and starts the edited query whatever it thought was running. The
server side is in docs/CLIENT_DETAILED.md, "Rewinding to a message".

---

## How to add a new server→frontend message type

1. **Define the interface** in the family file of `webview/src/types/` it belongs to:
   ```typescript
   export interface MyCustomMessage {
     type: "my_custom";
     value: number;
     label: string;
   }
   ```

2. **Add it to the `ServerMessage` union** in `types/index.ts`:
   ```typescript
   export type ServerMessage =
     | ReadyMessage
     | ...
     | MyCustomMessage;   // ← add here
   ```

3. **Handle it** in the handler table of the hook that holds the state it changes
   (`on` in `hooks/use*.ts`), typed by its `type`; a message no table answers goes to the
   chat reducer:
   ```typescript
   const on: ServerHandlers = useMemo(() => ({
     my_custom: (msg) => setMyState(msg.value),   // msg is MyCustomMessage here
   }), []);
   ```

4. **Emit it from Python**: a handler group sends it through its `Sender`, and the
   engine through `emit()`, which `EventRouter` (`connection/router.py`) forwards:
   ```python
   await self.out.send({"type": "my_custom", "value": 42, "label": "hello"})
   ```

---

## How to add a new client→server message type

1. **Define the interface** in the family file of `types/` it belongs to:
   ```typescript
   export interface MyActionMessage {
     type: "my_action";
     param: string;
   }
   ```

2. **Add it to the `ClientMessage` union** in `types/index.ts`:
   ```typescript
   export type ClientMessage =
     | QueryMessage
     | ...
     | MyActionMessage;
   ```

3. **Send it from a React component** with the typed `send()` from `useWebSocket`:
   ```typescript
   send({ type: "my_action", param: "foo" });
   ```
   A message for the extension host itself (open a file, connect) is a `HostMessage`
   (`src/shared/hostMessages.ts`, shared by both sides), posted with `vscodePostMessage`
   and answered from the host's handler table.

4. **Handle it in Python** (`mimir/client/ui/ws/connection/handlers/`): each handler
   group maps message types to its `on_<type>` methods in `MESSAGES`, and
   `Connection.handle()` dispatches on that table (no `if/elif` chain to edit):
   ```python
   # in the group's MESSAGES:
   "my_action": "on_my_action",

   async def on_my_action(self, msg: dict) -> None:
       param = msg.get("param", "")
       # do something
       await self.out.send(notice("my_notice", param=param))   # worded in notices.ts
   ```

---

## Verification ledger

The agent appends its machine-recorded verification ledger to the answer text, so
conversation history carries the evidence for the model's next turn (`POLICY.md` → Final
Answer Gating). The ledger is for the model, not the chat: `ChatMessage` splits the answer
on the ledger's `<!--mimir:ledger …-->` marker (`ledgerUtils.splitAnswerLedger`) and drops
the block, so the bubble shows the prose and the completion report alone. The stored answer
keeps it, and a session reloaded from disk splits again. The CLI still shows a one-line
summary (`chat_session.format_ledger_summary`, `/ledger` to expand).

---

## The scientific-computing panel

The drawer's Science tab. Each section is a card with its
glyph and a `summary` line under its title (the host and its CPU, the clusters and the
user's jobs, the bench and where it stands, the code's size), read folded or open. Its sections are the
states the servers publish (`mimir://<name>`, data of a versioned schema), drawn by
`webview/src/views/`: one adapter per schema words and lays it out (`machine`, `cluster`,
`architecture`, `bench`), the drawer's order is decided there (`orderSections`),
and a schema it does not know is shown by its fields (`generic`), which is what lets a
plugin server add a section with no change here. The sub-agent rung is not here: how far
delegation may go is an agent setting, and it sits in the settings menu beside
thinking depth and enforcement.

**Two asks, and they are not the same request.** Opening the drawer and the 20s timer
while it is open send `list_panel` with `build`; pressing `⟳` adds `refresh`. `refresh`
travels to each state as `refresh=1`, which is what makes the button read past the
server's own cache — the cluster's per-host digest is otherwise memoised for the life of the
server, so a cluster unreachable at startup would stay invisible. It is the reader's
button alone because it costs an `ssh` to every cluster; a drawer that re-probed each
time it was opened took seconds to say what it already knew. `build` starts the
conversation's agent when it has none: the sections come from MCP servers, a conversation
holds none until its first query, and without this the drawer was empty until something
had been asked of the model. The build is never awaited — the report goes out saying
`agent_ready: false`, the drawer says so, and the worker's own `ready` is the cue to ask
again. Until then the drawer keeps what it showed and lists no cluster from the registry
alone: a name nothing has read yet may not be a cluster at all.

The states are read all at once rather than in turn: they are owned by different
processes, and the slow ones are slow because they are waiting on a scheduler. The
drawer costs the longest of those waits, not their sum — the same reason the cluster's
state reaches every registered scheduler concurrently.

A section may be a tree as well as lines. `groups` is recursive
(`{id, label, value?, lines?, table?, meters?, nodes?, detail?, groups?, action?, call?, badges?}`, a
`table` being `{columns, rows}` of strings, drawn above the lines, and `meters` a bar per
part, `{label, used, total, caption, state?}`, drawn in the table's place when given) and
`PanelGroupList` renders any depth of it. The Cluster section is `views/cluster.ts`'s
reading of `mimir.cluster/1`: the schedulers this workspace reaches, the kinds of node on
each, and what a probe read on one of them, with the ids rows are kept open by
(`host:<name>`, `host:<name>/kinds`, the kind's own). A `call` (`{label, tool, args,
confirm}`) is a button run past the model once the reader confirms what `confirm` says,
worded here from the state's action (`forget`): the webview sends `panel_call` with the
tool and its arguments, and the client runs it on the owning server only if the last
report offered exactly that call (`panel_actions.offered_calls`), then serves the panel
again. `views/runs.placeRuns` puts a run's badge on its host's row and on any group under
it whose `nodes` name the run's node, at whatever depth. Only what the user can submit to is there: the
partitions `sinfo` lists without `--all` (hidden ones and those closed to the user's
groups are not), up, not root-only and open to one of the user's accounts
(`scontrol show partition`, `sacctmgr`), and the nodes in one of them; a node down,
drained, reserved or not responding is counted rather than offered, and a kind with none
in service is left out. A scheduler whose digest could not be read gets no row: a name
that never answered may not be a cluster at all. Each remote one offers **Forget this
cluster**, `cluster_schedulers(forget=…)`, which drops it from the registry with its digest,
the panel's cache of it and its node profiles; it comes back the next time a Slurm command
succeeds over ssh to it. The scheduler's row says what is free now — cores and GPUs no
job holds, a node whose memory is all allocated giving none — and opens onto a bar per
partition in service, in the site's order, filled by its busy nodes and warm once the
partition is full, its caption the figures of the partition's table row: `Idle nodes` (running no job / in service),
`Free CPUs` and `Free GPUs` (held by no job, the spare cores of partly used nodes
included, `–` where the partition has no GPU) and `Waiting`, the jobs `squeue` lists
for it over every user, pending on Resources or Priority (`?` when squeue did not
answer; where `PrivateData=jobs` lets the user see only their own jobs, a `waiting` line
says so). A `hidden` line names what was left out and why, and the kinds follow under a
`Machine types` heading, the roomiest first. A kind is labelled by where and what it is
(`gpu — 4× a100 · 64 CPUs · 503 GB`, two partitions then `+N`), its row valued by its
idle nodes, and opens onto what is free on it, partitions, node names, cpu,
`gpu memory` and features. `gpu memory` is per GPU from a probe, or said to be unknown
until one runs, since Slurm's gres never carries it. The room is read again every 30 s at most; the hardware stays the digest's. Everything starts collapsed — a workspace reaching
three clusters would otherwise open onto a page of
machines. Which rows are open lives in `SciencePanel`, keyed on the servers' own ids so
the answer survives a refresh; native `<details>` would lose it, since the drawer
re-renders on every `panel_report`.

**A section may draw a curve.** A section answering a `chart` (the Bench section)
gets `PanelCurve` at its head: the best value large, its change over the baseline as a
pill (green when it goes the way the goal points, with the factor won), tried and kept;
then every run in the order it settled — kept filled in the section's accent, not kept
hollow, another machine's dashed, a run that measured nothing a red ✕ on the floor —
the best so far as a step line from the dashed baseline, the room won between them
shaded. The best measured again is a dashed line across the plot, a solid one when it was
under a new configuration. Hovering a run's column reads it out below the plot (number, axis, value, how it
went); otherwise the latest run is read out. The plot takes the drawer's width from a
`ResizeObserver`, so its marks stay round. The client passes `chart` through unread. Until a campaign holds a trial, the Bench section draws the last campaign's curve (`previous`) under a "last campaign" line, and a setup that failed since says where in its state line and why in its detail.

**A section may offer a pick.** A section with a `choice` (`{label, value, options}`,
`PanelChoice`) gets a selector at its head: the Bench section offers the workspace's
benches when there are two or more (`""` asks for a pick; no trial moves it). The pick is
the reader's: `usePanels` keeps it per section (`choosePanel`, in `localStorage` across
reloads) and sends it with every `list_panel` as the state's read (`readsFor`: the Bench
pick is `reads.bench.pick`); the client keeps the last reads for the reports it serves on
its own. The state echoes the bench it follows as `selected` (the pick, else the only
bench, else the only one with an open campaign) and draws its trials, the baseline first,
a trial running on a scheduler said as such, and the disk the bench takes, marked once past
the size its answers warn at.

**A section may offer a view.** A section with `open: "code_map"` (the Architecture
section) may also send a small `map` of it — components and the links between them —
which `PanelMiniMap` draws in the section: cards in bands by tier, highest first, the
links traced over them once placed (red for one carrying a rule break), ✕ and ↻ counts on
each card; a card opens the full map on its component (`focus`, carried from the click
through `show_code_map` to the tab), which the tab selects as it does a band clicked on
the map: its modules and their neighbours stand out, and the side pane shows the
component — tier, build links, time, rule breaks, cycles, modules, the components it
depends on and is used by. The section gets an "Open map" button: the webview has the host open the tab at once
(`open_code_map`), which says it is mapping the code, and sends `code_map` over the socket;
the server answers the map whole, and the webview hands it to the host as `show_code_map`.
`codeMapView.ts` draws it in one editor tab, its own bundle (`dist/codemap.js`, from
`webview/src/codemap/`, plain TypeScript; `codemap/index.ts` holds the tab's state and draws, `codemap/layout.ts` places the boxes and curves, `codemap/svgText.ts` fits names to a box, `codemap/format.ts` escapes and writes the percentages for every part): the modules in bands, one per component
stacked by tier, every dependency between them coloured by kind (grey, a binding across
languages in cyan, paler when only by name, a rule break red with ✕, a module cycle
purple), the selection beside. The columns follow the tab's width, each box widening to fill
what is left, so the map reaches the side pane at any size. A name in a list selects it on
the map after a short wait; a double-click (or a Ctrl/Cmd-click) opens the file at the line
through `openFile` (by the map's absolute `root` when that path exists here,
relative to the open folder otherwise); ⟳ asks the server to map the code again (a
scan of the tree, each file re-read when its mtime or size moved, and the session's steps;
no model call). While it runs the button turns and the header says *mapping the code…*;
the answer sets *mapped at* with the time, and an answer with no map (no agent connected:
`code_map_unavailable`, relayed by the host) or none within a minute is said there. The components the map flags as
tests are folded away until **Tests** is pressed: they depend on everything, and their
edges would bury the code's own architecture.

When the workspace has a bench with trials, the tab opens with its campaign across the top
(`codemap/session.ts`), from the lab's state `bench.map`: a chart drawn to the strip's
width, with the metric's axis, the baseline dashed, the best value as the campaign went,
and a dot per trial (filled green when kept, hollow when ruled out, ringed when shown, its
note and metric in its tooltip); under it a chip per trial with its change against the
incumbent; and **This step / Since baseline**.
A dot or a chip shows that step. On the map, the files a step changed outline their
modules in green (paler for earlier kept steps), a pill names the step and its delta,
the dependencies it added are green and the ones it removed long grey dashes. The
dependencies drawn are today's code; the marks are what the step's own snapshot changed.
← → move through the steps. When the trials were profiled (`lab_profile`), each module carries a coral bar,
its share of the baseline's time from the profile of the step shown (else of the last
kept step before it, else of the baseline, always named), hatched where a kept step saved
time against the profile it improved on. When the profile kept its functions, the header's
**Functions** toggle (kept in the tab's state) lists each module's three costliest under its
bars, by their own time, the boxes growing by the rows the fullest needs (`fnRowsOnMap`),
not at all when no function of the map's files took time, the legend then naming the
files the time went to; the side pane lists them always —
over the whole code, and for the module or file selected — a double-click opening one at
its line. The card lists where the step's time goes, its costliest functions too, or
offers **Profile the code as it is now** on the latest step when the state offers a
`profile`, which asks the agent (see *What the map asks* below). Its MIMIR skin follows the VS Code
theme, the Light one is fixed, and the choice is kept in the tab's state. The MIMIR skin is
the night page of the harness map (its glows and faint grid), the side pane's cards glass
with a lit edge in their part's colour, the actions in the ribbon's blue to violet; the
Light skin has the same shapes on a white page.

**What the map asks.** The tab words no request to the agent. The steps' state offers
prompts as actions, `{id, prompt, args}` (`codemap/asks.ts`): `request`, `profile` and
`merge` at its top, `try` and `drop` on a request, `merge` on a forecast with its benches.
A button carries its offer (`askAttr`), the reader's args added under the ones the server
fixed; the tab posts `prompt` to the host, which forwards `panel_prompt {name, args}` to
the harness. The harness asks only a prompt a state offered, every fixed arg unchanged,
gets its text from the server (`prompts/get`) and sends `prompt_text`, which the chat
sends as the user's own message, in agent mode whatever it was in (a study profiles and
measures too). The button then says it asked.

**R&D requests.** The tab puts a request to the agent on part of the code: a numerical
method, an algorithm, external code to bring in, parallelism, data layout, precision, or
an analysis and refactor of the architecture. **New request…** in the detail of a
component, module or file, and **Analyse the architecture** there or in the header (the
whole code), open a form at the top of the side pane (`codemap/request.ts`,
`codemap/requestView.ts`): **Study** (read and propose, no edit) or **Try** (implement and
measure), the kind, the targets, the idea, the
variants (each measured from the same start), a source for external code, constraints.
A target is added by Shift+click (a band or a module on the map, a file or function in the
pane), by the form's file search, or by a tier's button; the targets' costliest functions
are offered. The file search (`codemap/targetSearch.ts`) lists the workspace's files as the
chat's "@" does: the tab's `file_search` goes to the host's one `WorkspaceFiles`
(`MapActions.files`) and its `file_results` echoes the query, so a file off the map
(a header, an input deck) can be a target; its row in a request opens it. A **Tier** button
takes all the tier's components in as `component` targets, and takes them off again when
they are all there: a band is a component, and a tier may hold several.
A refactor's form lists what the map finds in its scope: module cycles, rule breaks, the
most coupled modules. Opening the form brings it into view when it is out of sight (a narrow tab stacks the
pane under the map), pulses it once and puts the cursor in its idea; the header's button
stays pressed while the whole code's analysis is open. The draft is kept in the tab's state. **Send to the agent** asks the state's `request`
offer (and is disabled while there is none) with the draft as its args (`request.requestArgs`: each target with its share of the
baseline's time, a refactor's findings): the server's message has the agent record it with
`lab_map(op='open', token=…)` and follow the lab-map skill (with no bench for the code, the
bench skill first), every tool with its own approval. The tab writes nothing itself.

The requests come back with the campaign's steps (`session.requests`), a trial belonging
to one when its note heads with its tag (`[R3]`, `[R3.2]` for a variant). A **Requests**
section heads the pane (those sent and not yet recorded marked *sent*, by their token);
a request opens on its status and its variants side by side against the start, a row
selecting its step. What the agent found is its answer in the chat, not a copy in the map:
**See the study in the chat** posts `reveal_in_chat` to the host, which brings the chat
forward and sends it `reveal_request` with the request's token and conversation (recorded
when it was opened); the chat switches to that conversation if needed and scrolls to the
agent's last answer in the turn the request's message opened, marking it a moment.
**Try it** and **Drop** are the request's own offers (`try` for a proposed study, `drop`
for one at work), the request's id fixed by the server. Each module a request targets carries an `R3` pill coloured by
status, and the strip's chips name a step's request (`R3.2`).

**The tab follows the bench on its own.** A bench or lab tool that writes what the map
draws says so (`state.announces`: a trial settled, a profile taken, a request recorded, a
merge moved; a status poll while a trial goes says nothing), as MCP's
`notifications/resources/updated` naming the state. The harness passes the names on
(`state_changed`), the chat's `usePanels` sends the host `code_map_stale` when the map's
own states are among them (`codeMapStale`), and an open tab maps the code again with its
own pick of bench, as ⟳ does and saying so; an open drawer reads the states it draws again.
A sub-agent's servers are its own: its trial says nothing to this window (a detached one
not even to its parent), so the open tab also watches the bench store it draws, under
MIMIR's state and outside the workspace (`STORE_FILES` under the answer's `store`: the
campaigns' ledgers, the lab's profiles, `requests.json` and `merge.json`), and calls
`codeMapStale` when one is written. A burst of calls is one re-map (1.5 s), a tab out of
sight waits until it is seen, and no event, no scan: nothing polls. The host answers a
refresh without revealing the tab, so nothing takes the focus. An edit to the code outside
a trial is not one of these: ⟳ maps it.

With more than one bench, a picker in the header chooses whose steps are drawn
(`picker.ts`, the list's HTML and the `Picker` that holds the pick, the ticks and the
answer's benches): a list grouped as running, merges and closed (a bench whose campaign
ended, with how), each line with its trials and its gain so far, from the answer's `benches_meta`; a merge's line, and the button while it is picked, say what it merges
("of solver.a + solver.b"). A click on a name draws that bench alone, "Every bench,
together" draws them all, and two ticks or more draw the ticked ones together. The box on
"Every bench" ticks or unticks them all, the one on a group's title that group's
(half-ticked when some are). The button keeps one width and sits last in the header, and
the list keeps its scroll as it is rebuilt: a tick moves nothing under the cursor. Escape
and a click outside close the list, the arrows move through it. The pick (`""`, a name,
`*`, or the ticked names joined by commas) is kept in the tab's state and sent with its
`refresh` (`bench`, `combined` or `benches`), which the host forwards on the `code_map`
message; it never moves what the agent works on. **Merge** under the list, with two
benches ticked or more, asks the state's `merge` offer with the ticked benches
(`PickerHost.merge`): the server's message has the agent plan the merge with
`lab_merge(op='plan')` and follow the lab-merge skill, each fork's kept edit put on the
bench it was forked from and measured as a trial of its own; what cannot be merged is the
agent's to say.

**Other trees.** A bench lives in its root, wherever that is (a sub-agent's copy, a copy on
a shared filesystem, another project). Under the benches the picker lists the trees the
answer offers (`trees`: the workspace's, by name, and every one holding benches, with
their names); a click moves the map there (`Picker.leave`), its code and its benches: the
tree is kept in the tab's state with the pick and sent as `root` with every `refresh`, and
the button names it beside the pick. An answer drawing another tree than the one asked for
is asked again once, as a pick is; a tree that can no longer be mapped (`unmapped`) takes
the tab back to the workspace's. The picker shows as soon as there is another tree, even
with one bench or none here.
Above the strip, `merge.ts` draws a merge: each fork's gain alone, the files two of them
share as arcs (a conflict dashed red until it is resolved, then green with its resolution
in its tooltip), and the whole: the bench's gain once every kept edit is measured. While
it runs, the summary says where it stands (merging n of m, the conflict it stopped on, the
question it waits on); measured, which forks lost gain in the merge and which were taken
back out. A fork measured in the merge carries its gain there beside its gain alone
(`kernels`, over every case), its box coloured by how they compare. For benches ticked and not merged it draws the server's `forecast` the same way,
unmeasured, with the files they share and its own **Merge** for every bench ticked; a
bench that kept nothing beyond its baseline is named as refused. Its title names the
benches ("Merge of solver.a + solver.b"). A merge has no step until a trial measures it:
until then the map outlines the files of the forks merged so far, and fainter those still
to merge (`mergeFiles` in `merge.ts`). The legend names only what the graph draws. The tab
watches `merge.json` with the ledgers (`STORE_FILES`), so a conflict, its resolution or a
pause in a sub-agent's merge shows at once. An answer that holds other steps than the pick
(the drawer's **Open map** asks for the latest bench's) is asked again once with the pick.
Every bench at once lays the steps out in the order they settled, each named with its bench
and valued as a multiple of its bench's baseline: the strip draws the dots without a
best-so-far line and sums up each bench apart, and **Since baseline** marks every bench's
kept changes together.

A redraw (⟳, a re-map, a pick) keeps the page where it was scrolled, the map and the
charts sideways and the pane's lists while their selection stays (`keepScroll`): the map
is built aside and swapped in whole, so the page never holds an empty one. The strip and
the merge graph keep their least width and scroll sideways in a narrow tab.

**Badges are the runs, on the machines they are running on.** The client sends the runs
its watchers hold as they are, and the webview places them (`views/runs.placeRuns`) on
the rows the states drew: what a cluster is made of came from a server, what runs on it
from this client. They include the runs of the sub-agents still working, read from the
`runs.json` each child's watcher writes (`session.store.subagent_runs`; read-only, so
none offers Cancel), a run the parent's watcher already holds being listed once. A badge
names the partition then the node (`gpu · gpu007`; a queued job, its partition and id),
in the colour of whoever launched it — blue for the conversation, purple for a
sub-agent — tinted and pulsing while it runs. A folded section counts its runs on its
title, one pill per origin in the same colours (`sectionRunCounts`; a run badged on its
host and on its node kind counts once). The sections the reader folds stay folded when the drawer
opens again and across reloads of the window (`mimir.scienceFolded` in the webview's
storage, `readStoredRecord`). A badge opens as a row *inside* the tree showing
the job id or pid, the command, its state and phase, its partition and nodes, how long
it has been going, and which agent launched it — a tooltip would be unreachable by
keyboard and too small for a command line.

**An action asks; it does not act.** A node kind nothing has been probed on carries the
request that would fix it, in words the *server* wrote — it is the end that knows the
scheduler and the partition, which keeps tool names out of the webview entirely. The
click confirms, then puts that sentence into the conversation as the user's own turn
(`sendPrompt`, the same path the input box uses), so whatever tool the model reaches for
goes through the approval that tool already requires. A panel button must not become a
second way to start an irreversible call.

## The terminal panel of a running command

| Event | What it carries | What the row shows |
| --- | --- | --- |
| `tool_call` | `exec: {command, stdout: "", stderr: ""}` | IN, with OUT waiting |
| `tool_result` | the full `exec` | IN and OUT |

A command's output only exists once it has finished. Building the panel from the
result alone therefore put the whole thing on screen at the end, and until then the
user watched a spinner that never said what was running. So `query_engine/dispatch/` sends the
IN half on the `tool_call` event: the command, with empty streams. The reducer stores
it on the row like any other `exec`, the row opens on it, and the result replaces it
with the complete panel.

Which calls get one is read off the registry, not off a tool name: the capability is
`CODE_EXEC`. The result preview can recognise an exec by the shape of its payload,
but at call time there is no payload yet, and a non-exec tool carrying a
`command`-ish argument would otherwise grow a terminal panel of its own.

Two details follow from a panel that exists before its output. `ExecOutput` takes a
`pending` flag — empty output under a finished run is the fact "(no output)", under a
live one it is simply not in yet — and a `tool_result` with no `exec` of its own (a
failure, say) keeps the command already on the row rather than erasing it.

An approval card freezes the step in flight, but the call it asks about has not run: its
row stays `running` in the transcript (`flushLive`, `parked`) until its result lands. If
none ever does, whatever ends the turn settles it (`settleRows`), and a stored transcript
never holds a running row.

---

## What a tool row says

| Slot | Comes from | How it reads |
| --- | --- | --- |
| dot | `kind`, via `KIND_TONES` (`components/toolKinds.ts`) | a colour per kind of effect; a red ✕ on a failure |
| family | `kind`, capitalised (`labelForKind`) | `--fg`, medium weight, never truncated |
| description | `doing`, written by the model per call | `--fg-dim`, the elastic slot |
| detail | the call's salient argument (`tool_arg_preview`) | `--fg-dim`, mono, yields first |
| time, tokens | `duration_ms` of the result, then `tool_tokens` | in the tail; a narrow pane drops the detail before them, unless it opens a file |

Both of the first two come from **one** declared fact. A server names its tool's family
of work in its own declaration — `tool_caps(kind="edit")`, vocabulary in
`shared/capabilities.py` — and the row shows that word and takes the tone of its dot from
it, so the two cannot disagree, and the reducer keys on no tool name. A
tool that declares no
family gets one derived from its capabilities (`kind_for`), so a third-party server
still lands on a sensible tone without the client knowing anything about it.

The declared value is lower case — that is what the servers write, the wire carries and
the tone table is keyed on — and the row writes it with a capital: `Bash`, `Code intel`.
The first letter only, since a family is a phrase in sentence case and not a title, with
`KIND_LABELS` holding the one brand whose capital is not its first letter (`GitHub`).

The tone is **derived at render time** and never stored on the row: it is a function of
the family, and a second copy could only go stale.

The description is the model's own sentence about **this** call, under 15 words, and it
is the only part of the row that knows *why* the call is happening. It arrives as a
`doing` argument the client adds to every tool's schema (`_schema_for_model`) and the
dispatcher strips before the call runs — so no server declares it and none receives it.
Stripped *before the dedup key*, too: two identical calls with reworded descriptions are
one call, and left in the arguments they would walk past the repeat guards.

Beside it sits the call's **salient argument** — the url it is reaching, the job id it
is cancelling, the verdict it is recording, the file it is reading. The description says
what the call is for and this says what it is for *on*, so they are two facts rather than
two renderings of one. It is computed server-side by `tool_arg_preview` from argument
*names* in priority order: a command or code body, a search pattern, a url, an
`owner`+`repo` pair (which takes the path with it — `ci.yml` alone does not say which
repository the call reached into), a path, then the object keys (`verdict`, `query`,
`expression`, `name`, `job_id`, `packages`, …) and `op` last, since an op selects an
action and the description already carries that half. Of the 71 tools, 13 show nothing:
seven take no arguments at all, and the rest carry only a payload — a plan's text, a
json body — which the description describes better than an excerpt would.

It is dropped in two cases: when the model's own description already names it
(`dedup_row_detail`, server-side), and when the row's panel says it in full — the command of
an exec row, open or closed, and the expression under its typeset equation. A closed exec row
still names its command in the head's tooltip.

A row is one line until it is opened, with two exceptions: a typeset calculation, and the
thread's **latest command**, whose IN / OUT panel is open from the call on and closes when the
next command takes its place. `latestExecId` (`threadBlocks.ts`) picks it across the frozen
messages and the step in flight, a sub-agent's own commands apart. Which row is open is
derived at render, and a click overrides it. The thread remembers the clicks of the
conversation on screen (`useRowChoice`), on a row, a reasoning block or an edited file alike,
since a step is drawn anew when it ends.

A failed row adds a line under itself with the first line of its error.

Visually the slot is subordinate on every axis: dimmer, monospaced, capped at 38% of the
line, and `flex-shrink: 3` against the description's `1`, so it is the first thing to
give way when the pane narrows. Nothing on the row can wrap to a second line — the head
sets no `flex-wrap` and every text span is `white-space: nowrap` — so an over-long value
is cut with an ellipsis, and it carries its untruncated text in its own `title`. The
head's tooltip says what was called; this one says what it was called on.

The model will sometimes omit the description, a third-party tool's row has none, and a
transcript recorded before any of this existed has neither field. Then the **derived
label takes the slot**. Leaving the family alone there was tried first and is too coarse
to read: four tools answer to `Todo`, so a bare `Todo` row gave no way to tell a
checklist being written from one being read. The label is the one thing that always says
which call it was, and it is already on the wire. It is matched for duplication the same
way a description is, so a row does not say "Recording the plan: refonte des lignes" and
then "refonte des lignes" again.

The derived label (`"Reading file: x.py"`, from the `label` template) is still on the
wire and still used: it is the row's tooltip and `aria-label`, and approval cards and
policy messages are written from it. It is not what the row says.

---

## Clickable file names in the tool rows

| Event | What it carries | What the row shows |
| --- | --- | --- |
| `tool_result`, `ok: true` | `target: {path, name, line?, end_line?}` | the file name, underlined on hover |
| `tool_result`, `ok: false` | no `target` | the file name, as plain text |

A row shows the file name alone. So the server sends the full path on the result,
next to the name the row shows. `file_target.py` finds the path by argument name
(the `path` role, or else `path` / `filepath` / `file`), never by tool name. It adds
the lines from the result: `new_start_line` / `new_end_line` for an edit, and
`start_line` / `end_line` for a read.

The target is sent only for a call that succeeded on an existing file. A failed
read or edit says nothing reliable about the file. A running row has no link yet
either, because a write in progress may not have created its file.

A click on the name posts `open_file` with `line` and `end_line`. The extension
opens the file and selects those lines, clamped to the file as it is now. A
sub-agent's rows carry the target too, under the wire key `f`.

The row head does not use `disabled`: a disabled button drops the clicks of what it
holds, so the link inside would never fire. It uses `aria-disabled` instead.

---

## Moving a running command to the background

A tool row in `ToolActivityList.tsx` carries one control that talks to the server:
while a row is `running` and the server marked it `divertible` (the `divertible`
capability, read off the tool registry in `query_engine/dispatch/` — the webview never learns
which tool is a shell), an icon appears beside the head on hover or focus. It sends
`{type: "divert_to_background", id}`; the sentence lives in the tooltip, since the row
is already a dense line.

The click deliberately does **not** reach the model. The agent thread is parked
awaiting that very tool call, and a steer is only drained at a step boundary, so an
instruction routed that way would arrive after the run it meant to divert had ended.
`TurnHandlers.on_divert_to_background` serves it on the WS loop: it resolves the id to the
row's tool name, which is the run channel that tool's server publishes under, and
writes a request there for the wait loop to consume on its next tick
(`SERVERS_DETAILED.md` → *Detached runs*). The name is resolved on the client for the
same reason the webview never sees one — it sends the row, not a tool.

What comes back is an ordinary `tool_result`. A shell run's carries an `exec` with
`running: true`, a `job_key` and the output so far, but no `returncode`, because the
run has not produced one. A run with nothing to preview — an optimization run prints
to no terminal pane — carries none of that, so a separate `tool_backgrounded` follows
with the `job_key`, sent only once a watcher has actually taken the job. Either way the
reducer marks the row `background`, and `job_complete` later finds it by `exec.job_key`
**or** `jobKey` and settles it with how the run really ended, live or already frozen
into a `kind:"tools"` message.

---

## Showing what a long run is doing

A call that blocks the turn for twenty minutes cannot report on itself: it does not
answer until it is over. Two events fill the gap, and they are the two halves of one
run's life. While the call blocks, the connection polls the run channel once a second and
sends `tool_progress {id, phase, percent}`. Once the run is detached, the watcher's own
status poll is the only thing still asking, and it sends `job_progress {job_key, phase,
percent}`. Neither is written to the transcript — they describe a moment, and a watcher
ticking for an hour would otherwise fill the record with "still building".

The phase text is authored server-side and rendered without being interpreted, like a
tool's `label` template. `percent` is present only when the work counts itself (a
compiler's own output); absent means *this phase does not say*, never zero — so the bar
disappears at the end of the build rather than freezing at 98% for the rest of the run.

The row shows the phase beside the elapsed time, with the shared `.streaming-dots` to
say it is still going, and draws the percentage as a translucent overlay across
`.tool-row-line`. An overlay, because the head is a button that paints its own hover
background in shorthand — anything behind it would vanish under the cursor — and
because a bar on a line of its own would add height to every running row and take it
back at the moment the run settles.

When such a row scrolls out of the thread, `RunProgressDock` puts it back as a small
card at the bottom-left, over the thread and clear of the composer. `useOffscreenRows`
decides that with an `IntersectionObserver` rooted on `.chat-thread`, finding rows by
`data-tool-id` — an attribute rather than a ref, because a row moves from the live list
into a frozen message mid-run and that replaces its element. A card needs a *live*
phase, not just a `background` status: a reloaded session brings back rows whose
watchers died with the process that wrote the file, and requiring evidence means such a
row shows a card only once something reports on it again. Clicking a card scrolls back
to its row. A card has no close button, because it is there only while both facts
hold and leaves when either stops; **Hide** folds the whole dock to one line that
counts the runs ("2 running · Show"), and it stays folded for the runs that follow
until that line is clicked.

---

## How to add a new chat card kind

Chat messages are rendered by `ChatMessage.tsx` based on `msg.kind`. To add a new visual card:

1. **Add the kind** to the `MessageKind` union in `types/chat.ts`:
   ```typescript
   export type MessageKind = "text" | "status" | ... | "my_card";
   ```

2. **Add any extra fields** to `ChatMessage` in `types/chat.ts`:
   ```typescript
   export interface ChatMessage {
     ...
     myCardData?: { title: string; value: number };
   }
   ```

3. **Render it** in `ChatMessage.tsx`:
   ```tsx
   if (msg.kind === "my_card") {
     return (
       <div className="my-card">
         <strong>{msg.myCardData?.title}</strong>: {msg.myCardData?.value}
       </div>
     );
   }
   ```

4. **Put it into `messages`** with a reducer handler, in the family of `state/reducer/`
   it belongs to:
   ```typescript
   my_custom: (state, action, makeId) => ({
     ...state,
     messages: [
       ...state.messages,
       { id: makeId(), role: "agent", kind: "my_card", myCardData: { title: action.label, value: action.value } },
     ],
   }),
   ```

---

## Worked examples

### Example 1 — Change the default collapsed state of a component

`BatchReviewBar.tsx` — its list of files open by default instead of collapsed:
```tsx
// Before
const [expanded, setExpanded] = useState(false);
// After
const [expanded, setExpanded] = useState(true);
```

### Example 2 — Give a new tool category its colour on the rail

A step's dot is coloured from the *work family* its server declares, never from the
tool's name — so a new category is one entry in `components/toolKinds.ts`:
```tsx
export const KIND_TONES: Record<string, StepTone> = {
  // ...
  benchmark: "run",   // ← add this
};
```
Then declare the family on the tools that belong to it, server-side, and add it to
`TOOL_KINDS` in `shared/capabilities.py`:
```python
@mcp.tool(**tool_caps(kind="benchmark", caps=[CODE_EXEC], label="Benchmarking {target}"))
```
The declared word is both what the row shows and what its dot is coloured from, so the
two cannot disagree. A family with no tone still renders — its word, with a neutral
dot — and `mimir/tests/test_phase_b_servers.py` fails if a tool declares none at all.

### Example 3 — Word a new notice, or leave one unshown

`notices.ts`, in `WORDING`: one entry per notice id, returning the card or `null`.
```typescript
my_notice: (f) => quiet(`Did ${s(f.param)}`),
noisy_notice: () => null,   // in the log, not in the thread
```
The id is added to `protocol/notices.NOTICES` with its fields and worded for the
terminal in `ui/cli/notices._WORDS`; `mimir/tests/test_notices.py` fails while one of the
three lacks it.

### Example 4 — Add a badge to the approval card showing the affected file count

`GlobalApprovalBar.tsx`, inside the header `<div>` (one banner carries the whole call,
every file of it):
```tsx
{diffs.length > 0 && (
  <span className="ida-file-count">{diffs.length} file{diffs.length > 1 ? "s" : ""}</span>
)}
```
Add the CSS class in `webview/src/styles/` (or in the existing inline style block of the component).

### Example 5 — Send a custom command when the user clicks a button

In any component that receives `send` as a prop:
```tsx
<button onClick={() => send({ type: "clear_todos" })}>
  Clear plan
</button>
```

### Example 6 — Persist a new piece of UI state across sessions

1. Add the field to the `session_loaded` payload in `connection/handlers/conversations.py`.
2. Read it in a `session_loaded` handler of the hook that holds that state.
3. Save it back through `Screen.save()` in `connection/screen.py`.

---

## Rebuilding after frontend changes

```bash
cd mimir/vscode-extension
npm test               # tsc --noEmit on the host and the webview (tests included), then vitest
npm run deploy         # one-shot production build + install/update in VS Code
```
