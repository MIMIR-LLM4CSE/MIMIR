// Placing the runs the watchers hold on the machines they run on: a badge on the host's
// row, and on the row of the kind whose nodes it runs on. Generic over the groups:
// a group says `host`, `local` and `nodes`; a run says `scheduler` and `nodes`.

import type { PanelGroup, PanelSection, WatchedRun } from "../types";

/** The nodes a run says it is on: `node` as well as `nodes`, a status op reporting one
 *  machine being as entitled to its own spelling as one reporting a list. */
export function runNodes(run: WatchedRun): string[] {
  const raw = run as unknown as Record<string, unknown>;
  const out = new Set<string>();
  for (const key of ["nodes", "node"]) {
    const value = raw[key];
    const items = typeof value === "string" ? [value] : Array.isArray(value) ? value : [];
    for (const item of items) {
      const name = String(item).trim();
      if (name) out.add(name);
    }
  }
  return [...out].sort();
}

/** Whether *group* is the host *run* runs on. A run naming no scheduler is on this
 *  machine: a detached shell command has none to name, and `local` says this machine. */
function claimsHost(group: PanelGroup, run: WatchedRun): boolean {
  const scheduler = (run.scheduler ?? "").trim();
  return scheduler ? group.host === scheduler : !!group.local;
}

function badge(run: WatchedRun): WatchedRun {
  const nodes = runNodes(run);
  return { ...run, cancellable: !!run.cancellable, ...(nodes.length ? { nodes } : {}) };
}

function descendants(group: PanelGroup): PanelGroup[] {
  return (group.groups ?? []).flatMap((child) => [child, ...descendants(child)]);
}

/** Copies of *groups* with their badges, the keys of the runs placed added to *placed*. */
function placeIn(groups: PanelGroup[], runs: WatchedRun[], placed: Set<string>): PanelGroup[] {
  return groups.map((top) => {
    const host = { ...top, groups: top.groups && clone(top.groups) };
    const mine = runs.filter((run) => claimsHost(host, run));
    if (!mine.length) return host;
    host.badges = mine.map(badge);
    for (const run of mine) {
      placed.add(run.job_key);
      const on = new Set(runNodes(run));
      for (const kind of descendants(host)) {
        if ((kind.nodes ?? []).some((n) => on.has(n))) kind.badges = [...(kind.badges ?? []), badge(run)];
      }
    }
    return host;
  });
}

const clone = (groups: PanelGroup[]): PanelGroup[] =>
  groups.map((g) => ({ ...g, groups: g.groups && clone(g.groups) }));

/** *sections* with each run on its host and its kind; the runs no host claimed apart,
 *  for a flat list: a run the user cannot see is worse than one shown out of place. */
export function placeRuns(sections: PanelSection[], runs: WatchedRun[]):
  { sections: PanelSection[]; unplaced: WatchedRun[] } {
  const placed = new Set<string>();
  const out = sections.map((s) => (s.groups ? { ...s, groups: placeIn(s.groups, runs, placed) } : s));
  return { sections: out, unplaced: runs.filter((run) => !placed.has(run.job_key)) };
}
