// The host MIMIR runs on (`mimir.machine/1`), as the drawer's Machine section.

import type { PanelLine, PanelSection } from "../types";
import { arr, bool, num, obj, str, type Data } from "./read";

/** A few lines: what this host is. On a cluster it is the login node, a landmark only. */
export function machineSection(data: Data): PanelSection {
  const base = { section: "Machine", title: "Machine" };
  if (!bool(data.probed)) return { ...base, lines: [], detail: "The machine could not be probed." };
  const cpu = obj(data.cpu);
  const gpu = obj(data.gpu);
  const lines: PanelLine[] = [
    { label: "host", value: str(data.host) || "?" },
    // The model name is empty where lscpu prints none: the architecture stands in.
    { label: "cpu", value: `${str(cpu.model) || str(cpu.arch) || "?"} × ${num(cpu.logical_cpus) ?? "?"}` },
  ];
  const memory = num(data.memory_gb);
  if (memory) lines.push({ label: "memory", value: `${memory} GB` });
  const devices = arr(gpu.devices).map(obj);
  if (devices.length) {
    const first = str(devices[0].name) || "?";
    lines.push({ label: "gpu", value: devices.length > 1 ? `${devices.length} × ${first}` : first });
  } else if (bool(gpu.present)) {
    const vendors = arr(gpu.vendors).map(str).filter(Boolean);
    lines.push({ label: "gpu", value: vendors.length ? vendors.join(", ") : "present" });
  }
  // No scheduler line: where work runs is the Cluster section's, and the login node's CPU
  // must not read as the cluster's.
  const summary = [str(data.host), lines[1].value].filter(Boolean).join(" · ");
  let detail = "The host MIMIR runs on.";
  if (bool(obj(data.scheduler).here)) detail += " Submitted work runs on the cluster's nodes, not here — see Cluster.";
  return { ...base, summary, lines, detail: `${detail} Probed ${str(data.probed_at) || "?"}.` };
}
