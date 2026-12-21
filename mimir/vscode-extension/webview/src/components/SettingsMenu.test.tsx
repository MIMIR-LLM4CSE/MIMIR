import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { SettingsMenuView } from "./SettingsMenu";

const noop = () => {};
type Props = React.ComponentProps<typeof SettingsMenuView>;
const settings = {
  thinkingLevel: 3, thinkingProfile: undefined, streaming: true, contextMode: "full",
  enforcement: "light", temperature: { supported: false, value: null }, approvalMode: "manual",
} as unknown as Props["settings"];

const menu = (over: Partial<Props> = {}) =>
  renderToStaticMarkup(
    <SettingsMenuView
      view="root" onView={noop} onClose={noop} settings={settings}
      contextUsage={{ used_tokens: 30_000, total_tokens: 110_000, reserved_tokens: 10_000 }}
      subAgentLevel="explore" onSubAgentLevelChange={noop}
      serverToggles={[{ name: "files", description: "", enabled: true },
                      { name: "web", description: "", enabled: false }]}
      skillToggles={[]} nudgeToggles={[]} send={noop}
      {...over}
    />,
  );
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

describe("SettingsMenu", () => {
  it("says where each setting stands", () => {
    const read = text(menu());
    expect(read).toContain("Thinking medium");
    expect(read).toContain("Context 30% · full");
    expect(read).toContain("Servers 1 of 2");
  });

  it("opens the agent's settings on the one asked for", () => {
    expect(text(menu({ view: "thinking" }))).toContain("Thinking depth");
    expect(text(menu({ view: "thinking" }))).not.toContain("Enforcement");
    expect(text(menu({ view: "other" }))).toContain("Enforcement");
  });

  it("lists an extension pack's nudges, each switchable, and only when there are some", () => {
    const nudgeToggles = [{ name: "doc_nudge", description: "application nudge", enabled: false }];
    expect(text(menu())).not.toContain("Nudges");
    expect(text(menu({ nudgeToggles }))).toContain("Nudges 0 of 1");
    const list = menu({ view: "nudges", nudgeToggles });
    expect(list).toContain("doc_nudge");
    expect(list).toContain('aria-pressed="false"');
  });
});
