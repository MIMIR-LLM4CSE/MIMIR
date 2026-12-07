import React, { useEffect, useRef } from "react";
import type { ToggleItem } from "../types";

interface Props {
  servers: ToggleItem[];
  skills: ToggleItem[];
  nudges: ToggleItem[];
  onToggleServer: (name: string, enabled: boolean) => void;
  onToggleSkill: (name: string, enabled: boolean) => void;
  onToggleNudge: (name: string, enabled: boolean) => void;
  onClose: () => void;
}

const Row: React.FC<{ item: ToggleItem; onToggle: (name: string, enabled: boolean) => void }> = ({
  item,
  onToggle,
}) => (
  <button
    type="button"
    className={`toggles-row ${item.enabled ? "enabled" : "disabled"}`}
    title={item.description || item.name}
    aria-pressed={item.enabled}
    onClick={() => onToggle(item.name, !item.enabled)}
  >
    <span className="toggles-name">{item.name}</span>
    <span className="toggles-check" aria-hidden="true" />
  </button>
);

/**
 * A scrollable popover listing every MCP server, skill and extension-pack nudge as a
 * clickable checkbox. Ticked = active (a server's tools advertised to the model, a skill
 * listed as loadable and reachable by /<name>, a nudge allowed to fire); unticked =
 * soft-hidden. The nudges show only when an extension pack registers some. Hover a row
 * for its description. Mirrors the AgentSettings popover.
 */
export const TogglesPanel: React.FC<Props> = ({
  servers,
  skills,
  nudges,
  onToggleServer,
  onToggleSkill,
  onToggleNudge,
  onClose,
}) => {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.closest(".toggles-wrapper")?.contains(e.target as Node)) {
        onClose();
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [onClose]);

  return (
    <div className="settings-popover toggles-popover" ref={ref}>
      <div className="settings-section-label">Servers</div>
      <div className="toggles-list">
        {servers.length === 0 ? (
          <div className="toggles-empty">No servers.</div>
        ) : (
          servers.map((s) => <Row key={s.name} item={s} onToggle={onToggleServer} />)
        )}
      </div>

      <div className="settings-divider" />

      <div className="settings-section-label">Skills</div>
      <div className="toggles-list">
        {skills.length === 0 ? (
          <div className="toggles-empty">No skills.</div>
        ) : (
          skills.map((s) => <Row key={s.name} item={s} onToggle={onToggleSkill} />)
        )}
      </div>

      {nudges.length > 0 && (
        <>
          <div className="settings-divider" />
          <div className="settings-section-label">Nudges</div>
          <div className="toggles-list">
            {nudges.map((n) => <Row key={n.name} item={n} onToggle={onToggleNudge} />)}
          </div>
        </>
      )}
    </div>
  );
};
