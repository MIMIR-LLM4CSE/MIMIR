// Where the optimisations stand (`mimir.optimisation/1`), as the drawer's Optimisation
// section: which proxy is followed, its state and machine, the curve of its runs, and
// where its best run spends its time. The reader's pick goes back as `pick`.

import type { PanelChart, PanelChoice, PanelLine, PanelSection } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

/** The curve keeps the latest runs: a drawer a few hundred pixels wide cannot tell more apart. */
const CURVE_MAX_POINTS = 120;

const base = (path: string) => path.split("/").pop() || path;
const pct = (share: number | null) => `${Math.round((share ?? 0) * 100)}%`;
/** A root under a home directory, from its `~`. */
const homed = (root: string) => root.replace(/^\/(?:home|Users)\/[^/]+/, "~");

/** How a run is drawn on the curve: kept moves the best; not kept was measured and lost;
 *  failed measured nothing; elsewhere ran on another machine than the baseline's. */
function kindOf(run: Data): string {
  if (bool(run.retired)) return "retired";
  if (str(run.verdict) === "incomparable") return "elsewhere";
  if (num(run.value) === null || run.feasible === false) return "failed";
  return str(run.verdict) === "accept" ? "kept" : "not kept";
}

function chartOf(session: Data): PanelChart | undefined {
  const runs = arr(session.runs).map(obj);
  if (!runs.length) return undefined;
  const points = runs.map((r) => ({
    n: num(r.n) ?? 0, run: str(r.run_id), axis: str(r.axis), value: num(r.value),
    kind: kindOf(r), best: num(r.best),
  }));
  return {
    metric: str(session.metric) || "time_s",
    goal: str(session.goal) || "min",
    baseline: num(session.baseline),
    best: num(obj(session.best).value) ?? points[points.length - 1].best,
    tried: points.length,
    kept: points.filter((p) => p.kind === "kept").length,
    points: points.slice(-CURVE_MAX_POINTS),
  };
}

function choiceOf(data: Data): PanelChoice | undefined {
  const sessions = arr(data.sessions).map(obj);
  if (!(sessions.length > 1 || (sessions.length && !sessions.some((s) => bool(s.here))))) return undefined;
  return {
    label: "proxy",
    value: bool(data.pinned) ? str(data.selected) : "",
    options: [{ value: "", label: "pick one" },
      ...sessions.map((s) => ({
        value: str(s.pick),
        label: bool(s.here) ? str(s.name) : `${str(s.name)} · ${homed(str(s.root))}`,
      }))],
  };
}

function machineLines(machine: Data): PanelLine[] {
  const host = str(machine.host) || "another machine";
  switch (str(machine.here)) {
    case "same": return [{ label: "measured on", value: `${host} (this machine)` }];
    case "different": return [
      { label: "measured on", value: host },
      { label: "here", value: "different machine — a run taken here would be incomparable", state: "warn" },
    ];
    case "unknown": return [{ label: "measured on", value: host }];
    default: return [];
  }
}

function hottestLine(hottest: Data): PanelLine | null {
  const parts: string[] = [];
  if (str(hottest.file)) parts.push(`${base(str(hottest.file))} · ${pct(num(hottest.share))} of the best run`);
  if (str(hottest.kernel)) parts.push(`GPU ${str(hottest.kernel)} · ${pct(num(hottest.kernel_share))}`);
  return parts.length ? { label: "hottest", value: parts.join(" · ") } : null;
}

export function optimisationSection(data: Data): PanelSection {
  const section = { section: "Optimisation", title: "Optimisation" };
  const choice = choiceOf(data);
  const withChoice = choice ? { choice } : {};
  if (!data.session) {
    const detail = arr(data.sessions).length ? "Pick the proxy to follow." : "No optimisation session in this workspace.";
    return { ...section, lines: [], ...withChoice, detail };
  }
  const session = obj(data.session);
  const chart = chartOf(session);
  // The choice names the proxy shown when there is one to make.
  const lines: PanelLine[] = choice ? [] : [{ label: "proxy", value: str(session.name) }];
  if (!bool(session.here)) lines.push({ label: "lives in", value: str(session.root) });
  const state = str(session.state) || "unknown";
  lines.push({ label: "state", value: state, state: state === "running" || state === "pending" ? "running" : "" });
  if (!chart) {
    // Before a step has settled the curve has nothing to draw: the metric and the best
    // say where it will start.
    lines.push({ label: "metric", value: str(session.metric) || "time_s" });
    const best = obj(session.best);
    if (session.best) lines.push({ label: "best so far", value: `${num(best.value) ?? "?"} (${str(best.run_id) || "?"})` });
  }
  if (str(session.benchmark)) lines.push({ label: "benchmark", value: str(session.benchmark) });
  lines.push(...machineLines(obj(session.machine)));
  const hottest = hottestLine(obj(session.hottest));
  if (hottest) lines.push(hottest);
  return { ...section, lines, ...withChoice, ...(chart ? { chart, open: "code_map" } : {}) };
}
