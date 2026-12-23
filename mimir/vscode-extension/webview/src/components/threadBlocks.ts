// How the transcript is laid out: the steps of a turn on a rail, folded to one line once
// the turn is over. A view of the messages, computed at render; none is changed.

import type { ChatMessage, ToolActivity } from "../types";
import { totalTokens } from "./tokens";

/** What a folded run of steps says on its line. */
export interface StepSummary {
  steps: number;
  /** Failures a later call of the same tool made good. */
  retried: number;
  /** The last verdict the model gave on the run. */
  verdict?: "pass" | "fail" | "unknown";
  durationMs: number;
  /** What the steps cost the context; 0 when none was counted. */
  tokens: number;
}

export type ThreadBlock =
  | { kind: "message"; message: ChatMessage }
  /** Steps with nothing between them, drawn as one rail. */
  | { kind: "rail"; id: string; messages: ChatMessage[] }
  /** The work of a finished turn: its line, its blocks once opened, and the rows that
   *  stay in sight while it is closed. */
  | { kind: "fold"; id: string; summary: StepSummary; blocks: ThreadBlock[]; pinned: ToolActivity[] };

export const isStep = (m: ChatMessage): boolean =>
  m.kind === "thinking" || m.kind === "tools" || m.kind === "editing";

const isAgentText = (m: ChatMessage): boolean => m.role === "agent" && m.kind === "text";

/** A message that opens or ends a turn. What lands inside one carries an arrival stamp
 *  (see ChatMessage.seq), a steer and the prose between two steps included. */
const isBoundary = (m: ChatMessage): boolean =>
  m.seq === undefined && (m.kind === "text" || m.kind === "error");

/** Consecutive steps as one rail, everything else as it is. */
function rails(messages: ChatMessage[]): ThreadBlock[] {
  const out: ThreadBlock[] = [];
  for (const m of messages) {
    const last = out[out.length - 1];
    if (!isStep(m)) out.push({ kind: "message", message: m });
    else if (last?.kind === "rail") last.messages.push(m);
    else out.push({ kind: "rail", id: m.id, messages: [m] });
  }
  return out;
}

const ownRows = (messages: ChatMessage[]): ToolActivity[] =>
  messages.flatMap((m) => m.tools ?? []).filter((t) => !t.parentId);

/** The agent's latest row with an IN / OUT panel, the one the thread shows open. *live*,
 *  the rows of the step in flight, come after every message. */
export function latestExecId(messages: ChatMessage[], live: ToolActivity[]): string | undefined {
  const last = (rows: ToolActivity[]) => rows.filter((t) => t.exec && !t.parentId).pop()?.id;
  let id = last(live);
  for (let i = messages.length - 1; i >= 0 && !id; i--) id = last(messages[i].tools ?? []);
  return id;
}

/** The rows of a finished turn a fold must not hide: a failure no later call of the same
 *  tool made good, a verdict other than "pass" no later one replaced, a job still going. */
function openRows(rows: ToolActivity[]): Set<ToolActivity> {
  const open = new Set<ToolActivity>();
  const succeeded = new Set<string>();
  let judged = false;
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i];
    if (row.status === "background") open.add(row);
    if (row.status === "error" && !succeeded.has(row.name)) open.add(row);
    if (row.status === "ok") succeeded.add(row.name);
    if (row.verdict && !judged) {
      judged = true;
      if (row.verdict !== "pass") open.add(row);
    }
  }
  return open;
}

function summarise(messages: ChatMessage[], open: Set<ToolActivity>): StepSummary {
  const rows = ownRows(messages);
  const thoughts = messages.filter((m) => m.kind === "thinking");
  return {
    steps: rows.length + thoughts.length,
    retried: rows.filter((r) => r.status === "error" && !open.has(r)).length,
    verdict: rows.filter((r) => r.verdict).pop()?.verdict,
    durationMs: rows.reduce((ms, r) => ms + (r.durationMs ?? 0), 0)
      + thoughts.reduce((ms, m) => ms + (m.thinkingDurationMs ?? 0), 0),
    tokens: rows.reduce((n, r) => n + totalTokens(r.tokens), 0)
      + thoughts.reduce((n, m) => n + (m.thinkingTokens ?? 0), 0),
  };
}

/** One finished turn: each run of steps, with the prose between them, folded. Its last
 *  words stay, and so does whatever is the user's or addressed to them. */
function foldTurn(messages: ChatMessage[]): ThreadBlock[] {
  const lastText = messages.map(isAgentText).lastIndexOf(true);
  const open = openRows(ownRows(messages));
  const out: ThreadBlock[] = [];
  let run: ChatMessage[] = [];

  const close = () => {
    const summary = summarise(run, open);
    // A lone step is as short as the line that would stand for it.
    if (summary.steps < 2) {
      out.push(...rails(run));
    } else {
      const rows = run.flatMap((m) => m.tools ?? []);
      const kept = new Set([...open].map((r) => r.id));
      out.push({
        kind: "fold", id: run[0].id, summary, blocks: rails(run),
        pinned: rows.filter((r) => kept.has(r.parentId ?? r.id)),
      });
    }
    run = [];
  };

  messages.forEach((m, i) => {
    const folds = isStep(m) || (isAgentText(m) && m.seq !== undefined && i < lastText);
    if (folds) {
      run.push(m);
      return;
    }
    close();
    out.push({ kind: "message", message: m });
  });
  close();
  return out;
}

/**
 * *messages* as the thread draws them. *working*: the last turn is still going, or waits
 * on the user, and its steps stay in sight.
 */
export function layoutThread(messages: ChatMessage[], working: boolean): ThreadBlock[] {
  const out: ThreadBlock[] = [];
  let turn: ChatMessage[] = [];
  for (const m of messages) {
    turn.push(m);
    if (isBoundary(m)) {
      out.push(...foldTurn(turn));
      turn = [];
    }
  }
  out.push(...(working ? rails(turn) : foldTurn(turn)));
  return out;
}

/** The line of a folded run, but for its verdict and duration: "8 steps, 1 failure retried". */
export function foldLabel({ steps, retried }: StepSummary): string {
  const failures = retried === 0 ? ""
    : `, ${retried} ${retried === 1 ? "failure" : "failures"} retried`;
  return `${steps} steps${failures}`;
}
