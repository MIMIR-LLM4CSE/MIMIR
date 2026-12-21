import { describe, expect, it } from "vitest";
import { KIND_TONES, labelForKind, toneForKind } from "./toolKinds";

// The families the servers declare (shared/capabilities.py TOOL_KINDS). Kept
// here as a literal rather than imported: this is the UI's end of a wire contract, and
// a family that loses its tone has to fail here and not fall silently back to the neutral one.
const TOOL_KINDS = [
  "read", "search", "list", "outline",
  "write", "edit", "delete",
  "bash", "shell", "job", "verdict",
  "eval", "symbolic", "string", "date",
  "cluster", "env", "modules",
  "bench", "lab",
  "memory", "plan", "todo", "skill", "agent", "ask",
  "web", "github", "system",
  "tool",
];

describe("the families", () => {
  it("each have a tone, and no other has one", () => {
    expect(Object.keys(KIND_TONES).sort()).toEqual([...TOOL_KINDS].sort());
  });

  it("read neutral when this build does not know them", () => {
    expect(toneForKind("something-a-third-party-named")).toBe("other");
    expect(toneForKind(undefined)).toBe("other");
  });

  it("writes every family with a capital", () => {
    for (const kind of TOOL_KINDS) {
      expect(labelForKind(kind)[0], kind).toBe(kind[0].toUpperCase());
    }
  });

  it("capitalises the first letter only, not every word", () => {
    // A family is a phrase in sentence case, not a title: `text-transform: capitalize`
    // would render this one "Code Intel".
    expect(labelForKind("code intel")).toBe("Code intel");
  });

  it("keeps the inner capital of a brand the general rule would flatten", () => {
    expect(labelForKind("github")).toBe("GitHub");
  });
});
