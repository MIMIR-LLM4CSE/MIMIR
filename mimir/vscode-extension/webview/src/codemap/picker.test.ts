import { describe, expect, it } from "vitest";
import { Picker, pickerHtml, rootOf, treeName, type ProxyMeta, type Tree } from "./picker";

const meta: ProxyMeta[] = [
  { name: "pa", branch: "", metric: "time_s", goal: "min", steps: 2, gain: 0.1, frozen: "", merge: false, sources: [] },
];
const trees: Tree[] = [
  { root: "/ws", here: true, proxies: [] },
  { root: "/scratch/copy", here: false, proxies: ["solver", "kernel"] },
];
const host = { choose: () => undefined, prompt: () => undefined };

describe("the other trees in the picker", () => {
  it("lists them, the workspace by name, each with its proxies", () => {
    const html = pickerHtml(meta, "", "pa", true, new Set(), "/far", trees);
    expect(html).toContain('<div class="pick-group">Other trees</div>');
    expect(html).toContain('data-root="" title="Map /ws">this workspace</button>');
    expect(html).toContain('data-root="/scratch/copy" title="Map /scratch/copy and its proxies">copy</button>');
    expect(html).toContain("2 proxies");
    expect(html).toContain("no proxy");
    // The tree drawn is on the button; one proxy offers neither "every proxy" nor Merge.
    expect(html).toContain('<span class="pick-label" title="pa · far">');
    expect(html).not.toContain("data-tick-all");
    expect(html).not.toContain("data-merge");
  });

  it("names a tree by its directory", () => {
    expect(treeName("/scratch/copy/")).toBe("copy");
    expect(rootOf({ here: true, root: "/ws" })).toBe("");
    expect(rootOf({ here: false, root: "/far" })).toBe("/far");
    expect(rootOf(undefined)).toBe("");
  });
});

describe("the tree a pick is in", () => {
  it("is asked with the pick, and asked again once when an answer draws another", () => {
    const picker = new Picker("solver", host, "/far");
    expect(picker.query()).toEqual({ root: "/far", proxy: "solver" });
    // The drawer opened the map on the workspace's latest session.
    expect(picker.answer({ here: true, root: "/ws", proxy: "pa", latest: "pa", proxies: ["pa"] })).toBe("again");
    expect(picker.query()).toEqual({ root: "/far", proxy: "solver" });
    const far = { here: false, root: "/far", proxy: "solver", latest: "kernel", proxies: ["solver", "kernel"] };
    expect(picker.answer(far)).toBe("same");
    expect(picker.root).toBe("/far");
  });

  it("follows an answer that still draws another tree, and moves back to the workspace on demand", () => {
    const picker = new Picker("", host, "/gone");
    expect(picker.answer({ here: true, root: "/ws", proxies: [] })).toBe("again");
    expect(picker.answer({ here: true, root: "/ws", proxies: [] })).toBe("moved");
    expect(picker.root).toBe("");
    picker.leave("/scratch/copy");
    expect(picker.query()).toEqual({ root: "/scratch/copy" });
    picker.leave("");
    expect(picker.query()).toEqual({});
  });
});
