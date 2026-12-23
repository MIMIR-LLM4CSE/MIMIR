/**
 * Reading a sub-agent's card.
 *
 * A sub-agent leaves a file behind when it ends, and the panel is the only place that
 * file is ever read. The card is written by another process, possibly mid-run, so
 * everything here treats a missing or half-written field as normal rather than as an
 * error: a child that died before finishing is exactly what the user needs to see.
 */
import type { SubAgent } from "../types";
import { formatDuration } from "../hooks/useElapsed";
import { noticeCard } from "../notices";

/** What the row says the child is doing, in the user's words rather than the file's. */
export function stateLabel(sub: SubAgent): string {
  switch (sub.state) {
    case "running":
      return "running";
    case "finished":
      return sub.completed ? "done" : "incomplete";
    // Its caller ran out of patience before it ran out of work. Whatever it went on
    // to produce was never delivered, so the row must not read like a result.
    case "abandoned":
      return "abandoned";
    case "failed":
      return "failed";
    default:
      return "unknown";
  }
}

/** The line under the title: what it was given, and how long it had. */
export function grantSummary(sub: SubAgent): string {
  const tools = sub.tools ?? [];
  const scope = tools.length ? tools.join(", ") : "read-only exploration";
  const budget = sub.budget_secs ? `, ${durationLabel(sub.budget_secs)}` : "";
  return `${scope}${budget}`;
}

/** A budget in the unit a person reads it in: minutes under an hour, hours above. */
function durationLabel(secs: number): string {
  if (secs < 3600) return `${Math.round(secs / 60)} min`;
  const hours = Math.round((secs / 3600) * 10) / 10;
  return `${hours} h`;
}

/** How long it ran, or has been running: "42s", "4m 12s", "1.5 h"; "" when not known. */
export function elapsedText(sub: SubAgent): string {
  const secs = sub.elapsed_s;
  if (secs === undefined) return "";
  if (secs < 60) return `${secs}s`;
  return secs < 3600 ? formatDuration(secs * 1000) : durationLabel(secs);
}

/**
 * What it changed in its copy, as Markdown: git's total, then a line per file. The total
 * comes first, so a folded card still says it.
 */
export function changesText(sub: SubAgent): string {
  const files = sub.workspace?.files_changed ?? [];
  if (!files.length) return "";
  const lines = (sub.workspace?.diffstat ?? "").split("\n").filter((line) => line.trim());
  const total = lines.pop()?.trim() ?? `${files.length} file${files.length > 1 ? "s" : ""} changed`;
  return `${total}\n\n\`\`\`text\n${(lines.length ? lines : files).join("\n")}\n\`\`\``;
}

/**
 * Where a child's work is, in one line.
 *
 * A child that changed nothing has no branch (an empty one is dropped rather than
 * left pointing at HEAD); an older card says `kept: false`.
 */
export function workspaceLine(sub: SubAgent): string {
  const ws = sub.workspace;
  if (!ws) return "";
  const parts: string[] = [];
  if (ws.branch) parts.push(`branch ${ws.branch}`);
  if (ws.path) parts.push(ws.kept === false ? "copy removed" : `copy at ${ws.path}`);
  if (sub.continues) parts.push(`continues ${sub.continues}`);
  if (sub.continued_by) parts.push(`continued by ${sub.continued_by}`);
  return parts.join(" · ");
}

/** Longest a title made from the task runs before it is cut, at a word. */
const TITLE_FROM_TASK_CHARS = 70;

/**
 * What the card is named: the title its caller gave the call (a few words), else the
 * task's first sentence, cut at a word. A task is a brief of paragraphs; a name is not.
 */
export function taskTitle(sub: SubAgent): string {
  const title = (sub.title ?? "").trim();
  // A sentence about a call starts low ("profiling the halo exchange"); a name does not.
  if (title) return title.charAt(0).toUpperCase() + title.slice(1);
  const task = (sub.task ?? "").trim();
  if (!task) return sub.id;
  const first = task.split("\n")[0].trim();
  const sentence = /^(.+?[.!?])(\s|$)/.exec(first)?.[1] ?? first;
  if (sentence.length <= TITLE_FROM_TASK_CHARS) return sentence;
  const cut = sentence.slice(0, TITLE_FROM_TASK_CHARS);
  const space = cut.lastIndexOf(" ");
  return `${(space > TITLE_FROM_TASK_CHARS / 2 ? cut.slice(0, space) : cut).replace(/[,;:]$/, "")}…`;
}

/**
 * What its caller sent it: the context, then the task, the way the child read them.
 * The brief the server puts first is the same for every child and is left out.
 */
export function promptText(sub: SubAgent): string {
  return [sub.context, sub.task]
    .map((part) => (part ?? "").trim())
    .filter(Boolean)
    .join("\n\n---\n\n");
}

/**
 * The checklist a sub-agent kept, as {text, done} rows.
 *
 * The todo file is Markdown owned by the todo server; only its checkbox lines are read
 * here, so a change to the rest of that format shows up as a shorter list, never as a
 * broken panel.
 */
export function parseTodo(markdown: string | undefined): { text: string; done: boolean }[] {
  if (!markdown) return [];
  const rows: { text: string; done: boolean }[] = [];
  for (const line of markdown.split("\n")) {
    const match = /^\s*[-*]\s*\[( |x|X)\]\s*(.+?)\s*$/.exec(line);
    if (match) rows.push({ done: match[1].toLowerCase() === "x", text: match[2] });
  }
  return rows;
}

/** One step of a sub-agent, as the panel shows it. */
export interface ActivityRow {
  id: string;
  name: string;
  label: string;
  detail: string;
  status: "running" | "ok" | "error" | "note";
  ms?: number;
}

/**
 * The activity log, paired into rows: a call (`tc`) and its result (`tr`) make one row,
 * running until the result lands; a result whose call was trimmed is dropped. A notice
 * (`nt`, worded by `notices.ts`) is its own row, so the time between calls is not read
 * as a hang.
 */
export function activityRows(activity: unknown): ActivityRow[] {
  if (!Array.isArray(activity)) return [];
  const rows: ActivityRow[] = [];
  const byId = new Map<string, ActivityRow>();
  for (const raw of activity) {
    const ev = (raw ?? {}) as Record<string, unknown>;
    const id = String(ev.i ?? "");
    if (ev.t === "tc") {
      const row: ActivityRow = {
        id,
        name: String(ev.n ?? ""),
        label: String(ev.l ?? ""),
        detail: String(ev.d ?? ""),
        status: "running",
      };
      rows.push(row);
      byId.set(id, row);
    } else if (ev.t === "nt") {
      const card = noticeCard({ notice: ev.n, ...((ev.f ?? {}) as Record<string, unknown>) });
      if (card) rows.push({ id: "", name: "", label: card.title, detail: "", status: "note" });
    } else if (ev.t === "st") {
      // A log written before notices: the status line as it was worded then.
      rows.push({
        id: "", name: "", label: String(ev.s ?? ""), detail: "", status: "note",
      });
    } else if (ev.t === "tr") {
      const row = byId.get(id);
      if (!row) continue;
      row.status = ev.ok ? "ok" : "error";
      if (ev.s) row.detail = String(ev.s);
      if (typeof ev.ms === "number") row.ms = ev.ms;
    }
  }
  return rows;
}

/** Whether anything in this list is still working — what a live view polls on. */
export function anyRunning(subAgents: { state?: string }[]): boolean {
  return subAgents.some((s) => s.state === "running");
}
