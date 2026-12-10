// How MIMIR's states are drawn in the drawer. A server publishes data of a versioned
// schema; the harness carries it unread; everything worded, ordered or emphasised is
// decided here, one adapter per schema, a schema unknown here shown by its fields.

import type { PanelSection, StateEntry } from "../types";
import { architectureSection } from "./architecture";
import { benchSection } from "./bench";
import { clusterSection } from "./cluster";
import { genericSection } from "./generic";
import { machineSection } from "./machine";
import { optimisationSection } from "./optimisation";
import type { Data } from "./read";

export { placeRuns } from "./runs";

type Adapter = (data: Data, entry: StateEntry) => PanelSection | null;

/** The adapter of each schema MIMIR ships, by its full name: another version is unknown. */
const ADAPTERS: Record<string, Adapter> = {
  "mimir.machine/1": machineSection,
  "mimir.cluster/1": clusterSection,
  "mimir.architecture/1": architectureSection,
  "mimir.optimisation/1": optimisationSection,
  "mimir.bench/1": benchSection,
};

/** What a section's choice is read back as: the state it reads and the argument. */
const CHOICE_READS: Record<string, [string, string]> = {
  Optimisation: ["optimisation", "pick"],
  Bench: ["bench", "pick"],
};

/** The args each state is read with, from the reader's pick per section. */
export function readsFor(choices: Record<string, string>): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {};
  for (const [section, value] of Object.entries(choices)) {
    const read = CHOICE_READS[section];
    if (read && value) out[read[0]] = { ...(out[read[0]] ?? {}), [read[1]]: value };
  }
  return out;
}

/** The states drawn elsewhere than in the drawer (the map tab's), never read for it. */
export const DRAWN_ELSEWHERE = ["code_map", "optimisation.steps", "bench.map"];

/** Nearest first: this host, the clusters it reaches, the code, what is measured and
 *  optimised in it, the sections a workspace most often has none of. */
const ORDER = ["machine", "cluster", "architecture", "bench", "optimisation"];

/** The drawer's sections for *entries*, a state with nothing to show left out. */
export function stateSections(entries: StateEntry[]): PanelSection[] {
  const out: PanelSection[] = [];
  for (const entry of entries) {
    const data = entry.data && typeof entry.data === "object" ? (entry.data as Data) : {};
    const adapt = ADAPTERS[entry.schema] ?? genericSection;
    const section = adapt(data, entry);
    if (section) out.push(section);
  }
  return out;
}

/** *sections* in the drawer's order; a section of no known place goes last, in turn. */
export function orderSections(sections: PanelSection[]): PanelSection[] {
  const rank = (s: PanelSection) => {
    const i = ORDER.indexOf(s.section.toLowerCase());
    return i < 0 ? ORDER.length : i;
  };
  return sections.map((s, i) => ({ s, i }))
    .sort((a, b) => rank(a.s) - rank(b.s) || a.i - b.i)
    .map(({ s }) => s);
}
