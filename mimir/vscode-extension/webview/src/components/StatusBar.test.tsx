import { describe, it, expect } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { StatusBar } from "./StatusBar";

const noop = () => {};
const bar = (over: Partial<React.ComponentProps<typeof StatusBar>> = {}) =>
  renderToStaticMarkup(
    <StatusBar
      connection="connected" title="Slow solver" runningSubAgents={0} drawerOpen={false}
      onToggleDrawer={noop} onNewSession={noop} onCancelConnect={noop}
      {...over}
    />,
  );

describe("StatusBar", () => {
  it("names the conversation on screen", () => {
    expect(bar()).toContain(">Slow solver<");
  });

  it("counts the sub-agents at work on the drawer's button", () => {
    expect(bar({ runningSubAgents: 2 })).toContain('class="subagent-badge">2<');
    expect(bar()).not.toContain("subagent-badge");
  });

  it("offers a way out of a connection being made, and only then", () => {
    expect(bar({ connection: "connecting" })).toContain(">Cancel<");
    expect(bar()).not.toContain(">Cancel<");
  });

  it("offers to disconnect when the composer's menu is not there to", () => {
    expect(bar({ onDisconnect: noop })).toContain(">Disconnect<");
    expect(bar()).not.toContain(">Disconnect<");
  });
});
