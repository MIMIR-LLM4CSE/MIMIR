// Where the benches stand (`mimir.bench/1`), as the drawer's Bench section: which bench
// is followed, its target and campaign, the trial running, the curve of its trials and the
// disk it takes, marked once past the size the server warns at.
// The reader's pick goes back as `pick`.

import type { PanelChart, PanelChoice, PanelLine, PanelSection } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

const fmt = (v: number | null) => (v === null ? "?" : String(Number(v.toPrecision(4))));
/** Bytes as the drawer says them: "340 MB", "5.2 GB". */
const size = (b: number) => (b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : `${Math.round(b / 1024 ** 2)} MB`);

/** How a trial is drawn on the curve: kept moves the best; not kept was measured and lost;
 *  failed measured nothing; elsewhere ran on another machine than the baseline's. */
function kindOf(point: Data): string {
  if (str(point.verdict) === "incomparable") return "elsewhere";
  if (num(point.value) === null) return "failed";
  return bool(point.kept) ? "kept" : "not kept";
}

function chartOf(bench: Data): PanelChart | undefined {
  const points = arr(bench.points).map(obj).map((p) => ({
    n: num(p.trial) ?? 0, run: `trial ${str(p.trial)}`, axis: str(p.note), value: num(p.value),
    kind: kindOf(p), best: num(p.best),
  }));
  if (points.length < 2) return undefined;
  const goal = obj(bench.goal);
  return {
    metric: str(goal.metric) || "time_s",
    goal: str(goal.direction) === "max" ? "max" : "min",
    baseline: num(bench.baseline),
    best: num(obj(bench.best).value) ?? points[points.length - 1].best,
    tried: points.length - 1,
    kept: points.filter((p) => p.kind === "kept" && p.n !== 0).length,
    points,
  };
}

function choiceOf(data: Data): PanelChoice | undefined {
  const benches = arr(data.benches).map(obj);
  if (benches.length < 2) return undefined;
  return {
    label: "bench",
    value: bool(data.pinned) ? str(data.selected) : "",
    options: [{ value: "", label: "pick one" },
      ...benches.map((b) => ({ value: str(b.bench), label: str(b.bench) }))],
  };
}

export function benchSection(data: Data): PanelSection | null {
  const benches = arr(data.benches).map(obj);
  if (!benches.length) return null;
  const section = { section: "Bench", title: "Bench" };
  const choice = choiceOf(data);
  const withChoice = choice ? { choice } : {};
  const bench = benches.find((b) => str(b.bench) === str(data.selected));
  if (!bench) return { ...section, lines: [], ...withChoice, detail: "Pick the bench to follow." };
  if (str(bench.error)) return { ...section, lines: [], ...withChoice, detail: str(bench.error) };
  const lines: PanelLine[] = choice ? [] : [{ label: "bench", value: str(bench.bench) }];
  lines.push({ label: "target", value: str(bench.target) || "local" });
  const campaign = obj(bench.campaign);
  const open = str(campaign.status) === "active";
  const running = num(bench.running);
  lines.push(running !== null
    ? { label: "state", value: `trial ${running} running`, state: "running" }
    : { label: "state", value: open ? "open" : str(campaign.status) || "no campaign" });
  const chart = open ? chartOf(bench) : undefined;
  if (open && !chart) {
    const best = obj(bench.best);
    lines.push({ label: "baseline", value: `${fmt(num(bench.baseline))} ${str(obj(bench.goal).metric)}` });
    if (bench.best) lines.push({ label: "best so far", value: `${fmt(num(best.value))} (trial ${str(best.trial)})` });
  }
  const bytes = num(bench.bytes), warn = num(bench.warn_bytes);
  if (bytes !== null) {
    lines.push({ label: "disk", value: size(bytes), ...(warn !== null && bytes > warn ? { state: "warn" } : {}) });
  }
  return { ...section, lines, ...withChoice, ...(chart ? { chart } : {}) };
}
