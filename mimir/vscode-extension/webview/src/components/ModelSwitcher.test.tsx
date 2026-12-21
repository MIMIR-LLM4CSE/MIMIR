import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ModelSwitcher } from "./ModelSwitcher";

const html = (model: string, served: string[]) =>
  renderToStaticMarkup(<ModelSwitcher model={model} served={served} onSwitch={() => {}} />);

describe("ModelSwitcher", () => {
  it("is a choice only when the endpoint serves another model", () => {
    expect(html("org/big", ["org/big", "org/small"])).toContain('aria-label="Model: big"');
    expect(html("org/big", ["org/small"])).toContain("<button");
    expect(html("org/big", ["org/big"])).not.toContain("<button");
    expect(html("org/big", [])).toContain(">big<");
  });

  it("shows nothing before a model is known", () => {
    expect(html("", ["org/big"])).toBe("");
  });
});
