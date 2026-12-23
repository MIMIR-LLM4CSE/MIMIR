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

  it("sums itself up under its title: the host and its CPU", () => {
    expect(stateSections([machine()])[0].summary).toBe("login01 · EPYC 9654 × 192");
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
    const ordered = orderSections([s("Bench"), s("Weather"), s("Cluster"), s("Machine"), s("Architecture")]);
    expect(ordered.map((x) => x.section)).toEqual(["Machine", "Cluster", "Architecture", "Bench", "Weather"]);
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

  it("draws a rebaseline as the base of what follows, every value on the start's scale", () => {
    const refused = { ...point(2, "reject", null, false, 1), kind: "crashed", base: true };
    const rebaselined = { ...point(3, "baseline", 3, true, 3), kind: "rebaseline", base: true, on_start: 1 };
    const [section] = stateSections([state([bench("kern", { best: { trial: 4, value: 2.7, on_start: 0.9 }, points: [
      point(0, "baseline", 2, true, 2), point(1, "accept", 1, true, 1), refused, rebaselined,
      { ...point(4, "accept", 2.7, true, 2.7), on_start: 0.9 }] })])]);
    expect(section.chart?.points.map((p) => [p.kind, p.value])).toEqual(
      [["kept", 2], ["kept", 1], ["failed", null], ["rebaseline", 1], ["kept", 0.9]]);
    expect([section.chart?.best, section.chart?.tried, section.chart?.kept]).toEqual([0.9, 2, 2]);
  });

  it("tells a new configuration from the same one measured again", () => {
    const faster = { ...point(2, "baseline", 0.5, true, 0.5, "run.cmd = './fast'"), kind: "rebaseline", base: true,
      on_start: 0.5, configured: ["run"] };
    const [section] = stateSections([state([bench("kern", { best: { trial: 2, value: 0.5, on_start: 0.5 }, points: [
      point(0, "baseline", 2, true, 2), point(1, "accept", 1, true, 1), faster] })])]);
    expect(section.chart?.points[2]).toMatchObject({ kind: "reconfigured", value: 0.5, axis: "run.cmd = './fast'" });
    expect([section.chart?.best, section.chart?.tried]).toEqual([0.5, 1]);
  });

  it("says the baseline before a trial, and a trial running", () => {
    const [section] = stateSections([state([bench("kern", { running: 1, target: "slurm:gpu" })])]);
    expect(section.chart).toBeUndefined();
    expect(section.lines).toContainEqual({ label: "state", value: "trial 1 running", state: "running" });
    expect(section.lines).toContainEqual({ label: "target", value: "slurm:gpu" });
    expect(section.lines).toContainEqual({ label: "baseline", value: "2 time_s" });
  });

  it("sums itself up under its title: the bench followed and where it stands", () => {
    expect(stateSections([state([bench("kern", { running: 1 })])])[0].summary).toBe("kern · trial 1 running");
    expect(stateSections([state([bench("kern")])])[0].summary).toBe("kern · open");
  });

  it("says the gain left to the bound, and a best under its last checks", () => {
    const [open] = stateSections([state([bench("kern", { bound: 0.5, left_pct: 12.345 })])]);
    expect(open.lines).toContainEqual({ label: "left to the bound", value: "12.35 %" });
    const [closing] = stateSections([state([bench("kern", { running: 3, doing: "final" })])]);
    expect(closing.lines).toContainEqual({ label: "state", value: "checking the best before closing", state: "running" });
  });

  it("names the last check the closed campaign's best failed", () => {
    const closed = (final: Record<string, unknown>) => stateSections([state([bench("kern", {
      campaign: null, previous: { campaign: { id: "c1", status: "ended" }, baseline: 2, best: { trial: 1, value: 1 }, final } })])])[0].lines;
    expect(closed({ state: "done", checks: [{ check: "gain", status: "ok" }, { check: "memory", status: "failed" }] }))
      .toContainEqual({ label: "last checks", value: "failed: memory", state: "warn" });
    expect(closed({ state: "done", checks: [{ check: "gain", status: "ok" }, { check: "memory", status: "not run" }] }))
      .toContainEqual({ label: "last checks", value: "1 passed, 1 not run" });
  });

  it("says the disk a bench takes, marked past the size the server warns at", () => {
    const [small] = stateSections([state([bench("kern", { bytes: 340 * 1024 ** 2, warn_bytes: 5 * 1024 ** 3 })])]);
    expect(small.lines).toContainEqual({ label: "disk", value: "340 MB" });
    const [big] = stateSections([state([bench("kern", { bytes: 6 * 1024 ** 3, warn_bytes: 5 * 1024 ** 3 })])]);
    expect(big.lines).toContainEqual({ label: "disk", value: "6.0 GB", state: "warn" });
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

  it("draws the last campaign until one holds a trial, and says why its setup failed", () => {
    const previous = { campaign: { id: "c1", status: "ended", ended: "2026-12-14T22:54:48+00:00" },
      baseline: 2, best: { trial: 1, value: 1, on_start: 1 }, trials: 1 };
    const [section] = stateSections([state([bench("kern", {
      campaign: null, baseline: null, best: null, previous,
      setup_failed: { stopped_at: "run", cause: "n224: draw 0 exited 1", stderr_tail: "all CUDA-capable devices are busy" },
      points: [point(0, "baseline", 2, true, 2), point(1, "accept", 1, true, 1)] })])]);
    expect([section.chart?.baseline, section.chart?.best, section.chart?.tried]).toEqual([2, 1, 1]);
    expect(section.lines).toContainEqual({ label: "state", value: "setup failed at the run", state: "warn" });
    expect(section.lines.find((l) => l.label === "last campaign")?.value).toMatch(/^ended \S/);
    expect(section.detail).toBe("n224: draw 0 exited 1 — all CUDA-capable devices are busy");
    const [measuring] = stateSections([state([bench("kern", {
      campaign: { id: "c2", status: "measuring" }, running: 0, previous, points: [point(0, "baseline", 2, true, 2), point(1, "accept", 1, true, 1)] })])]);
    expect(measuring.chart?.best).toBe(1);
    expect(measuring.lines).toContainEqual({ label: "state", value: "baseline running", state: "running" });
  });

});
