import { describe, expect, it } from "vitest";
import { askAttr, askOf, asked } from "./asks";

describe("what the map asks the model", () => {
  const drop = { id: "drop", prompt: "drop_request", args: { request_id: "R3" } };

  it("finds an offer by its id, and nothing the server did not offer", () => {
    expect(askOf([drop], "drop")).toBe(drop);
    expect(askOf([drop], "try")).toBeNull();
    expect(askOf(undefined, "drop")).toBeNull();
  });

  it("adds the reader's args, never over the ones the server fixed", () => {
    expect(asked(drop, { request_id: "R9", note: "x" })).toEqual(
      { type: "prompt", prompt: "drop_request", args: { request_id: "R3", note: "x" } });
  });

  it("carries the ask on a button, escaped", () => {
    expect(askAttr(drop)).toBe(' data-ask="{&quot;type&quot;:&quot;prompt&quot;,&quot;prompt&quot;:&quot;drop_request&quot;,'
      + '&quot;args&quot;:{&quot;request_id&quot;:&quot;R3&quot;}}"');
  });
});
