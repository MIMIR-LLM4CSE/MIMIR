import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ConnectForm } from "./ConnectForm";

const render = (over: Partial<React.ComponentProps<typeof ConnectForm>> = {}) =>
  renderToStaticMarkup(<ConnectForm onFetchModels={() => {}} onConnect={() => {}} {...over} />);

describe("the key field of an addressed endpoint", () => {
  it("opens only once the endpoint has spoken of a key", () => {
    expect(render()).not.toContain('type="password"');
    expect(render({ keyState: { status: "required" } })).toContain('type="password"');
  });

  it("says which key is in use, or refused", () => {
    expect(render({ keyState: { status: "accepted", from: "saved" } })).toContain("Using the key kept");
    expect(render({ keyState: { status: "refused", from: "saved" } })).toContain("no longer accepted");
    expect(render({ keyState: { status: "accepted", from: "env" } })).toContain("<code>$VLLM_API_KEY</code>");
    expect(render({ backend: "ray", keyState: { status: "refused", from: "env" } }))
      .toContain("<code>$RAY_API_KEY</code>");
  });

  it("opens on an answer without a model list, whether or not it came with an error", () => {
    for (const modelsError of [null, "A server answers, but it has no model list."]) {
      const form = render({ keyState: { status: "unclear" }, modelsProbed: true, modelsError });
      expect(form).toContain('type="password"');
      expect(form).toContain("If this address needs a key");
    }
  });

  it("offers to remember the key when there is one to remember", () => {
    expect(render({ keyState: { status: "accepted", from: "saved" } })).toContain("address and its key");
    expect(render({ keyState: { status: "accepted", from: "env" } })).not.toContain("and its key");
  });
});
