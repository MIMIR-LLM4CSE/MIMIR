// The families of work a tool declares: how each is written on its row, and the tone of
// its mark on the rail.

/** What a step does to the work, told apart by the colour of its mark. The modes' blue,
 *  red and green are none of them. */
export type StepTone = "read" | "think" | "edit" | "run" | "other";

/** Work family → tone. The families are declared by the servers (`TOOL_KINDS` in
 *  shared/capabilities.py). */
export const KIND_TONES: Record<string, StepTone> = {
  // discovery
  read: "read", search: "read", list: "read", outline: "read",
  // file mutation
  write: "edit", edit: "edit", delete: "edit",
  // local execution
  bash: "run", shell: "run", job: "run", verdict: "run",
  // calculation
  eval: "run", symbolic: "run", string: "run", date: "run",
  // cluster & environment
  cluster: "run", env: "read", modules: "read",
  // the bench, and the lab around it
  bench: "run", lab: "run",
  // agent state
  memory: "think", plan: "think", todo: "think", skill: "read", agent: "think", ask: "think",
  // outside the workspace
  web: "read", github: "read", system: "read",
  // the unknown default
  tool: "other",
};

/** The tone of a family; a family this build does not know has the neutral one. */
export function toneForKind(kind: string | undefined): StepTone {
  return (kind && KIND_TONES[kind]) || "other";
}

/** Families whose displayed name is not just their declared value with a capital. */
const KIND_LABELS: Record<string, string> = {
  github: "GitHub",
};

/** How a work family is written in a row: its declared value, its first letter a capital
 *  (a family written as a phrase stays in sentence case). */
export function labelForKind(kind: string): string {
  return KIND_LABELS[kind] ?? kind.charAt(0).toUpperCase() + kind.slice(1);
}
