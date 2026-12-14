// What the code is made of (`mimir.architecture/1`), as the drawer's Architecture section:
// a few figures, what to look at, and the small map that opens the map tab.

import type { PanelLine, PanelMiniMap, PanelSection } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

const base = (name: string) => name.split("/").pop() || name;

export function architectureSection(data: Data): PanelSection {
  const section = { section: "Architecture", title: "Architecture" };
  const files = num(data.files) ?? 0;
  if (str(data.unmapped)) return { ...section, lines: [], detail: `${str(data.unmapped)} could not be mapped.` };
  if (!files) return { ...section, lines: [], detail: "No Python, C/C++ or Fortran code in this workspace." };
  const breaks = num(data.rule_breaks) ?? 0;
  const cycles = num(data.cycles) ?? 0;
  const languages = arr(data.languages).map(obj).map((l) => `${str(l.lang)} ${num(l.files) ?? 0}`);
  const lines: PanelLine[] = [
    { label: "code", value: `${files} files · ${num(data.modules) ?? 0} modules` },
    { label: "languages", value: languages.join(", ") },
    { label: "rule breaks", value: breaks ? `${breaks} · ${base(str(data.first_break))}` : "none",
      state: breaks ? "warn" : "" },
    { label: "cycles", value: cycles ? `${cycles} between modules` : "none", state: cycles ? "warn" : "" },
  ];
  const bindings = num(data.bindings) ?? 0;
  if (bindings) lines.push({ label: "across languages", value: `${bindings} bindings` });
  const unresolved = num(data.unresolved) ?? 0;
  if (unresolved) lines.push({ label: "not placed", value: `${unresolved} references` });
  if (bool(data.truncated)) {
    lines.push({ label: "scan", value: `stopped at ${num(data.max_files) ?? "?"} files`, state: "warn" });
  }
  const map: PanelMiniMap = {
    components: arr(data.components).map(obj).map((c) => ({
      id: str(c.id), name: str(c.name), tier: num(c.tier) ?? 0, files: num(c.files) ?? 0,
      breaks: num(c.breaks) ?? 0, cycles: num(c.cycles) ?? 0,
    })),
    links: arr(data.links).map(obj).map((l) => ({
      from: str(l.from), to: str(l.to), n: num(l.n) ?? 0, breaks: num(l.breaks) ?? 0,
    })),
  };
  const summary = `${files} files · ${breaks ? `${breaks} rule break${breaks === 1 ? "" : "s"}` : "no rule break"}`;
  return { ...section, summary, lines, open: "code_map", map };
}
