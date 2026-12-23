/** Reasoning and edited files stay as the reader left them when their step is drawn anew. */
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { ChatMessage } from "./ChatMessage";
import { RowChoices } from "../hooks/useRowChoice";
import type { ChatMessage as Message } from "../types";

const drawn = (message: Message, opened: string[] = []) =>
  renderToStaticMarkup(
    <RowChoices.Provider value={new Map(opened.map((key) => [key, true]))}>
      <ChatMessage message={message} />
    </RowChoices.Provider>,
  );

describe("a step drawn anew", () => {
  it("keeps its reasoning open", () => {
    const thought: Message = { id: "r1", role: "agent", kind: "thinking", text: "hm" };
    expect(drawn(thought)).not.toMatch(/<details[^>]* open/);
    expect(drawn(thought, ["r1"])).toMatch(/<details[^>]* open/);
  });

  it("keeps the diff of the one file that was open", () => {
    const edit: Message = {
      id: "e1", role: "agent", kind: "editing",
      diffs: [{ file: "src/a.py", patch: "@@ -1 +1 @@\n-old_a\n+new_a" },
              { file: "src/b.py", patch: "@@ -1 +1 @@\n-old_b\n+new_b" }],
    };
    expect(drawn(edit)).not.toContain("file-diff-body");
    const html = drawn(edit, ["e1:src/b.py"]);
    expect(html).toContain("Show diff: src/a.py");
    expect(html).toContain("Hide diff: src/b.py");
    expect(html.match(/file-diff-body/g)).toHaveLength(1);
  });
});
