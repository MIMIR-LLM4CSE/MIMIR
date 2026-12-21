import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ContextRing, contextReading } from "./ContextRing";

const usage = (used: number, over = {}) =>
  ({ used_tokens: used, total_tokens: 110_000, reserved_tokens: 10_000, ...over });

describe("the context ring", () => {
  it("reads against what is usable, not the whole window", () => {
    expect(contextReading(usage(50_000))).toMatchObject({ pct: 50, level: "ok", label: "50%" });
    expect(contextReading(usage(75_000)).level).toBe("warn");
    expect(contextReading(usage(95_000)).level).toBe("full");
  });

  it("says a floor for what it is", () => {
    expect(contextReading(usage(95_000, { provisional: true }))).toMatchObject({ level: "floor", label: "≥95%" });
  });

  it("writes the figure out once it needs attention, and stays a ring before", () => {
    const ring = (n: number) => renderToStaticMarkup(<ContextRing usage={usage(n)} />);
    expect(ring(50_000)).not.toContain("ctx-ring-label");
    expect(ring(75_000)).toContain(">75%<");
    expect(ring(103_000)).toContain(">+3.0K over<");
  });
});
