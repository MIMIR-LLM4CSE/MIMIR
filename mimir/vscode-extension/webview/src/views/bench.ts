// Where the benches stand (`mimir.bench/1`), as the drawer's Bench section: which bench
// is followed, its target and campaign, the trial running, the curve of its trials, the
// gain left to the bound its goal names, what its last campaign's checks said, and the
// disk it takes, marked once past the size the server warns at. Until a campaign holds a
// trial (none open, or its baseline measured), the curve is the last campaign's, and a
// setup that failed since says where and why.
// The reader's pick goes back as `pick`.

import type { PanelChart, PanelChoice, PanelLine, PanelSection } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

const fmt = (v: number | null) => (v === null ? "?" : String(Number(v.toPrecision(4))));
/** Bytes as the drawer says them: "340 MB", "5.2 GB". */
const size = (b: number) => (b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : `${Math.round(b / 1024 ** 2)} MB`);

/** How a trial is drawn on the curve: kept moves the best; not kept was measured and lost;
 *  failed measured nothing; elsewhere ran on another machine than the baseline's; rebaseline
 *  measured the best again as the base the next trials are judged on, reconfigured did so
 *  under another bench.toml. */
function kindOf(point: Data): string {
  if (str(point.kind) === "rebaseline" && str(point.verdict) === "baseline") {
    return arr(point.configured).length ? "reconfigured" : "rebaseline";
  }
  if (str(point.verdict) === "incomparable") return "elsewhere";
  if (num(point.value) === null) return "failed";
  return bool(point.kept) ? "kept" : "not kept";
}

/** *iso* as the drawer says a date: "14 Dec 23:54", in the reader's time. */
function when(iso: string): string {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** The curve of the bench's points; *shown* is the campaign they belong to (the bench's
 *  own, or its previous one), which carries the baseline and the best. */
function chartOf(bench: Data, shown: Data): PanelChart | undefined {
  // Values on the scale of where the campaign started: after a rebaseline on another
  // machine, a time is not comparable with the baseline's until the server scales it.
  // A base (the start, a rebaseline) measured the best's files: it is no trial tried.
  const rows = arr(bench.points).map(obj);
  const points = rows.map((p) => ({
    n: num(p.trial) ?? 0, run: `trial ${str(p.trial)}`, axis: str(p.note), value: num(p.on_start) ?? num(p.value),
    kind: kindOf(p), best: num(p.best),
  }));
  const trials = points.filter((p, i) => p.n !== 0 && !bool(rows[i].base));
  if (points.length < 2) return undefined;
  const goal = obj(bench.goal);
  return {
    metric: str(goal.metric) || "time_s",
    goal: str(goal.direction) === "max" ? "max" : "min",
    baseline: num(shown.baseline),
    best: num(obj(shown.best).on_start) ?? num(obj(shown.best).value) ?? points[points.length - 1].best,
    tried: trials.length,
    kept: trials.filter((p) => p.kind === "kept").length,
    points,
  };
}

/** What the bench is doing: a trial (the baseline, trial 0) running, a campaign open, its
 *  baseline measured, a setup that failed since its last campaign, or nothing. */
function stateLine(bench: Data): PanelLine {
  const running = num(bench.running);
  if (running !== null && str(bench.doing) === "final") {
    return { label: "state", value: "checking the best before closing", state: "running" };
  }
  if (running !== null) {
    return { label: "state", value: running === 0 ? "baseline running" : `trial ${running} running`, state: "running" };
  }
  const status = str(obj(bench.campaign).status);
  if (status === "active") return { label: "state", value: "open" };
  if (status === "measuring") return { label: "state", value: "measuring the baseline", state: "running" };
  const failed = obj(bench.setup_failed);
  if (bench.setup_failed) {
    const at = str(failed.stopped_at);
    return { label: "state", value: at ? `setup failed at the ${at}` : "setup failed", state: "warn" };
  }
  return { label: "state", value: status || "no campaign" };
}

/** What the last campaign's checks of its best said: a failed one by name, else that they
 *  passed or still run; nothing when there were none. */
function checksLine(previous: Data): PanelLine[] {
  const held = obj(previous.final);
  if (str(held.state) === "running") return [{ label: "last checks", value: "running", state: "running" }];
  const rows = arr(held.checks).map(obj);
  if (!rows.length) return [];
  const named = (status: string) => rows.filter((r) => str(r.status) === status).map((r) => str(r.check));
  const failed = named("failed"), skipped = named("not run");
  if (failed.length) return [{ label: "last checks", value: `failed: ${failed.join(", ")}`, state: "warn" }];
  return [{ label: "last checks", value: skipped.length ? `${rows.length - skipped.length} passed, ${skipped.length} not run` : "passed" }];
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
  const open = str(obj(bench.campaign).status) === "active";
  lines.push(stateLine(bench));
  // Until the campaign holds a trial, the curve is the last campaign's, said as such.
  const previous = obj(bench.previous);
  const shown = open ? bench : bench.previous ? previous : undefined;
  if (!open && shown) {
    const held = obj(previous.campaign);
    lines.push({ label: "last campaign", value: [str(held.status), when(str(held.ended))].filter(Boolean).join(" ") });
    lines.push(...checksLine(previous));
  }
  const chart = shown ? chartOf(bench, shown) : undefined;
  if (shown && !chart) {
    const best = obj(shown.best);
    lines.push({ label: "baseline", value: `${fmt(num(shown.baseline))} ${str(obj(bench.goal).metric)}` });
    if (shown.best) lines.push({ label: "best so far", value: `${fmt(num(best.value))} (trial ${str(best.trial)})` });
  }
  const maxTrials = num(obj(bench.budget).max_trials);
  if (open && maxTrials !== null) lines.push({ label: "trials", value: `${num(bench.trials) ?? 0} of ${maxTrials}` });
  const left = num(bench.left_pct);
  if (open && left !== null) lines.push({ label: "left to the bound", value: `${fmt(left)} %` });
  const bytes = num(bench.bytes), warn = num(bench.warn_bytes);
  if (bytes !== null) {
    lines.push({ label: "disk", value: size(bytes), ...(warn !== null && bytes > warn ? { state: "warn" } : {}) });
  }
  const failed = obj(bench.setup_failed);
  const why = bench.setup_failed
    ? [str(failed.cause), ...str(failed.stderr_tail).split("\n")].filter(Boolean).join(" — ") : "";
  const summary = `${str(bench.bench)} · ${lines.find((l) => l.label === "state")!.value}`;
  return { ...section, summary, lines, ...withChoice, ...(chart ? { chart } : {}), ...(why ? { detail: why } : {}) };
}
