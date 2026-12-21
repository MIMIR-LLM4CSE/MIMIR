import { describe, expect, it } from "vitest";
import { callTokensDetail, formatTokens } from "./tokens";

describe("a step's tokens", () => {
  it("are short on the line", () => {
    expect([0, 999, 1000, 9940, 9960, 34_400].map(formatTokens))
      .toEqual(["0 tok", "999 tok", "1.0k tok", "9.9k tok", "10k tok", "34k tok"]);
  });

  it("say in full what the call wrote and what it read", () => {
    expect(callTokensDetail({ call: 45, result: 1195 }))
      .toBe("About 1,240 tokens of context: 45 for the call, 1,195 for its result");
  });
});
