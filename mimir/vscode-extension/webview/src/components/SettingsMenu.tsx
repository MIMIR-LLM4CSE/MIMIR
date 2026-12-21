// The one settings button of the composer, and its menu: the model, the agent's settings,
// the servers and skills, keeping the run alive without this window, disconnecting.

import React, { useEffect, useRef, useState } from "react";
import type { ClientMessage, SubAgentLevel, ToggleItem } from "../types";
import type { useAgentSettings } from "../hooks/useAgentSettings";
import { AgentSettings, thinkingLabel, type SettingsSection } from "./AgentSettings";
import { contextReading, type ContextUsage } from "./ContextRing";
import { detachTitle } from "./DetachedMark";
import { ChevronIcon, SlidersIcon } from "./icons";
import { modelDisplayName } from "./modelName";
import { SUBAGENT_LEVEL_OPTIONS } from "./subAgentLevels";
import { TogglesPanel } from "./TogglesPanel";

interface Props {
  settings: ReturnType<typeof useAgentSettings>;
  model: string;
  servedModels: string[];
  onSwitchModel: (model: string) => void;
  contextUsage: ContextUsage | null;
  subAgentLevel: SubAgentLevel;
  onSubAgentLevelChange: (level: SubAgentLevel) => void;
  serverToggles: ToggleItem[];
  skillToggles: ToggleItem[];
  nudgeToggles: ToggleItem[];
  send: (msg: ClientMessage) => void;
  detached: boolean;
  onDetach: () => void;
  onReattach: () => void;
  onDisconnect: () => void;
}

type View = "root" | "model" | "servers" | "skills" | "nudges" | SettingsSection;

const enabledOf = (items: ToggleItem[]): string =>
  `${items.filter((i) => i.enabled).length} of ${items.length}`;

const Row: React.FC<{ label: string; value?: string; onClick: () => void }> = ({ label, value, onClick }) => (
  <button className="menu-row" onClick={onClick}>
    <span>{label}</span>
    <span className="menu-row-value">{value}</span>
    <ChevronIcon />
  </button>
);

/** The menu's content, on one of its views. */
export const SettingsMenuView: React.FC<Props & {
  view: View; onView: (view: View) => void; onClose: () => void;
}> = ({
  view, onView, onClose, settings, model, servedModels, onSwitchModel, contextUsage,
  subAgentLevel, onSubAgentLevelChange, serverToggles, skillToggles, nudgeToggles, send,
  detached, onDetach, onReattach, onDisconnect,
}) => {
  // The current model is always an option, even if the probe missed it.
  const models = Array.from(new Set([...servedModels, model].filter(Boolean)));
  if (view === "root") {
    const used = contextUsage ? `${contextReading(contextUsage).label} · ` : "";
    return (
      <>
        {models.length > 1 ? (
          <Row label="Model" value={modelDisplayName(model)} onClick={() => onView("model")} />
        ) : (
          <div className="menu-row menu-row--fact" title={model}>
            <span>Model</span>
            <span className="menu-row-value">{modelDisplayName(model)}</span>
          </div>
        )}
        <Row label="Thinking" value={thinkingLabel(settings.thinkingProfile, settings.thinkingLevel)}
             onClick={() => onView("thinking")} />
        <Row label="Context" value={used + settings.contextMode} onClick={() => onView("context")} />
        <Row label="Sub-agents" value={SUBAGENT_LEVEL_OPTIONS.find((o) => o.value === subAgentLevel)?.label}
             onClick={() => onView("subagents")} />
        <Row label="Other settings" onClick={() => onView("other")} />
        <div className="settings-divider" />
        <Row label="Servers" value={enabledOf(serverToggles)} onClick={() => onView("servers")} />
        <Row label="Skills" value={enabledOf(skillToggles)} onClick={() => onView("skills")} />
        {/* Only when an extension pack registers some. */}
        {nudgeToggles.length > 0 && (
          <Row label="Nudges" value={enabledOf(nudgeToggles)} onClick={() => onView("nudges")} />
        )}
        <div className="settings-divider" />
        <button
          className="menu-row"
          role="switch"
          aria-checked={detached}
          title={detachTitle(settings.approvalMode, detached)}
          onClick={detached ? onReattach : onDetach}
        >
          <span>Keep working without this window</span>
          <span className={`settings-toggle ${detached ? "on" : "off"}`} aria-hidden="true" />
        </button>
        <button className="menu-row menu-row--quiet" onClick={() => { onClose(); onDisconnect(); }}>
          Disconnect
        </button>
      </>
    );
  }
  return (
    <>
      <button className="menu-back" onClick={() => onView("root")}>
        <ChevronIcon />
        <span>Settings</span>
      </button>
      {view === "model" ? (
        <div role="listbox" aria-label="Model">
          {models.map((name) => (
            <button
              key={name}
              className="menu-row"
              role="option"
              aria-selected={name === model}
              title={name}
              onClick={() => { if (name !== model) onSwitchModel(name); onClose(); }}
            >
              <span className="menu-model-name">{modelDisplayName(name)}</span>
              {name === model && <span className="menu-row-value">in use</span>}
            </button>
          ))}
        </div>
      ) : view === "servers" ? (
        <TogglesPanel title="Servers" items={serverToggles}
          onToggle={(name, enabled) => send({ type: "toggle_server", name, enabled })} />
      ) : view === "skills" ? (
        <TogglesPanel title="Skills" items={skillToggles}
          onToggle={(name, enabled) => send({ type: "toggle_skill", name, enabled })} />
      ) : view === "nudges" ? (
        <TogglesPanel title="Nudges" items={nudgeToggles}
          onToggle={(name, enabled) => send({ type: "toggle_nudge", name, enabled })} />
      ) : (
        <AgentSettings
          section={view}
          thinkingLevel={settings.thinkingLevel}
          thinkingProfile={settings.thinkingProfile}
          streaming={settings.streaming}
          contextMode={settings.contextMode}
          enforcement={settings.enforcement}
          subAgentLevel={subAgentLevel}
          onSubAgentLevelChange={onSubAgentLevelChange}
          temperature={settings.temperature}
          onTemperatureChange={settings.changeTemperature}
          onThinkingLevelChange={settings.changeThinkingLevel}
          onStreamingToggle={settings.changeStreaming}
          onContextModeChange={settings.changeContextMode}
          onEnforcementChange={settings.changeEnforcement}
        />
      )}
    </>
  );
};

export const SettingsMenu: React.FC<Props> = (props) => {
  const [view, setView] = useState<View | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const open = view !== null;
  const { send } = props;

  useEffect(() => {
    if (!open) return;
    // Listed afresh each time the menu opens.
    send({ type: "list_toggles" });
    const onDown = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setView(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); setView(null); }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, send]);

  return (
    <div ref={wrapRef}>
      <button
        className="settings-btn settings-btn--icon"
        title="Settings"
        aria-label="Settings"
        aria-expanded={open}
        onClick={() => setView((v) => (v ? null : "root"))}
      >
        <SlidersIcon />
      </button>
      {view && (
        <div className="settings-popover settings-menu">
          <SettingsMenuView {...props} view={view} onView={setView} onClose={() => setView(null)} />
        </div>
      )}
    </div>
  );
};
