import React from "react";
import type { ToggleItem } from "../types";

interface Props {
  /** "Servers", "Skills" or "Nudges". */
  title: string;
  items: ToggleItem[];
  onToggle: (name: string, enabled: boolean) => void;
}

/**
 * One family of switches, a view of the settings menu. On = active (a server's tools
 * advertised to the model, a skill listed as loadable and reachable by /<name>, a nudge
 * allowed to fire); off = soft-hidden. Hover a row for its description.
 */
export const TogglesPanel: React.FC<Props> = ({ title, items, onToggle }) => (
  <>
    <div className="settings-section-label">{title}</div>
    <div className="toggles-list">
      {items.length === 0 ? (
        <div className="toggles-empty">None.</div>
      ) : (
        items.map((item) => (
          <button
            key={item.name}
            type="button"
            className={`toggles-row ${item.enabled ? "enabled" : "disabled"}`}
            title={item.description || item.name}
            aria-pressed={item.enabled}
            onClick={() => onToggle(item.name, !item.enabled)}
          >
            <span className="toggles-name">{item.name}</span>
            <span className="toggles-check" aria-hidden="true" />
          </button>
        ))
      )}
    </div>
  </>
);
