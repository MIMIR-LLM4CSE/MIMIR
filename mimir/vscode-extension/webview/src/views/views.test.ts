/** MIMIR's states as the drawer draws them: the wording is this side's, the data the server's. */
import { describe, expect, it } from "vitest";
import { orderSections, readsFor, stateSections } from ".";
import type { PanelSection, StateEntry } from "../types";

const entry = (name: string, schema: string, data: Record<string, unknown>): StateEntry =>
  ({ uri: `mimir://${name}`, name, schema, data });

const machine = (over: Record<string, unknown> = {}) => entry("machine", "mimir.machine/1", {
  schema: "mimir.machine/1", probed: true, probed_at: "2026-12-08T10:00:00Z", host: "login01",
  cpu: { model: "EPYC 9654", arch: "x86_64", logical_cpus: 192, simd: ["avx2"] },
  memory_gb: 768, gpu: { present: true, vendors: ["nvidia"], devices: [{ name: "A100" }, { name: "A100" }] },
  scheduler: { here: true, kind: "slurm" }, ...over,
});

describe("the Machine section", () => {
  it("says the host in a few lines", () => {
    const [section] = stateSections([machine()]);
    expect(section.section).toBe("Machine");
    expect(section.lines).toEqual([
      { label: "host", value: "login01" },
      { label: "cpu", value: "EPYC 9654 × 192" },
      { label: "memory", value: "768 GB" },
      { label: "gpu", value: "2 × A100" },
    ]);
    expect(section.detail).toContain("see Cluster");
    expect(section.detail).toContain("2026-12-08T10:00:00Z");
  });

  it("names the architecture when the CPU has no model, and a GPU it could not list by vendor", () => {
    const [section] = stateSections([machine({
      cpu: { model: "", arch: "aarch64", logical_cpus: 72 },
      gpu: { present: true, vendors: ["amd"], devices: [] }, scheduler: { here: false },
    })]);
    expect(section.lines).toContainEqual({ label: "cpu", value: "aarch64 × 72" });
    expect(section.lines).toContainEqual({ label: "gpu", value: "amd" });
    expect(section.detail).not.toContain("Cluster");
  });

  it("says when the machine could not be probed", () => {
    const [section] = stateSections([entry("machine", "mimir.machine/1", { probed: false })]);
    expect(section.lines).toEqual([]);
    expect(section.detail).toBe("The machine could not be probed.");
  });
});

describe("a state of a schema unknown here", () => {
  it("is shown by its fields rather than not at all", () => {
    const [section] = stateSections([entry("weather", "acme.weather/3",
      { schema: "acme.weather/3", sky: "clear", wind: { speed: 3, dir: "N" }, alerts: ["fog"] })]);
    expect(section.title).toBe("Weather");
    expect(section.lines).toEqual([
      { label: "sky", value: "clear" },
      { label: "wind.speed", value: "3" },
      { label: "wind.dir", value: "N" },
      { label: "alerts", value: "fog" },
    ]);
  });

  it("is not drawn when it has nothing to say", () => {
    expect(stateSections([entry("empty", "acme.empty/1", { schema: "acme.empty/1" })])).toEqual([]);
  });

  it("covers another version of a schema MIMIR ships", () => {
    const [section] = stateSections([entry("machine", "mimir.machine/2", { host: "h" })]);
    expect(section.lines).toEqual([{ label: "host", value: "h" }]);
  });
});

describe("the drawer's order", () => {
  const s = (section: string): PanelSection => ({ section, title: section, lines: [] });
  it("reads from the machine outwards, a section of no known place last", () => {
    const ordered = orderSections([s("Optimisation"), s("Weather"), s("Cluster"), s("Machine"), s("Architecture")]);
    expect(ordered.map((x) => x.section)).toEqual(["Machine", "Cluster", "Architecture", "Optimisation", "Weather"]);
  });
});

describe("the Architecture section", () => {
  const arch = (over: Record<string, unknown> = {}) => entry("architecture", "mimir.architecture/1", {
    schema: "mimir.architecture/1", root: "/w", files: 120, modules: 14,
    languages: [{ lang: "cpp", files: 90 }, { lang: "python", files: 30 }],
    rule_breaks: 2, first_break: "src/mesh/mesh.cc", cycles: 0, bindings: 3, unresolved: 0,
    truncated: false, max_files: 20000,
    components: [{ id: "src/mesh", name: "mesh", tier: 1, files: 40, breaks: 2, cycles: 0 }],
    links: [{ from: "src/mesh", to: "src/core", n: 5, breaks: 1 }], ...over,
  });

  it("says what the code is made of, what to look at, and opens the map", () => {
    const [section] = stateSections([arch()]);
    expect(section.lines).toEqual([
      { label: "code", value: "120 files · 14 modules" },
      { label: "languages", value: "cpp 90, python 30" },
      { label: "rule breaks", value: "2 · mesh.cc", state: "warn" },
      { label: "cycles", value: "none", state: "" },
      { label: "across languages", value: "3 bindings" },
    ]);
    expect(section.open).toBe("code_map");
    expect(section.map?.components[0].name).toBe("mesh");
    expect(section.map?.links).toEqual([{ from: "src/mesh", to: "src/core", n: 5, breaks: 1 }]);
  });

  it("says a scan cut short and a workspace with no code", () => {
    expect(stateSections([arch({ truncated: true })])[0].lines)
      .toContainEqual({ label: "scan", value: "stopped at 20000 files", state: "warn" });
    const [empty] = stateSections([arch({ files: 0 })]);
    expect(empty.lines).toEqual([]);
    expect(empty.detail).toContain("No Python");
  });
});

describe("the Optimisation section", () => {
  const run = (n: number, verdict: string, value: number | null, best: number, over = {}) =>
    ({ n, run_id: `r${n}`, axis: `axis${n}`, value, verdict, feasible: true, retired: false, neutral: false, best, ...over });
  const opt = (session: Record<string, unknown> | null, over: Record<string, unknown> = {}) =>
    entry("optimisation", "mimir.optimisation/1", {
      schema: "mimir.optimisation/1",
      sessions: [{ name: "solver", root: "/w", here: true, pick: "solver" }],
      selected: session ? "solver" : "", pinned: false,
      ...(session ? { session: { name: "solver", root: "/w", here: true, state: "done", metric: "time_s",
        goal: "min", benchmark: "bench", baseline: 10, best: { run_id: "r1", value: 8 }, machine: null,
        hottest: null, runs: [], ...session } } : {}),
      ...over,
    });

  it("draws the runs as a curve, the best after each, and opens the map", () => {
    const [section] = stateSections([opt({ runs: [run(1, "accept", 8, 8), run(2, "reject", 9, 8),
      run(3, "incomparable", 7, 8), run(4, "reject", null, 8, { feasible: false }), run(5, "accept", 7.5, 7.5, { retired: true })] })]);
    expect(section.chart?.points.map((p) => p.kind)).toEqual(["kept", "not kept", "elsewhere", "failed", "retired"]);
    expect([section.chart?.baseline, section.chart?.best, section.chart?.tried, section.chart?.kept]).toEqual([10, 8, 5, 1]);
    expect(section.open).toBe("code_map");
    expect(section.lines).toEqual([
      { label: "proxy", value: "solver" },
      { label: "state", value: "done", state: "" },
      { label: "benchmark", value: "bench" },
    ]);
  });

  it("says the metric and the best before any run has settled", () => {
    const [section] = stateSections([opt({ state: "running" })]);
    expect(section.chart).toBeUndefined();
    expect(section.lines).toContainEqual({ label: "state", value: "running", state: "running" });
    expect(section.lines).toContainEqual({ label: "best so far", value: "8 (r1)" });
  });

  it("warns before the run that this host is not the session's machine", () => {
    const [section] = stateSections([opt({ machine: { host: "node042", here: "different" } })]);
    expect(section.lines).toContainEqual({ label: "measured on", value: "node042" });
    expect(section.lines.find((l) => l.label === "here")).toMatchObject({ state: "warn" });
    const [same] = stateSections([opt({ machine: { host: "node042", here: "same" } })]);
    expect(same.lines).toContainEqual({ label: "measured on", value: "node042 (this machine)" });
  });

  it("names where the best run spends its time", () => {
    const [section] = stateSections([opt({ hottest: { file: "src/solver/kernel.cpp", share: 0.41, kernel: "stencil", kernel_share: 0.6 } })]);
    expect(section.lines).toContainEqual({ label: "hottest", value: "kernel.cpp · 41% of the best run · GPU stencil · 60%" });
  });

  it("offers the proxies to follow, one living elsewhere named with its root", () => {
    const sessions = [{ name: "a", root: "/w", here: true, pick: "a" },
      { name: "far", root: "/home/ada/scratch/p", here: false, pick: "far@/home/ada/scratch/p" }];
    const [none] = stateSections([opt(null, { sessions })]);
    expect(none.detail).toBe("Pick the proxy to follow.");
    expect(none.choice?.options).toEqual([{ value: "", label: "pick one" }, { value: "a", label: "a" },
      { value: "far@/home/ada/scratch/p", label: "far · ~/scratch/p" }]);
    const [far] = stateSections([opt({ name: "far", root: "/home/ada/scratch/p", here: false },
      { sessions, selected: "far@/home/ada/scratch/p", pinned: true })]);
    expect(far.choice?.value).toBe("far@/home/ada/scratch/p");
    expect(far.lines[0]).toEqual({ label: "lives in", value: "/home/ada/scratch/p" });
  });

  it("says when there is no session at all", () => {
    const [section] = stateSections([opt(null, { sessions: [] })]);
    expect(section.choice).toBeUndefined();
    expect(section.detail).toBe("No optimisation session in this workspace.");
  });

  it("sends the reader's pick back as the state's read", () => {
    expect(readsFor({ Optimisation: "far@/x", Cluster: "y" })).toEqual({ optimisation: { pick: "far@/x" } });
  });
});

describe("the Bench section", () => {
  const point = (trial: number, verdict: string, value: number | null, kept: boolean, best: number, note = "") =>
    ({ trial, verdict, kind: "", value, kept, best, note });
  const bench = (name: string, over: Record<string, unknown> = {}) => ({
    bench: name, target: "local", goal: { metric: "time_s", direction: "min" },
    campaign: { id: "c1", status: "active" }, baseline: 2, best: { trial: 0, value: 2 }, trials: 0,
    running: null, points: [point(0, "baseline", 2, true, 2)], ...over,
  });
  const state = (benches: Record<string, unknown>[], over: Record<string, unknown> = {}) =>
    entry("bench", "mimir.bench/1", { benches, selected: benches.length === 1 ? benches[0].bench : "",
      pinned: false, ...over });

  it("draws the trials as a curve, the baseline first and the best after each", () => {
    const [section] = stateSections([state([bench("kern", { best: { trial: 1, value: 1 }, points: [
      point(0, "baseline", 2, true, 2), point(1, "accept", 1, true, 1, "halve"),
      point(2, "reject", 1.5, false, 1), point(3, "reject", null, false, 1), point(4, "incomparable", 0.9, false, 1)] })])]);
    expect(section.section).toBe("Bench");
    expect(section.chart?.points.map((p) => p.kind)).toEqual(["kept", "kept", "not kept", "failed", "elsewhere"]);
    expect([section.chart?.baseline, section.chart?.best, section.chart?.tried, section.chart?.kept]).toEqual([2, 1, 4, 1]);
    expect(section.chart?.points[1].axis).toBe("halve");
    expect(section.lines).toEqual([
      { label: "bench", value: "kern" }, { label: "target", value: "local" }, { label: "state", value: "open" }]);
  });

  it("says the baseline before a trial, and a trial running", () => {
    const [section] = stateSections([state([bench("kern", { running: 1, target: "slurm:gpu" })])]);
    expect(section.chart).toBeUndefined();
    expect(section.lines).toContainEqual({ label: "state", value: "trial 1 running", state: "running" });
    expect(section.lines).toContainEqual({ label: "target", value: "slurm:gpu" });
    expect(section.lines).toContainEqual({ label: "baseline", value: "2 time_s" });
  });

  it("offers the benches to follow, and sends the pick back", () => {
    const [none] = stateSections([state([bench("a"), bench("b")])]);
    expect(none.detail).toBe("Pick the bench to follow.");
    expect(none.choice?.options.map((o) => o.value)).toEqual(["", "a", "b"]);
    const [b] = stateSections([state([bench("a"), bench("b")], { selected: "b", pinned: true })]);
    expect(b.choice?.value).toBe("b");
    expect(readsFor({ Bench: "b" })).toEqual({ bench: { pick: "b" } });
  });

  it("is not drawn in a workspace without a bench", () => {
    expect(stateSections([state([])])).toEqual([]);
  });

  it("comes before the optimisation in the drawer", () => {
    const s = (name: string): PanelSection => ({ section: name, title: name, lines: [] });
    expect(orderSections([s("Optimisation"), s("Bench"), s("Machine")]).map((x) => x.section))
      .toEqual(["Machine", "Bench", "Optimisation"]);
  });
});
