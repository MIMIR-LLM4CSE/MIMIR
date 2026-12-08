import { describe, expect, it } from "vitest";
import { isShell, subjectOf } from "./approvalSubject";

describe("what an approval is about", () => {
  it("is what the tool says first, in its order", () => {
    const args = { op: "run", description: "a sweep", proxy_name: "wave", run_id: "r3" };
    expect(subjectOf({ args, subject: ["run_id", "proxy_name"] })).toBe("r3");
    expect(subjectOf({ args, subject: ["missing", "proxy_name"] })).toBe("wave");
  });

  it("is read by the usual names, then the first string, for a tool that says nothing", () => {
    expect(subjectOf({ args: { op: "x", path: "a.py", command: "ls" } })).toBe("ls");
    expect(subjectOf({ args: { op: "x", confirm: "yes", proxy_name: "wave" } })).toBe("wave");
    expect(subjectOf({ args: { op: "x" } })).toBe("");
  });

  it("knows a shell by its family", () => {
    expect(isShell({ kind: "bash" }) && isShell({ kind: "shell" })).toBe(true);
    expect(isShell({ kind: "proxy" }) || isShell({})).toBe(false);
  });
});
