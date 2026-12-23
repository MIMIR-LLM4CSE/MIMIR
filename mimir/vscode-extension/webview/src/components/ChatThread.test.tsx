/** A long history is rendered from its tail, with the way back to the rest. */
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { ChatThread, THREAD_WINDOW_STEP } from "./ChatThread";
import type { ChatMessage, ToolActivity } from "../types";

const msgs = (n: number): ChatMessage[] =>
  Array.from({ length: n }, (_, i) => ({
    id: `m${i}`, role: i % 2 ? "assistant" : "user", kind: "text", text: `message ${i}`,
  }) as ChatMessage);

const thread = (messages: ChatMessage[], starting = false, live?: ToolActivity[]) =>
  renderToStaticMarkup(
    <ChatThread
      messages={messages}
      busy={!!live}
      liveToolCalls={live}
      starting={starting}
      emptyState={<p>empty</p>}
      chatThreadRef={React.createRef()}
      bottomRef={React.createRef()}
      lastUserMsgRef={React.createRef()}
      onScroll={() => {}}
      onApprovalResponse={() => {}}
    />,
  );

describe("the thread window", () => {
  it("renders a short conversation whole", () => {
    const html = thread(msgs(10));
    expect(html).toContain("message 0");
    expect(html).not.toContain("Show earlier messages");
  });

  it("renders only the tail of a long one, and says how much is hidden", () => {
    const total = THREAD_WINDOW_STEP + 30;
    const html = thread(msgs(total));
    expect(html).toContain(`message ${total - 1}`);
    expect(html).toContain(`message ${30}`);
    expect(html).not.toContain(">message 29<");
    expect(html).toContain("Show earlier messages (30 hidden)");
  });
});

describe("an agent being built", () => {
  it("says so in a thread with no message yet, outside any turn", () => {
    // The drawer builds the agent before the first query: nothing is busy, nothing is said.
    const html = thread([], true);
    expect(html).toContain("empty");
    expect(html).toContain("Starting MIMIR");
  });

  it("says nothing once it is up", () => {
    expect(thread([])).not.toContain("Starting MIMIR");
  });
});

describe("a turn on screen", () => {
  const turn = [
    { id: "q", role: "user", kind: "text", text: "faster please", mode: "plan" },
    { id: "t1", role: "agent", kind: "tools", seq: 1, tools: [
      { id: "a", name: "read_file", label: "", detail: "cg.f90", status: "ok", kind: "read", startedAt: 0, durationMs: 5 }] },
    { id: "t2", role: "agent", kind: "tools", seq: 2, tools: [
      { id: "b", name: "bash", label: "", detail: "make", status: "ok", kind: "bash", startedAt: 0, durationMs: 5 }] },
    { id: "a1", role: "agent", kind: "text", text: "Done." },
  ] as unknown as ChatMessage[];

  it("folds its steps once it is over, the answer in full", () => {
    const html = thread(turn);
    expect(html).toContain("steps-fold-line");
    expect(html).not.toContain("cg.f90");
    expect(html).toContain("Done.");
  });

  it("keeps the colour of the mode it was sent in", () => {
    expect(thread(turn)).toContain('class="chat-message user" data-mode="plan"');
  });
});

describe("the panel of the latest command", () => {
  const ran = (id: string, command: string): ToolActivity => ({
    id, name: "bash", label: "", detail: command, status: "ok", kind: "bash", startedAt: 0,
    exec: { command, stdout: `${command} done`, stderr: "", returncode: 0 },
  });
  const step = { id: "t1", role: "agent", kind: "tools", seq: 1, tools: [ran("a", "make")] } as ChatMessage;

  it("stays open once its step is over, then closes for the next command's", () => {
    expect(thread([step], false, [])).toContain("make done");
    const html = thread([step], false, [ran("b", "ctest")]);
    expect(html).toContain("ctest done");
    expect(html).not.toContain("make done");
  });
});
