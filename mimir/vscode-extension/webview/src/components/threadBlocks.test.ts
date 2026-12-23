import { describe, expect, it } from "vitest";
import { foldLabel, latestExecId, layoutThread, type ThreadBlock } from "./threadBlocks";
import type { ChatMessage, ToolActivity } from "../types";

let n = 0;
const tool = (p: Partial<ToolActivity> = {}): ToolActivity => ({
  id: `t${++n}`, name: "read_file", label: "", detail: "", status: "ok",
  startedAt: 0, durationMs: 100, ...p,
});
const tools = (...rows: ToolActivity[]): ChatMessage =>
  ({ id: `m${++n}`, seq: n, role: "agent", kind: "tools", tools: rows });
const thinking = (): ChatMessage =>
  ({ id: `m${++n}`, seq: n, role: "agent", kind: "thinking", text: "hm", thinkingDurationMs: 50 });
const prose = (text: string): ChatMessage =>
  ({ id: `m${++n}`, seq: n, role: "agent", kind: "text", text });
const query = (text = "go"): ChatMessage =>
  ({ id: `m${++n}`, role: "user", kind: "text", text, opensTurn: true });
const answer = (text = "done"): ChatMessage =>
  ({ id: `m${++n}`, role: "agent", kind: "text", text });
const steer = (text: string): ChatMessage =>
  ({ id: `m${++n}`, seq: n, role: "user", kind: "text", text });

const shape = (blocks: ThreadBlock[]) =>
  blocks.map((b) => (b.kind === "message" ? b.message.text ?? b.message.kind : b.kind));
const foldOf = (blocks: ThreadBlock[]) => {
  const fold = blocks.find((b) => b.kind === "fold");
  if (fold?.kind !== "fold") throw new Error("nothing folded");
  return fold;
};

describe("a finished turn", () => {
  it("folds its steps and the prose between them, and keeps the answer", () => {
    const blocks = layoutThread(
      [query(), thinking(), tools(tool()), prose("next, the build"), tools(tool()), answer()], false);
    expect(shape(blocks)).toEqual(["go", "fold", "done"]);
    expect(shape(foldOf(blocks).blocks)).toEqual(["rail", "next, the build", "rail"]);
    expect(foldOf(blocks).summary).toMatchObject({ steps: 3, retried: 0, durationMs: 250 });
  });

  it("adds up what its steps cost the context, a sub-agent's own steps apart", () => {
    const own = tool({ tokens: { call: 40, result: 1000 } });
    const child = tool({ parentId: own.id, tokens: { call: 9, result: 9000 } });
    const thought = { ...thinking(), thinkingTokens: 60 };
    const blocks = layoutThread([query(), thought, tools(own, child, tool()), answer()], false);
    expect(foldOf(blocks).summary.tokens).toBe(1100);
  });

  it("stays folded while the next one works", () => {
    const blocks = layoutThread(
      [query("a"), tools(tool(), tool()), answer("A"), query("b"), tools(tool(), tool())], true);
    expect(shape(blocks)).toEqual(["a", "fold", "A", "b", "rail"]);
  });

  it("keeps its last words when it was cut before an answer", () => {
    const blocks = layoutThread([query(), tools(tool(), tool()), prose("so far")], false);
    expect(shape(blocks)).toEqual(["go", "fold", "so far"]);
  });

  it("leaves a lone step as it is", () => {
    expect(shape(layoutThread([query(), thinking(), answer()], false))).toEqual(["go", "rail", "done"]);
  });

  it("never folds what the user said, nor an answer a steer follows", () => {
    const blocks = layoutThread(
      [query(), tools(tool(), tool()), steer("also the tests"), tools(tool(), tool()), answer(),
       steer("and the docs"), tools(tool(), tool()), answer("documented")], false);
    expect(shape(blocks)).toEqual(
      ["go", "fold", "also the tests", "fold", "done", "and the docs", "fold", "documented"]);
  });
});

describe("a turn at work", () => {
  it("shows its steps, on one rail per run of them", () => {
    const blocks = layoutThread([query(), thinking(), tools(tool()), prose("p"), tools(tool())], true);
    expect(shape(blocks)).toEqual(["go", "rail", "p", "rail"]);
  });
});

describe("what a fold keeps in sight", () => {
  const pinned = (...rows: ToolActivity[]) =>
    foldOf(layoutThread([query(), tools(...rows), answer()], false));

  it("a failure nothing made good", () => {
    const fold = pinned(tool({ id: "bad", name: "run", status: "error" }), tool());
    expect(fold.pinned.map((t) => t.id)).toEqual(["bad"]);
    expect(fold.summary.retried).toBe(0);
  });

  it("not a failure the same tool got past, which the line counts", () => {
    const fold = pinned(tool({ name: "run", status: "error" }), tool({ name: "run" }));
    expect(fold.pinned).toEqual([]);
    expect(foldLabel(fold.summary)).toBe("2 steps, 1 failure retried");
  });

  it("the last verdict, unless it is a pass", () => {
    expect(pinned(tool({ id: "v", verdict: "unknown" }), tool()).pinned.map((t) => t.id)).toEqual(["v"]);
    const passed = pinned(tool({ verdict: "fail" }), tool({ verdict: "pass" }));
    expect(passed.pinned).toEqual([]);
    expect(passed.summary.verdict).toBe("pass");
  });

  it("a job still going, with its sub-agent's steps", () => {
    const fold = pinned(tool({ id: "job", status: "background" }),
                        tool({ id: "kid", parentId: "job" }), tool());
    expect(fold.pinned.map((t) => t.id)).toEqual(["job", "kid"]);
    expect(fold.summary.steps).toBe(2);
  });
});

describe("the latest command", () => {
  const exec = { command: "make", stdout: "", stderr: "" };
  const ran = tool({ exec });

  it("is the last one of the transcript, whatever other steps follow it", () => {
    const messages = [query(), tools(tool({ exec }), ran), thinking(), tools(tool()), answer()];
    expect(latestExecId(messages, [])).toBe(ran.id);
    expect(latestExecId(messages, [tool()])).toBe(ran.id);
  });

  it("gives way to the next as soon as it is called", () => {
    const next = tool({ exec, status: "running" });
    expect(latestExecId([query(), tools(ran)], [next])).toBe(next.id);
  });

  it("is never a sub-agent's, whose steps are behind its own row", () => {
    const child = tool({ exec, parentId: "agent" });
    expect(latestExecId([query(), tools(ran, child)], [child])).toBe(ran.id);
    expect(latestExecId([query(), tools(child)], [])).toBeUndefined();
  });
});
