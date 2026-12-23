// The drawers beside the chat: the sections servers report, and the sub-agents of the session.

import type { WatchedRun } from "./jobs";
import type { SubAgentLevel } from "./settings";

/** One line of a panel section, in the words of the server that filled it. */
export interface PanelLine {
  label: string;
  value: string;
  /** Optional emphasis the server asked for, e.g. "running". */
  state?: string;
}

/**
 * A small table a server lays out itself: a header row and rows of the same width.
 * Read as cells, never interpreted; the first column is a name, the rest are values.
 */
export interface PanelTable {
  columns: string[];
  rows: string[][];
}

/**
 * A request the server wrote for the panel to offer — a question to put to the model,
 * never a tool to call. The prompt comes from the end that knows the scheduler and the
 * partition, which is what keeps tool names out of this side entirely.
 */
export interface PanelGroupAction {
  kind: string;
  label: string;
  prompt: string;
}

/** A call the row's server offers to run as is, past the model, once confirmed. */
export interface PanelGroupCall {
  label: string;
  tool: string;
  args: Record<string, unknown>;
  /** What the confirmation says the call will do. */
  confirm: string;
}

/**
 * One node of a section's tree: a scheduler, or a kind of machine on one.
 *
 * Recursive and read without being interpreted, exactly as `lines` are — any server
 * answering with `groups` gets a tree with no further change on this side. `id` is
 * stable across refreshes because the open rows are keyed on it.
 */
export interface PanelGroup {
  id: string;
  label: string;
  /** A one-line summary shown on the row itself. */
  value?: string;
  state?: string;
  host?: string;
  local?: boolean;
  nodes?: string[];
  lines?: PanelLine[];
  /** Shown above the lines, for facts that compare across rows (partitions, say). */
  table?: PanelTable;
  /** How full each of the row's parts is (a partition's busy nodes), drawn as bars in
   *  place of the table: each bar's caption carries the table's figures. */
  meters?: PanelMeter[];
  detail?: string;
  groups?: PanelGroup[];
  action?: PanelGroupAction;
  call?: PanelGroupCall;
  /** Runs found to be on this machine, placed by `views/runs`. */
  badges?: WatchedRun[];
}

/** One bar: `used` of `total`, and what to read beside it. */
export interface PanelMeter {
  label: string;
  used: number;
  total: number;
  /** The figures behind the bar, as the row says them. */
  caption: string;
  state?: string;
}

export interface PanelSection {
  section: string;
  title: string;
  /** One line under the title, read whether the section is folded or open. */
  summary?: string;
  lines: PanelLine[];
  /** The nested half, for a server whose answer is a tree rather than a list. */
  groups?: PanelGroup[];
  detail?: string;
  /** A view the section offers to open, by name ("code_map"). */
  open?: string;
  /** A small map of what the view shows, drawn in the section (the code's components). */
  map?: PanelMiniMap;
  /** A curve the section draws (a bench's trials, in the order they settled). */
  chart?: PanelChart;
  /** What the reader may pick the section to show (which bench). */
  choice?: PanelChoice;
}

/**
 * A pick the section offers: `value` is the one shown ("" for the state's own default),
 * and the pick goes back as the state's read (`views/readsFor`, `ListPanelMessage.reads`).
 */
export interface PanelChoice {
  label: string;
  value: string;
  options: { value: string; label: string }[];
}

/**
 * A trial-by-trial curve: each trial's value and the best after it, which only a kept trial
 * moves. `kind` says how the trial went ("kept", "not kept", "failed", "elsewhere"); a value
 * of null measured nothing.
 */
export interface PanelChart {
  metric: string;
  /** "min" when lower is better, "max" when higher is. */
  goal: string;
  baseline: number | null;
  best: number | null;
  tried: number;
  kept: number;
  points: { n: number; run: string; axis: string; value: number | null; kind: string; best: number | null }[];
}

/** Components stacked by tier, highest first, and the links between them. */
export interface PanelMiniMap {
  components: { id: string; name: string; tier: number; files: number; breaks: number; cycles: number }[];
  links: { from: string; to: string; n: number; breaks: number }[];
}

/**
 * One of MIMIR's states as a server published it (`mimir://<name>`): data of a versioned
 * `schema`, carried unread by the harness. How it is shown is decided here
 * (`views/`), never by the server.
 */
export interface StateEntry {
  uri: string;
  name: string;
  schema: string;
  data: Record<string, unknown>;
}

export interface PanelReportMessage {
  type: "panel_report";
  /** MIMIR's states, unread by the harness: drawn by `views/`. */
  state?: StateEntry[];
  /** Whether a conversation's agent was there to ask. A report from one that has none
   *  yet carries no state — the servers that publish it are not running — which is
   *  not the same answer as "this workspace reaches no clusters". */
  agent_ready?: boolean;
  subagent_level: SubAgentLevel;
  subagents: SubAgent[];
  running?: number;
  /** Every run the watchers hold, as they hold it: `views/runs` places them. */
  runs: WatchedRun[];
}

/** One sub-agent of the session in view, as the spawn server's card describes it. */
export interface SubAgent {
  id: string;
  state: "running" | "finished" | "abandoned" | "failed" | "unknown";
  task?: string;
  /** A few words naming the task: its caller's sentence about the call that started it.
   *  Absent from a card written before titles, or when the caller gave none. */
  title?: string;
  /** What its caller put before the task (findings, constraints) — only sent when one
   *  sub-agent is opened. */
  context?: string;
  /** The tools it was granted; empty means a read-only exploration. */
  tools?: string[];
  model?: string;
  budget_secs?: number;
  completed?: boolean;
  /** How long it ran, or has been running; absent when its end is not known. */
  elapsed_s?: number;
  /** Its answer or handoff — only sent when one sub-agent is opened. */
  answer?: string;
  /** Its own checklist, raw Markdown — likewise. */
  todo?: string;
  /** The tail of its activity log: one row per event, paired by `activityRows`. */
  activity?: unknown[];
  /** The sub-agent whose branch and copy it took over (`continue_from`). */
  continues?: string;
  /** The sub-agent that took its branch and copy over since. */
  continued_by?: string;
  /** Set when it worked in a copy of the repository: branch, path, diffstat. */
  workspace?: {
    /** Empty when it changed nothing: that branch carried no commit and was dropped. */
    branch?: string;
    path?: string;
    files_changed?: string[];
    /** `git diff --stat` of what it changed, the total on its last line. */
    diffstat?: string;
    /** A copy is kept now; cards written before that say so here. */
    kept?: boolean;
    /** What the server has to say about it — how to bring the work over, mostly. */
    note?: string;
  };
}

export interface SubAgentsListMessage {
  type: "subagents_list";
  session_id: string;
  subagents: SubAgent[];
  /** How many are working right now — the badge on the button. */
  running?: number;
}

export interface SubAgentMessage {
  type: "subagent";
  subagent: SubAgent;
}

/** The drawer: the sub-agent cards alone, or every section (``build`` starts the agent
 *  whose servers fill them; ``refresh`` reads past their caches). */
export interface ListSubagentsMessage {
  type: "list_subagents";
}

export interface ListPanelMessage {
  type: "list_panel";
  build?: boolean;
  refresh?: boolean;
  /** The args each state is read with, by state name (which bench, which tree). */
  reads?: Record<string, Record<string, string | boolean | string[]>>;
  /** The states drawn elsewhere than in the drawer, not read for it. */
  skip?: string[];
}

/** Ask for the workspace's code map, for the editor's map tab. */
export interface CodeMapRequestMessage {
  type: "code_map";
}

/** The code map the servers answer (``shared.code_map``'s dict); no ``map`` when none does,
 *  and ``unmapped`` the tree asked for when it could not be mapped. */
export interface CodeMapMessage {
  type: "code_map";
  map?: unknown;
  /** A bench's trials as steps, when the lab publishes them (`mimir://bench.map`). */
  session?: unknown;
  unmapped?: string;
}

/** States a server said changed (`resources/updated`), by name: whatever draws one
 *  reads it again. */
export interface StateChangedMessage {
  type: "state_changed";
  names: string[];
}

/** The map tab asks to show a request's conversation and the agent's answer to it: from
 *  the extension host, not the server. */
export interface RevealRequestMessage {
  type: "reveal_request";
  token: string;
  session?: string;
}

/** Ask the harness for a prompt a state offered (`panel_prompt`). */
export interface PanelPromptMessage {
  type: "panel_prompt";
  name: string;
  args: Record<string, unknown>;
}

/** The text of an offered prompt, as its server worded it: sent as the user's turn. */
export interface PromptTextMessage {
  type: "prompt_text";
  text: string;
}

/** Stop a run the watcher holds, with the cancel op its own server named. */
export interface CancelRunMessage {
  type: "cancel_run";
  job_key: string;
}

/** Run a call a panel row offered (`PanelGroup.call`), exactly as offered. */
export interface PanelCallMessage {
  type: "panel_call";
  tool: string;
  args: Record<string, unknown>;
}

export interface ReadSubagentMessage {
  type: "read_subagent";
  id: string;
}
