/** What a tool row actually puts on screen.
 *
 *  Rendered rather than asserted piecemeal, because the thing being pinned is a
 *  layout decision: which of the slots — family, description, arg preview —
 *  appear together, and which yield to each other. The rules only make sense as a row.
 */
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { ExecOutput, ToolActivityList } from "./ToolActivityList";
import { RowChoices } from "../hooks/useRowChoice";
import type { ChatMessage, ToolActivity } from "../types";
import { stored } from "../testing/stored";

function row(p: Partial<ToolActivity>): ToolActivity {
  return {
    id: "c1", name: "x", label: "Derived label",
    detail: "", status: "ok", startedAt: 0, durationMs: 12, ...p,
  } as ToolActivity;
}

/** The row as a reader sees it: markup stripped. */
function asRead(tools: ToolActivity[], latestExec?: string): string {
  return renderToStaticMarkup(<ToolActivityList tools={tools} latestExec={latestExec} />)
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const TARGET = { path: "/w/dispatch.py", name: "dispatch.py" };

describe("the tool row", () => {
  it("shows the family, then what the call is doing", () => {
    const html = renderToStaticMarkup(
      <ToolActivityList tools={[row({ kind: "read", doing: "reading the dispatch loop" })]} />
    );
    // The family at full strength, the description dim — the two classes carry that.
    expect(html).toContain('<span class="tool-kind">Read</span>');
    expect(html).toContain('<span class="tool-doing">reading the dispatch loop</span>');
    // The derived label is no longer said, but it is still the tooltip.
    expect(html).toContain('title="Derived label"');
    expect(html).not.toContain(">Derived label<");
  });

  it("keeps the file name as a link beside a description that omits it", () => {
    const read = asRead([row({ kind: "read", doing: "reading the loop", target: TARGET })]);
    expect(read).toBe("Read reading the loop dispatch.py 12ms");
  });

  it("does not say the file name twice when the description names it", () => {
    const read = asRead([
      row({ kind: "edit", doing: "fixing the bound in dispatch.py", target: TARGET }),
    ]);
    expect(read).toBe("Edit fixing the bound in dispatch.py 12ms");
  });

  it("shows the salient argument beside the description", () => {
    // What the call is for, and what it is for *on*. These reached the row through the
    // server's label template until the row stopped showing the label, and the verdict,
    // the url and the job id went off screen with it.
    expect(asRead([row({ kind: "verdict", doing: "recording what the suite showed",
                         detail: "pass" })]))
      .toBe("Verdict recording what the suite showed pass 12ms");
    expect(asRead([row({ kind: "web", doing: "fetching the solver docs",
                         detail: "api.github.com/repos/foo/bar/x.py" })]))
      .toBe("Web fetching the solver docs api.github.com/repos/foo/bar/x.py 12ms");
    expect(asRead([row({ kind: "cluster", doing: "cancelling the stuck allocation",
                         detail: "12345" })]))
      .toBe("Cluster cancelling the stuck allocation 12345 12ms");
  });

  it("leaves the command to its panel, closed or open", () => {
    const ran = row({
      kind: "bash", doing: "running the row-display tests", detail: "pytest -q",
      exec: { command: "pytest -q", stdout: "14 passed", stderr: "", returncode: 0 },
    });
    expect(asRead([ran])).toBe("Bash running the row-display tests 12ms ▸");
    expect(asRead([ran], ran.id))
      .toBe("Bash running the row-display tests 12ms ▾ IN $ pytest -q OUT 14 passed");
  });

  it("is drawn anew as the reader left it, the latest command included", () => {
    const ran = row({ exec: { command: "make", stdout: "built", stderr: "" } });
    const drawn = (choice: boolean, latestExec?: string) => renderToStaticMarkup(
      <RowChoices.Provider value={new Map([[ran.id, choice]])}>
        <ToolActivityList tools={[ran]} latestExec={latestExec} />
      </RowChoices.Provider>);
    expect(drawn(false, ran.id)).not.toContain("built");
    expect(drawn(true)).toContain("built");
  });

  it("keeps the argument of a run whose panel has no command to show", () => {
    const read = asRead([row({
      kind: "bash", doing: "building it", detail: "make", exec: { stdout: "ok", stderr: "" },
    })]);
    expect(read).toBe("Bash building it make 12ms ▸");
  });

  it("does not say a command that has not finished gave no output", () => {
    const exec = { command: "make", stdout: "", stderr: "" };
    const waiting = renderToStaticMarkup(<ExecOutput id="c1" exec={exec} pending />);
    expect(waiting).toContain("no output yet");
    expect(waiting).not.toContain("(no output)");
    expect(renderToStaticMarkup(<ExecOutput id="c1" exec={{ ...exec, returncode: 0 }} />)).toContain("(no output)");
  });

  it("says why a call failed in one line, the rest behind the row", () => {
    const read = asRead([row({
      kind: "bash", status: "error", error: "boom\nand a long trace", doing: "running the whole suite",
      detail: "pytest -q",
      exec: { command: "pytest -q", stdout: "", stderr: "" },
    })]);
    expect(read).toBe("✕ Bash running the whole suite 12ms ▸ boom");
  });

  it("says beside the time what the call costs the context, once it is known", () => {
    const counted = row({ kind: "read", doing: "reading the loop", tokens: { call: 45, result: 1195 } });
    expect(asRead([counted])).toBe("Read reading the loop 12ms 1.2k tok");
    expect(asRead([row({ kind: "read", doing: "reading the loop" })])).not.toContain("tok");
  });

  it("marks a step by the family of its work, red kept for a failure", () => {
    const html = (p: Partial<ToolActivity>) =>
      renderToStaticMarkup(<ToolActivityList tools={[row(p)]} />);
    expect(html({ kind: "read" })).toContain('data-tone="read"');
    expect(html({ kind: "bash" })).toContain('data-tone="run"');
    expect(html({ kind: "bash", status: "error" })).toContain('data-tone="failed"');
    expect(html({ kind: "bash", status: "running" })).toContain("step-dot--live");
  });

  it("gives a preview its own tooltip, since it is the slot that gets cut", () => {
    // Capped at a share of the line and ellipsised there, and the end of a url or a
    // repository path is what the row was for.
    const html = renderToStaticMarkup(
      <ToolActivityList tools={[row({
        kind: "github", doing: "seeing which versions CI covers",
        detail: "MIMIR-LLM4CSE/MIMIR/.github/workflows/ci.yml",
      })]} />
    );
    expect(html).toContain('title="MIMIR-LLM4CSE/MIMIR/.github/workflows/ci.yml"');
  });

  it("falls back to the derived label when the model wrote no description", () => {
    // The family alone is too coarse to read: four tools answer to "Todo", so a bare
    // `Todo` row left no way to tell a checklist being written from one being read.
    const read = asRead([row({
      kind: "todo", doing: undefined, label: "Updating checklist step 2",
    })]);
    expect(read).toBe("Todo Updating checklist step 2 12ms");
  });

  it("keeps a saved plan and the checklist apart", () => {
    // One server holds both, and they are different objects.
    const read = asRead([
      row({ id: "1", kind: "plan", label: "Recording the plan: the refonte" }),
      row({ id: "2", kind: "todo", label: "Writing the checklist", detail: "4 steps" }),
    ]);
    expect(read).toBe(
      "Plan Recording the plan: the refonte 12ms Todo Writing the checklist 4 steps 12ms"
    );
  });

  it("renders a row recorded before the family existed", () => {
    const read = asRead([row({ kind: undefined, doing: undefined, detail: "legacy.py" })]);
    expect(read).toBe("Tool Derived label legacy.py 12ms");
  });

  it("survives the round trip through the stored transcript", () => {
    // Restored rows are rendered as they come back: nothing on one may be unserialisable.
    const restored = JSON.parse(JSON.stringify(
      stored([{
        id: "m1", role: "agent", kind: "tools",
        tools: [row({ kind: "github", doing: "fetching the workflow file" })],
      }] as ChatMessage[])
    )) as ChatMessage[];
    expect(asRead(restored[0].tools!)).toBe("GitHub fetching the workflow file 12ms");
  });
});
