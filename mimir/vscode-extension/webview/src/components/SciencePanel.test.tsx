/** The drawer renders what the servers said; a section that offers a view gets the
 *  button that opens it, and only that section. */
import { beforeAll, describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { SciencePanel } from "./SciencePanel";
import type { PanelSection } from "../types";

beforeAll(() => {
  // The drawer reads the window's width for its own; the static render has no window.
  (globalThis as { window?: unknown }).window ??= { innerWidth: 1200 };
});

const architecture: PanelSection = {
  section: "Architecture",
  title: "Architecture",
  lines: [{ label: "code", value: "271 files · 56 modules" }],
  open: "code_map",
  map: {
    components: [
      { id: "src/solver", name: "solver", tier: 1, files: 52, breaks: 0, cycles: 1 },
      { id: "src/core", name: "core", tier: 0, files: 6, breaks: 1, cycles: 0 },
    ],
    links: [{ from: "src/solver", to: "src/core", n: 12, breaks: 0 }],
  },
};
const machine: PanelSection = {
  section: "Machine",
  title: "Machine",
  lines: [{ label: "cpu", value: "x86_64" }],
};

function render(sections: PanelSection[]): string {
  const none = () => undefined;
  return renderToStaticMarkup(
    <SciencePanel sections={sections} runs={[]} onCancelRun={none} onCall={none} onChoose={none} onRefresh={none}
      agentReady onPrompt={none} onOpenView={none} />,
  );
}

describe("a section that offers a view", () => {
  it("shows the button that opens the code map", () => {
    expect(render([architecture])).toContain(">Open map</button>");
  });

  it("draws its components, highest tier first, with their flags", () => {
    const html = render([architecture]);
    expect(html.indexOf("solver")).toBeLessThan(html.indexOf(">core<"));
    expect(html).toContain("↻ 1");
    expect(html).toContain("✕ 1");
  });

  it("is the only one that does", () => {
    expect(render([machine])).not.toContain("Open map");
  });
});

describe("the optimisation's curve", () => {
  const optimisation: PanelSection = {
    section: "Optimisation",
    title: "Optimisation",
    lines: [{ label: "bench", value: "solver" }],
    open: "code_map",
    chart: {
      metric: "time_s", goal: "min", baseline: 10, best: 8, tried: 3, kept: 1,
      points: [
        { n: 1, run: "r1", axis: "tiling", value: 8, kind: "kept", best: 8 },
        { n: 2, run: "r2", axis: "simd", value: 9, kind: "not kept", best: 8 },
        { n: 3, run: "r3", axis: "omp", value: null, kind: "failed", best: 8 },
      ],
    },
  };

  it("heads the section with the best and what it won over the baseline", () => {
    const html = render([optimisation]);
    expect(html).toContain("best time_s");
    expect(html).toContain(">8</span>");
    expect(html).toContain("−20% · 1.25×");
    expect(html).toContain("3 tried · 1 kept");
  });

  it("draws every run, the best so far and the baseline", () => {
    const html = render([optimisation]);
    expect(html.match(/science-curve-point/g)).toHaveLength(3);
    expect(html).toContain("science-curve-best-line");
    expect(html).toContain("science-curve-baseline");
    expect(html).toContain("is-failed");
  });

  it("reads out the latest run until another is hovered", () => {
    expect(render([optimisation])).toContain("#3 · omp");
  });

  it("starts a curve listing the baseline at it, and a time never below zero", () => {
    const points = [
      { n: 0, run: "t0", axis: "baseline", value: 3.93, kind: "kept", best: 3.93 },
      { n: 1, run: "t1", axis: "loops", value: 0.16, kind: "kept", best: 0.16 },
    ];
    const html = render([{ ...optimisation,
      chart: { ...optimisation.chart!, baseline: 3.93, best: 0.16, points } }]);
    const ticks = [...html.matchAll(/science-curve-tick"[^>]*>(.*?)<\/text>/g)].map((m) => m[1]);
    expect(ticks[1]).toBe("0");
    expect(ticks[2]).toBe("baseline");
  });

  it("draws nothing for a section without a curve", () => {
    expect(render([machine])).not.toContain("science-curve");
  });

  it("offers the proxies to show, the one shown selected", () => {
    const html = render([{
      ...optimisation,
      choice: {
        label: "bench", value: "b",
        options: [{ value: "", label: "pick one" }, { value: "a", label: "a" },
                  { value: "b", label: "b" }],
      },
    }]);
    expect(html).toContain('class="science-choice"');
    expect(html).toContain(">pick one</option>");
    expect(html).toMatch(/<option value="b" selected="">b<\/option>/);
  });

  it("offers no pick to a section without one", () => {
    expect(render([optimisation])).not.toContain("science-choice");
  });
});

describe("the runs on a cluster", () => {
  it("say where they are, in the colour of whoever launched them", () => {
    const cluster: PanelSection = {
      section: "Cluster",
      title: "Cluster",
      lines: [],
      groups: [{
        id: "host:hpc1", label: "hpc1",
        badges: [
          { job_key: "1", state: "running", partitions: ["gpu"], nodes: ["gpu007"],
            origin: { kind: "main" } },
          { job_key: "2", state: "pending", partitions: ["cpu"], job_id: "2",
            origin: { kind: "subagent", label: "sweep" } },
        ],
      }],
    };
    const html = render([cluster]);
    expect(html).toMatch(/class="science-badge is-main is-running"[^>]*>gpu · gpu007</);
    expect(html).toMatch(/class="science-badge is-subagent"[^>]*>cpu · 2</);
  });
});

describe("the sections the reader folded", () => {
  function withStorage(held: string | null, body: () => void): void {
    const win = globalThis.window as { localStorage?: unknown };
    const before = win.localStorage;
    win.localStorage = { getItem: () => held, setItem: () => undefined };
    try {
      body();
    } finally {
      win.localStorage = before;
    }
  }

  it("stay folded when the drawer opens again", () => {
    withStorage(JSON.stringify({ Machine: true }), () => {
      const html = render([architecture, machine]);
      expect(html).toMatch(/science-section is-folded[^>]*>\s*<button[^>]*aria-controls="ps-Machine"/);
      expect(html).not.toMatch(/is-folded[^>]*>\s*<button[^>]*aria-controls="ps-Architecture"/);
    });
  });

  it("are none when the storage holds nothing readable", () => {
    withStorage("not json", () => {
      expect(render([architecture, machine])).not.toContain("is-folded");
    });
  });
});
