import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { TogglesPanel } from "./TogglesPanel";

const noop = () => {};
const render = (over: Partial<React.ComponentProps<typeof TogglesPanel>> = {}) =>
  renderToStaticMarkup(
    <TogglesPanel
      servers={[{ name: "files", description: "", enabled: true }]} skills={[]} nudges={[]}
      onToggleServer={noop} onToggleSkill={noop} onToggleNudge={noop} onClose={noop}
      {...over}
    />,
  );

describe("TogglesPanel", () => {
  it("lists an extension pack's nudges, each switchable", () => {
    const html = render({ nudges: [{ name: "doc_nudge", description: "application nudge", enabled: false }] });
    expect(html).toContain(">Nudges<");
    expect(html).toContain("doc_nudge");
    expect(html).toContain('aria-pressed="false"');
  });

  it("has no nudge section when no pack registers one", () => {
    expect(render()).not.toContain(">Nudges<");
  });
});
