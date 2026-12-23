import { describe, it, expect } from "vitest";
import {
  activityRows,
  anyRunning,
  changesText,
  elapsedText,
  grantSummary,
  parseTodo,
  promptText,
  stateLabel,
  taskTitle,
  workspaceLine,
} from "./subAgentPanelUtils";
import type { SubAgent } from "../types";

const sub = (over: Partial<SubAgent> = {}): SubAgent =>
  ({ id: "sub-ab12cd34", state: "finished", ...over } as SubAgent);

describe("stateLabel", () => {
  it("separates a run that ended from a task that got done", () => {
    // A sub-agent out of steps still ends cleanly; saying "done" would misreport it.
    expect(stateLabel(sub({ completed: true }))).toBe("done");
    expect(stateLabel(sub({ completed: false }))).toBe("incomplete");
  });

  it("shows a child that is still working, and one that died", () => {
    expect(stateLabel(sub({ state: "running" }))).toBe("running");
    expect(stateLabel(sub({ state: "failed" }))).toBe("failed");
    expect(stateLabel(sub({ state: "abandoned" }))).toBe("abandoned");
    // A caller that gave up outranks a clean finish the caller never saw.
    expect(stateLabel(sub({ state: "abandoned", completed: true }))).toBe("abandoned");
  });

  it("does not invent a state for a card that was never written", () => {
    expect(stateLabel(sub({ state: "unknown" }))).toBe("unknown");
  });
});

describe("grantSummary", () => {
  it("names the tools the child was given", () => {
    expect(grantSummary(sub({ tools: ["read_file_lines", "bash_run"] })))
      .toBe("read_file_lines, bash_run");
  });

  it("says what an empty grant means rather than showing nothing", () => {
    expect(grantSummary(sub({ tools: [] }))).toBe("read-only exploration");
  });

  it("adds the budget in minutes", () => {
    expect(grantSummary(sub({ tools: [], budget_secs: 600 })))
      .toBe("read-only exploration, 10 min");
  });

  it("says a budget of an hour or more in hours", () => {
    expect(grantSummary(sub({ tools: [], budget_secs: 3600 }))).toBe("read-only exploration, 1 h");
    expect(grantSummary(sub({ tools: ["bash_run"], budget_secs: 28800 }))).toBe("bash_run, 8 h");
    expect(grantSummary(sub({ tools: [], budget_secs: 5400 }))).toBe("read-only exploration, 1.5 h");
  });
});

describe("taskTitle", () => {
  it("takes the first line of a task that is a paragraph", () => {
    expect(taskTitle(sub({ task: "Vectorise the inner loop\n\nDetails follow." })))
      .toBe("Vectorise the inner loop");
  });

  it("falls back to the id when the card carries no task", () => {
    expect(taskTitle(sub())).toBe("sub-ab12cd34");
  });

  it("is the title its caller gave the call, whatever the task says", () => {
    expect(taskTitle(sub({ title: "profiling the halo exchange", task: "You are given a bench…" })))
      .toBe("Profiling the halo exchange");
  });

  it("without one, is the task's first sentence, cut at a word when it is long", () => {
    expect(taskTitle(sub({ task: "Find where the time goes. Then report the three costliest calls." })))
      .toBe("Find where the time goes.");
    const long = "Read every file under src and tell me which of the numerical kernels allocate on the heap inside the time loop";
    const title = taskTitle(sub({ task: long }));
    expect(title.endsWith("…")).toBe(true);
    expect(title.length).toBeLessThanOrEqual(71);
    expect(long.startsWith(title.slice(0, -1))).toBe(true);
    expect(long[title.length - 1]).toBe(" ");
  });
});

describe("parseTodo", () => {
  it("reads the checkbox lines and ignores the rest of the file", () => {
    const md = "# Todo\n\n- [x] measure the baseline\n- [ ] try the blocked variant\n\nnotes\n";
    expect(parseTodo(md)).toEqual([
      { done: true, text: "measure the baseline" },
      { done: false, text: "try the blocked variant" },
    ]);
  });

  it("treats a missing list as empty, not as an error", () => {
    expect(parseTodo(undefined)).toEqual([]);
    expect(parseTodo("")).toEqual([]);
  });
});

describe("activityRows", () => {
  const log = [
    { v: 1, t: "tc", i: "c1", n: "grep_files", l: "Searching: solve", d: "src/" },
    { v: 1, t: "tr", i: "c1", ok: true, s: "3 matches", ms: 41 },
    { v: 1, t: "tc", i: "c2", n: "bash_run", l: "Running: make", d: "" },
  ];

  it("pairs a call with its result and leaves the last one running", () => {
    const rows = activityRows(log);
    expect(rows.map((r) => [r.label, r.status, r.detail])).toEqual([
      ["Searching: solve", "ok", "3 matches"],
      ["Running: make", "running", ""],
    ]);
    expect(rows[0].ms).toBe(41);
  });

  it("marks a failed step as an error", () => {
    const rows = activityRows([log[0], { t: "tr", i: "c1", ok: false, s: "no such file" }]);
    expect(rows[0].status).toBe("error");
  });

  it("drops a result whose call was trimmed off the head of the log", () => {
    expect(activityRows([{ t: "tr", i: "gone", ok: true }])).toEqual([]);
  });

  it("treats a missing log as no activity, not as an error", () => {
    expect(activityRows(undefined)).toEqual([]);
  });
});

describe("anyRunning", () => {
  it("is what a live view polls on", () => {
    expect(anyRunning([{ state: "finished" }, { state: "running" }])).toBe(true);
    expect(anyRunning([{ state: "finished" }])).toBe(false);
  });
});

describe("elapsedText", () => {
  it("reads in the unit a person counts in", () => {
    expect(elapsedText(sub({ elapsed_s: 42 }))).toBe("42s");
    expect(elapsedText(sub({ elapsed_s: 252 }))).toBe("4m 12s");
    expect(elapsedText(sub({ elapsed_s: 5400 }))).toBe("1.5 h");
  });

  it("says nothing when the end is not known", () => {
    expect(elapsedText(sub({ state: "abandoned" }))).toBe("");
  });
});

describe("changesText", () => {
  it("puts git's total before the files, so a folded card says it", () => {
    expect(changesText(sub({ workspace: {
      files_changed: ["a.c", "b.c"],
      diffstat: " a.c | 4 ++--\n b.c | 1 +\n 2 files changed, 3 insertions(+), 2 deletions(-)",
    } }))).toBe("2 files changed, 3 insertions(+), 2 deletions(-)\n\n"
      + "```text\n a.c | 4 ++--\n b.c | 1 +\n```");
  });

  it("names the files when git gave no stat", () => {
    expect(changesText(sub({ workspace: { files_changed: ["a.c"], diffstat: "" } })))
      .toBe("1 file changed\n\n```text\na.c\n```");
  });

  it("says nothing about a child that changed nothing", () => {
    expect(changesText(sub())).toBe("");
    expect(changesText(sub({ workspace: { files_changed: [], diffstat: "" } }))).toBe("");
  });
});

describe("workspaceLine", () => {
  it("says where the copy is when it was kept", () => {
    expect(workspaceLine(sub({
      workspace: { branch: "mimir/sub-ab12cd34", path: "/tmp/wt/sub-ab12cd34", kept: true },
    }))).toBe("branch mimir/sub-ab12cd34 · copy at /tmp/wt/sub-ab12cd34");
  });

  it("shows only the copy when the child wrote nothing and got no branch", () => {
    expect(workspaceLine(sub({ workspace: { branch: "", path: "/tmp/wt/sub-ab12cd34" } })))
      .toBe("copy at /tmp/wt/sub-ab12cd34");
  });

  it("still reads a card written back when copies were removed", () => {
    expect(workspaceLine(sub({
      workspace: { branch: "mimir/old", path: "/tmp/wt/old", kept: false },
    }))).toBe("branch mimir/old · copy removed");
  });

  it("says nothing about a child that never had a copy", () => {
    expect(workspaceLine(sub())).toBe("");
  });

  it("says which sub-agent it continues, and which continued it", () => {
    const ws = { branch: "mimir/sub-1", path: "/c/sub-1" };
    expect(workspaceLine(sub({ workspace: ws, continues: "sub-0" })))
      .toBe("branch mimir/sub-1 · copy at /c/sub-1 · continues sub-0");
    expect(workspaceLine(sub({ workspace: ws, continued_by: "sub-2" })))
      .toBe("branch mimir/sub-1 · copy at /c/sub-1 · continued by sub-2");
  });
});

describe("promptText", () => {
  it("puts the caller's context before the task, as the child read them", () => {
    expect(promptText(sub({ context: "seen in solver.c\n", task: "find X" })))
      .toBe("seen in solver.c\n\n---\n\nfind X");
  });

  it("is the task alone without a context, and empty without either", () => {
    expect(promptText(sub({ task: "find X" }))).toBe("find X");
    expect(promptText(sub())).toBe("");
  });
});
