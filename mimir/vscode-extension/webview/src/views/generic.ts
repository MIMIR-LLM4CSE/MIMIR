// A state of a schema this extension does not know (a third party's, or a newer version
// of MIMIR's), shown as its fields: nothing a server publishes goes unseen.

import type { PanelLine, PanelSection, StateEntry } from "../types";
import type { Data } from "./read";

/** How deep a nested object is spelled out before it is summed up. */
const DEPTH = 2;

function flatten(data: Data, prefix: string, depth: number, out: PanelLine[]): void {
  for (const [key, value] of Object.entries(data)) {
    if (key === "schema") continue;
    const label = prefix ? `${prefix}.${key}` : key;
    if (value === null || value === undefined || value === "") continue;
    if (Array.isArray(value)) {
      const scalars = value.every((v) => ["string", "number", "boolean"].includes(typeof v));
      out.push({ label, value: scalars ? value.join(", ") : `${value.length} items` });
    } else if (typeof value === "object") {
      if (depth > 1) flatten(value as Data, label, depth - 1, out);
      else out.push({ label, value: `${Object.keys(value as Data).length} fields` });
    } else {
      out.push({ label, value: String(value) });
    }
  }
}

export function genericSection(data: Data, entry: StateEntry): PanelSection | null {
  const lines: PanelLine[] = [];
  flatten(data, "", DEPTH, lines);
  if (!lines.length) return null;
  const title = entry.name.charAt(0).toUpperCase() + entry.name.slice(1);
  return { section: title, title, lines };
}
