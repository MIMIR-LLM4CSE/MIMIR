// What the engine and the harness tell the user of (`{type: "notice", notice, ...}`), as
// this frontend words it. The notice is the facts; the sentence, its tone and whether
// it is shown at all are decided here. A notice unknown here is shown by its fields.

import type { CommandItem, CommandTone } from "./types";

export interface NoticeCard {
  title: string;
  items?: CommandItem[];
  note?: string;
  tone: CommandTone;
  /** About this moment only: not kept in the stored transcript. */
  transient?: boolean;
}

type Fields = Record<string, unknown>;
type Wording = (n: Fields) => NoticeCard | null;

const s = (v: unknown): string => (typeof v === "string" ? v : typeof v === "number" ? String(v) : "");
const n = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(s).filter(Boolean) : []);
const plural = (k: number, word: string) => `${k} ${word}${k === 1 ? "" : "s"}`;
const tokens = (k: number) => `${k.toLocaleString("en-US")} tokens`;

const quiet = (title: string, extra: Partial<NoticeCard> = {}): NoticeCard => ({ title, tone: "quiet", ...extra });
const warn = (title: string, extra: Partial<NoticeCard> = {}): NoticeCard => ({ title, tone: "warn", ...extra });

const MODE_BLOCK: Record<string, (f: Fields) => string> = {
  tool: (f) => `${s(f.tool)} is not available in ${s(f.mode)} mode`,
  arg: (f) => `${s(f.tool)} with ${s(f.arg)}=${s(f.value) || "unset"} is not available in ${s(f.mode)} mode`,
  exec: (f) => `${s(f.tool)} would run code, which ${s(f.mode)} mode does not allow`,
};

const REFUSED: Record<string, (f: Fields) => string> = {
  args_cut: (f) => `${s(f.tool)} not run: its arguments were cut off`,
  repeated_failure: (f) => `${s(f.tool)} not run again: it keeps failing the same way`,
  already_watched: () => "Already watching that run: the agent resumes when it ends",
  in_turn_wait: () => "Not waiting in the turn: a watcher already holds that run",
  unknown_args: (f) => `${s(f.tool)} not run: it has no parameter ${list(f.args).join(", ")}`,
};

const PLAN: Record<string, (f: Fields) => NoticeCard> = {
  revising: (f) => quiet(`Revising the plan in place: ${s(f.title)}`),
  already_recorded: (f) => quiet(`Plan already recorded: ${s(f.tool)} skipped`),
  explored: () => quiet("Exploration complete: drafting the plan"),
  explore_thin: () => warn("Exploration thin: the plan may say what it could not check"),
  waits_exploration: (f) => quiet(`${s(f.tool)} waits for the exploration`),
  approved: () => ({ title: "Plan approved: switching to agent mode", tone: "ok" }),
  reworking: () => quiet("Reworking the plan from your feedback"),
  rework: () => quiet("Plan sent back: reworking it from scratch"),
  denied: () => warn("Plan denied: stopping here"),
};

const CONTEXT: Record<string, (f: Fields) => NoticeCard> = {
  trim: (f) => quiet(`Context: ${plural(n(f.evicted), "older tool result")} dropped to fit the budget`),
  compact: (f) => (f.summarised
    ? quiet(`Context summarised: ${tokens(n(f.before))} → ${tokens(n(f.after))}`)
    : warn("Context: the summary failed, nothing was compacted")),
  elide: (f) => quiet(`Context: the arguments of ${plural(n(f.calls), "failed call")} elided`),
  backstop: (f) => (f.fitted
    ? warn(`Context: ~${tokens(n(f.before) - n(f.after))} of older content cut to fit the window`)
    : warn(`Context: ~${tokens(n(f.before) - n(f.after))} cut, and the prompt is still over the window`)),
  bound: (f) => quiet(`Context: a tool result of ${tokens(n(f.before))} cut to ${tokens(n(f.after))}`),
  overflow: (f) => quiet(`Context: the provider refused ${tokens(n(f.before))}; sending again at ${tokens(n(f.after))}`),
};

const WORDING: Record<string, Wording> = {
  output_truncated: (f) => warn("The model's reply was cut at its output limit: this turn is incomplete",
    f.step !== undefined ? { note: `At step ${n(f.step)}.` } : {}),
  model_retry: (f) => quiet(`Model call failed (${s(f.error)}): retrying in ${n(f.delay_s)} s, attempt ${n(f.attempt)} of ${n(f.of)}`),
  model_failed: (f) => warn(`Model call failed: ${s(f.error)}`, { note: "Not retried: the same request would fail the same way." }),
  // A diagnostic for whoever reads the log, not the user.
  empty_turn: () => null,
  empty_turn_retry: (f) => quiet(`Empty reply from the model: asking again (${n(f.attempt)} of ${n(f.of)})`),
  cut_in_tool_call: (f) => warn(`The reply hit the output limit inside a tool call: ${plural(n(f.calls), "call")} not run`,
    { note: "The model is asked to split it." }),
  blocked: (f) => warn((MODE_BLOCK[s(f.why)] ?? MODE_BLOCK.tool)(f), f.detail ? { note: s(f.detail) } : {}),
  call_refused: (f) => warn((REFUSED[s(f.why)] ?? REFUSED.args_cut)(f), f.detail ? { note: s(f.detail) } : {}),
  interrupted: (f) => warn(`The turn ended early and left something behind: ${s(f.summary)}`,
    { items: list(f.rows).map((label) => ({ label })) }),
  mode_switched: (f) => quiet(`Switched to ${s(f.mode)} mode`),
  skill: (f) => quiet(`Skill ${s(f.how) || "loaded"}: ${s(f.skill)}`),
  // The run's progress is drawn by its own row and badges.
  background_run: () => null,
  verdict_scope: (f) => f.why
    ? warn(`Verdict scope '${s(f.scope)}' names a run that ${f.why === "not_completed" ? "did not complete" : "is already judged"}: no run credited`,
      { note: `Named: ${s(f.named)}.` })
    : warn(`Verdict scope '${s(f.scope)}' matched no outstanding run: applied to all of them`,
      { note: `Outstanding: ${list(f.outstanding).join(", ") || "none"}.` }),
  plan: (f) => (PLAN[s(f.phase)] ?? ((g: Fields) => quiet(`Plan: ${s(g.phase)}`)))(f),
  // The pass's outcome (`context`) follows it.
  compacting: () => null,
  context: (f) => (CONTEXT[s(f.kind)] ?? ((g: Fields) => quiet(`Context: ${s(g.kind)}`)))(f),
  history_fit: (f) => quiet(f.how === "compact" ? "Context full: summarising older history"
    : "Context full: dropping the oldest history"),
  attached: (f) => quiet(`Attached: ${list(f.uris).join(", ")}`),
  nothing_to_move: () => quiet("Nothing to move: that run had already finished", { transient: true }),
  slot_freed: () => quiet("An agent slot freed: this conversation is starting", { transient: true }),
  checklist_kept: () => quiet("Kept the checklist on disk: it is newer than this session's saved copy"),
  revert_skipped: (f) => warn("Left unchanged: changed since you were shown the diff, so reverting would discard that too",
    { items: list(f.files).map((label) => ({ label })) }),
  detached_answer: (f) => quiet(f.deferred ? `“${s(f.title)}” is waiting for your decision`
    : `“${s(f.title)}” finished its background turn`, { transient: true }),
  untracked_runs: (f) => warn(`${plural(n(f.count), "run")} still going here, untracked since the agent restarted`,
    { items: list(f.runs).map((label) => ({ label })), note: "Ask for their state to track them again.", transient: true }),
  backend: (f) => (f.phase === "ready" ? null
    : quiet(f.phase === "still_waiting" ? `Still waiting for the model backend (${n(f.elapsed_s)} s)`
      : `Waiting for the model backend${s(f.backend) ? ` (${s(f.backend)})` : ""}`, { transient: true })),
};

/** The ids worded here: the vocabulary the harness and this side share. */
export const KNOWN_NOTICES = Object.keys(WORDING);

/** How *event* reads in the thread, or null when it is not shown. */
export function noticeCard(event: Fields): NoticeCard | null {
  const { type: _t, notice, session_id: _s, ...fields } = event;
  const word = WORDING[s(notice)];
  if (word) return word(fields);
  const shown = Object.entries(fields).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`);
  return { title: s(notice) || "notice", tone: "empty", ...(shown.length ? { note: shown.join(" · ") } : {}) };
}
