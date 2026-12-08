// What an approval is about: the one argument a person reads to judge the call. The
// tool says which (its `subject` arg role, carried by the card); a tool that says
// nothing is read by the usual names, then by its first string.
import type { ApprovalMessage } from "./types";

// Plumbing, never the subject: the op is in the header, confirm is a flag.
const META_ARGS = new Set(["op", "confirm"]);

// The usual names of what a call acts on, for a tool that declares no subject:
// command text first, then paths, then a named thing.
const USUAL_KEYS = [
  "command", "cmd", "script", "code", "query", "text",
  "path", "filepath", "filePath", "file_path", "file",
  "name", "url", "pattern",
];

/** *v* trimmed when it is a non-blank string, else null. */
export function asText(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

/** The most meaningful string of the call, or "" when no argument says more than the
 *  header does. */
export function subjectOf(approval: Pick<ApprovalMessage, "args" | "subject">): string {
  const args = approval.args ?? {};
  for (const key of [...(approval.subject ?? []), ...USUAL_KEYS]) {
    const v = asText(args[key]);
    if (v) return v;
  }
  for (const [key, val] of Object.entries(args)) {
    if (META_ARGS.has(key)) continue;
    const v = asText(val);
    if (v) return v;
  }
  return "";
}

/** Whether the call runs a shell command: its declared family, never its name. */
export function isShell(approval: Pick<ApprovalMessage, "kind">): boolean {
  return approval.kind === "bash" || approval.kind === "shell";
}
