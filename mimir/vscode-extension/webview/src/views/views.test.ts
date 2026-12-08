/** MIMIR's states as the drawer draws them: the wording is this side's, the data the server's. */
import { describe, expect, it } from "vitest";
import { orderSections, stateSections } from ".";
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
