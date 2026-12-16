import { describe, expect, it } from "vitest";
import { modeCovers } from "./approvalUtils";

const TOOL = {};
const INSIDE = { oow_paths: ["/w/.git/config"], path_tag: "runs code later" };
const OUTSIDE = { oow_paths: ["/etc/hosts"], path_tag: "outside workspace" };

describe("modeCovers", () => {
  it("auto answers for the inside of the workspace, auto_all for the outside too", () => {
    expect([TOOL, INSIDE, OUTSIDE].map((c) => modeCovers("manual", c))).toEqual([false, false, false]);
    expect([TOOL, INSIDE, OUTSIDE].map((c) => modeCovers("auto", c))).toEqual([true, true, false]);
    expect([TOOL, INSIDE, OUTSIDE].map((c) => modeCovers("auto_all", c))).toEqual([true, true, true]);
  });

  it("a card that does not say why it holds a path is taken for one that leaves", () => {
    expect(modeCovers("auto", { oow_path: "/x" })).toBe(false);
  });
});
