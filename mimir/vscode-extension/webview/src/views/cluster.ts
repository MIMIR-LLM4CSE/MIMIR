// Where submitted work runs (`mimir.cluster/1`), as the drawer's Cluster section: the
// user's queue, then each scheduler with the room on its partitions and its kinds of
// machine. The rows keep the ids they always had (`host:<name>`, `host:<name>/kinds`,
// the kind's own), so what the reader opened stays open across refreshes.

import type { PanelGroup, PanelGroupAction, PanelGroupCall, PanelLine, PanelMeter, PanelSection, PanelTable } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

const TABLE_COLUMNS = ["Partition", "Idle nodes", "Free CPUs", "Free GPUs", "Waiting"];

const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** `null` free counts are unknown: a node's count was. */
const freeCount = (n: number | null, word: string) => (n === null ? `? ${word}s` : count(n, word));

/** The kind's GPUs as a label (`4× a100`, `4× a100 + 2× v100`); empty when it has none. */
export function gpuLabel(kind: Data): string {
  return arr(kind.gpus).map(obj)
    .map((g) => `${num(g.count) ?? 1}× ${str(g.model)}`.trim())
    .join(" + ");
}

/** A node kind as a person would name it: the GPUs first, since that is what a kind is
 *  chosen for, then the core count and the memory a job is sized against. */
export function kindLabel(kind: Data): string {
  const parts: string[] = [];
  const gpu = gpuLabel(kind);
  if (gpu) parts.push(gpu);
  if (num(kind.cpus)) parts.push(`${num(kind.cpus)} CPUs`);
  const mem = num(kind.mem_mb);
  if (mem) parts.push(`${Math.round(mem / 1024)} GB`);
  return parts.join(" · ") || str(kind.arch) || "node";
}

/** Where a kind is, for its label: `krk`, or `cpu, p4_general +2`. */
function partitionsLabel(kind: Data, shown = 2): string {
  const parts = arr(kind.partitions).map(str);
  const more = parts.length - shown;
  return parts.slice(0, shown).join(", ") + (more > 0 ? ` +${more}` : "") || "no partition";
}

/** The kind's nodes by name, `+N` for those beyond the sample. */
function nodeNamesLabel(kind: Data): string {
  const names = arr(kind.nodes).map(str);
  const more = (num(kind.nodes_total) ?? names.length) - names.length;
  return names.join(", ") + (more > 0 ? ` +${more}` : "");
}

/** What *room* could give a job now: `160 CPUs · 10 GPUs free`, `full`, `out of service`. */
export function freeLabel(room: Data): string {
  if (!num(room.nodes)) return "out of service";
  const cpus = num(room.cpus_free);
  const gpus = num(room.gpus_free);
  if (cpus === 0 && (!num(room.gpus) || gpus === 0)) return "full";
  const parts = [freeCount(cpus, "CPU")];
  if (num(room.gpus)) parts.push(freeCount(gpus, "GPU"));
  return `${parts.join(" · ")} free`;
}

/** nvidia-smi's `81920 MiB` as `80 GB per GPU`; anything else as it came. */
export function gpuMemLabel(raw: string): string {
  const m = /^\s*(\d+)\s*MiB\s*$/.exec(raw);
  return m ? `${Math.round(Number(m[1]) / 1024)} GB per GPU` : raw;
}

/** The user's own jobs by state, most first; "running" when any is. */
function jobsLine(jobs: Data | null): PanelLine | null {
  if (!jobs) return null;
  const byState = Object.entries(obj(jobs.by_state))
    .map(([state, n]) => [state, num(n) ?? 0] as const)
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  if (!byState.length) return { label: "your jobs", value: "none queued" };
  return {
    label: "your jobs",
    value: byState.map(([state, n]) => `${n} ${state.toLowerCase()}`).join(", "),
    state: num(jobs.running) ? "running" : "",
  };
}

/** One row per partition: what is free on it now, and how many jobs wait for it.
 *  A partition with no GPU node says "–" rather than 0; an unread queue "?". */
function partitionTable(load: Data): PanelTable {
  const rows = arr(load.partitions).map(obj).map((p) => {
    const room = obj(p.room);
    const cpus = num(room.cpus_free);
    const gpus = num(room.gpus_free);
    const waiting = num(p.waiting);
    return [
      str(p.name),
      `${num(room.idle) ?? 0} / ${num(room.nodes) ?? 0}`,
      cpus === null ? "?" : String(cpus),
      !num(room.gpus) ? "–" : gpus === null ? "?" : String(gpus),
      waiting === null ? "?" : String(waiting),
    ];
  });
  return { columns: TABLE_COLUMNS, rows };
}

/** One bar per partition in service: its busy nodes of those in service, with what is
 *  free on it and what waits for it beside the bar. A full partition is marked. */
function partitionMeters(load: Data): PanelMeter[] {
  return arr(load.partitions).map(obj).flatMap((p) => {
    const room = obj(p.room);
    const nodes = num(room.nodes) ?? 0;
    if (!nodes) return [];
    const idle = num(room.idle) ?? 0;
    const waiting = num(p.waiting);
    const caption = [`${idle} / ${nodes} idle`, freeLabel(room)];
    if (waiting) caption.push(`${waiting} waiting`);
    const meter: PanelMeter = { label: str(p.name), used: nodes - idle, total: nodes, caption: caption.join(" · ") };
    if (freeLabel(room) === "full") meter.state = "warn";
    return [meter];
  });
}

/** What the drawer does not show, and why: a missing node reads as left out, not unseen. */
function hiddenLine(leftOut: Data, outOfService: number): PanelLine | null {
  const parts: string[] = [];
  const why = Object.entries(obj(leftOut.partitions))
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([name, reason]) => `${name}: ${str(reason)}`).join(", ");
  const nodes = num(leftOut.nodes) ?? 0;
  if (nodes) parts.push(`${count(nodes, "node")} outside your partitions${why ? ` (${why})` : ""}`);
  else if (why) parts.push(`partitions you cannot use (${why})`);
  if (outOfService) parts.push(`${count(outOfService, "node")} down, drained or reserved`);
  return parts.length ? { label: "hidden", value: parts.join(" · ") } : null;
}

/** What the scheduler says a node of this kind is, beyond the row's label; the GPU
 *  memory comes from a probe, the scheduler never naming it. */
function specLines(kind: Data, gpuMem: string): PanelLine[] {
  const cpu = [str(kind.arch) || "arch unknown"];
  const sockets = num(kind.sockets) ?? 0;
  const cores = num(kind.cores_per_socket) ?? 0;
  const threads = num(kind.threads_per_core) ?? 0;
  if (sockets && cores && threads) {
    cpu.push(`${sockets} × ${cores} cores${threads > 1 ? ` × ${threads} threads` : ""}`);
  }
  const lines: PanelLine[] = [{ label: "cpu", value: cpu.join(" · ") }];
  const gpu = gpuLabel(kind);
  if (str(kind.gres) && !gpu) lines.push({ label: "gres", value: str(kind.gres) });
  if (gpu) lines.push({ label: "gpu memory", value: gpuMem || "unknown until a node is profiled" });
  if (str(kind.features)) lines.push({ label: "features", value: str(kind.features) });
  return lines;
}

/** What only a probed node could say: the CPU model, the vector ISA, `-march=native`. */
function profileLines(profile: Data): PanelLine[] {
  const lines: PanelLine[] = [];
  if (str(profile.cpu_model)) lines.push({ label: "cpu model", value: str(profile.cpu_model) });
  const simd = arr(profile.simd).map(str).filter(Boolean);
  if (simd.length) lines.push({ label: "vector isa", value: simd.slice(-3).join(", ") });
  if (str(profile.march)) lines.push({ label: "-march=native", value: str(profile.march) });
  const os = obj(profile.os);
  if (str(os.id)) {
    let value = `${str(os.id)} ${str(os.version)}`.trim();
    if (str(os.glibc)) value += ` · glibc ${str(os.glibc)}`;
    lines.push({ label: "os", value });
  }
  if (str(profile.compute_cap)) lines.push({ label: "compute capability", value: str(profile.compute_cap) });
  return lines;
}

function profileDetail(profile: Data): string {
  let detail = `Profiled on ${str(profile.node) || "?"}`;
  if (str(profile.probed_at)) detail += `, ${str(profile.probed_at)}`;
  if (bool(profile.partial)) detail += `. ${str(profile.partial_reason)}`;
  return detail.trim();
}

/** The action of *id* an entity offers, if it does. */
const actionOf = (entity: Data, id: string) => arr(entity.actions).map(obj).find((a) => str(a.id) === id);

function probeAction(kind: Data): PanelGroupAction | undefined {
  const probe = actionOf(kind, "probe");
  return probe && str(probe.ask) ? { kind: "probe", label: "Profile a node", prompt: str(probe.ask) } : undefined;
}

function forgetCall(scheduler: Data): PanelGroupCall | undefined {
  const forget = actionOf(scheduler, "forget");
  if (!forget || !str(forget.tool)) return undefined;
  const name = str(scheduler.name);
  return {
    label: "Forget this cluster",
    tool: str(forget.tool),
    args: obj(forget.args),
    confirm: `Forget ${name}? It leaves this workspace's schedulers, with its cached `
      + "hardware and its node profiles. It comes back the next time a scheduler command "
      + "succeeds over ssh to it.",
  };
}

/** One kind of machine: its room on the row, then where it is and what it is. */
function kindGroup(kind: Data, label: string): PanelGroup {
  const room = kind.room === null || kind.room === undefined ? null : obj(kind.room);
  const profile = kind.profile ? obj(kind.profile) : null;
  const lines: PanelLine[] = [];
  if (room) {
    const free = [`${num(room.idle) ?? 0} / ${num(room.nodes) ?? 0} nodes`, freeCount(num(room.cpus_free), "CPU")];
    if (num(room.gpus)) free.push(freeCount(num(room.gpus_free), "GPU"));
    if (num(room.out)) free.push(`${num(room.out)} down`);
    lines.push({ label: "free", value: free.join(" · ") });
  }
  const partitions = arr(kind.partitions).map(str);
  if (partitions.length) lines.push({ label: "partitions", value: partitions.join(", ") });
  lines.push({ label: "nodes", value: nodeNamesLabel(kind) });
  const gpuMem = profile && str(profile.gpu_memory) ? gpuMemLabel(str(profile.gpu_memory)) : "";
  lines.push(...specLines(kind, gpuMem), ...(profile ? profileLines(profile) : []));
  const group: PanelGroup = { id: str(kind.id), label, lines, nodes: arr(kind.nodes).map(str) };
  if (room) group.value = `${num(room.idle) ?? 0} / ${num(room.nodes) ?? 0} idle`;
  if (profile) group.detail = profileDetail(profile);
  const action = probeAction(kind);
  if (action) group.action = action;
  return group;
}

const ROOM_DETAIL = "Idle nodes: nodes running no job, out of those in service. Free CPUs and "
  + "GPUs: held by no job, the spare cores of partly used nodes included — so a busy "
  + "partition can show few idle nodes and many free CPUs. A partition sharing its nodes "
  + "with another shows the same room. ";

/** One scheduler: the room on it, its partitions as a table, its kinds under a heading. */
function schedulerGroup(scheduler: Data): PanelGroup {
  const name = str(scheduler.name);
  const reached = bool(scheduler.local) ? "On this host" : `Over ssh to ${str(scheduler.ssh) || name}`;
  const group: PanelGroup = { id: `host:${name}`, label: name, host: name, local: bool(scheduler.local), lines: [] };
  const call = forgetCall(scheduler);
  if (call) group.call = call;

  // A kind none of whose nodes is in service is left out and counted; one with room first.
  let outOfService = 0;
  const kinds = arr(scheduler.kinds).map(obj).filter((kind) => {
    if (kind.room === null || kind.room === undefined) return true;
    const room = obj(kind.room);
    outOfService += num(room.out) ?? 0;
    return !!num(room.nodes);
  });
  const roomOf = (k: Data) => obj(k.room);
  kinds.sort((a, b) =>
    (num(roomOf(b).idle) ?? 0) - (num(roomOf(a).idle) ?? 0)
    || (num(roomOf(b).cpus_free) ?? 0) - (num(roomOf(a).cpus_free) ?? 0)
    || (num(b.cpus) ?? 0) - (num(a.cpus) ?? 0));

  const load = scheduler.load ? obj(scheduler.load) : null;
  let detail: string;
  if (load) {
    const privateJobs = bool(scheduler.private_jobs);
    group.value = freeLabel(obj(load.room));
    group.table = partitionTable(load);
    group.meters = partitionMeters(load);
    if (privateJobs && bool(load.queue_read)) {
      group.lines!.push({ label: "waiting", state: "warn",
        value: "your own jobs only: this cluster hides other users' jobs (PrivateData=jobs)" });
    }
    detail = `${reached} · read at ${str(load.read_at).slice(11, 16)} UTC. ${ROOM_DETAIL}`
      + (privateJobs ? "Waiting: your jobs queued for that partition."
        : "Waiting: jobs of all users queued for that partition.");
    if (!bool(load.queue_read)) detail += " The queue did not answer, so what waits is unknown.";
  } else {
    group.value = str(scheduler.hardware);
    group.lines!.push({ label: "free", value: "unknown: the node listing did not answer", state: "warn" });
    detail = `${reached}.`;
  }
  const hidden = hiddenLine(obj(scheduler.left_out), outOfService);
  if (hidden) group.lines!.push(hidden);
  if (str(scheduler.degraded)) group.lines!.push({ label: "reading", value: str(scheduler.degraded), state: "warn" });
  group.detail = detail;

  // Two kinds the label cannot tell apart are told apart by their features.
  const labels = kinds.map((k) => `${partitionsLabel(k)} — ${kindLabel(k)}`);
  const entries = kinds.map((kind, i) => {
    const twin = labels.filter((l) => l === labels[i]).length > 1;
    return kindGroup(kind, twin && str(kind.features) ? `${labels[i]} · ${str(kind.features)}` : labels[i]);
  });
  if (entries.length) {
    // Under a heading of their own, so the hardware does not read as more of the table.
    group.groups = [{
      id: `host:${name}/kinds`, label: "Machine types", value: count(entries.length, "kind"),
      detail: "Nodes grouped by hardware. Open one for its nodes, its CPU and what a probe found on it.",
      groups: entries,
    }];
  }
  return group;
}

/** The Cluster section; none at all on a host that reaches no scheduler and has no queue,
 *  so a laptop grows no empty cluster heading. */
export function clusterSection(data: Data): PanelSection | null {
  const line = jobsLine(data.jobs ? obj(data.jobs) : null);
  const groups = arr(data.schedulers).map(obj).map(schedulerGroup);
  if (!line && !groups.length) return null;
  const summary = [groups.map((g) => g.label).join(", "), line?.value].filter(Boolean).join(" · ");
  return {
    section: "Cluster", title: "Cluster", summary, lines: line ? [line] : [], groups,
    detail: "Where submitted work runs — not the host MIMIR runs on.",
  };
}
