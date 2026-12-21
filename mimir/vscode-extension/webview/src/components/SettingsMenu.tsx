// The one settings button of the composer, and its menu: the agent's settings,
// the servers and skills.

import React, { useEffect, useRef, useState } from "react";
import type { ClientMessage, SubAgentLevel, ToggleItem } from "../types";
import type { useAgentSettings } from "../hooks/useAgentSettings";
import { AgentSettings, thinkingLabel, type SettingsSection } from "./AgentSettings";
import { contextReading, type ContextUsage } from "./ContextRing";
import { ChevronIcon, SlidersIcon } from "./icons";
import { SUBAGENT_LEVEL_OPTIONS } from "./subAgentLevels";
import { TogglesPanel } from "./TogglesPanel";

interface Props {
  settings: ReturnType<typeof useAgentSettings>;
  contextUsage: ContextUsage | null;
  subAgentLevel: SubAgentLevel;
  onSubAgentLevelChange: (level: SubAgentLevel) => void;
  serverToggles: ToggleItem[];
  skillToggles: ToggleItem[];
  nudgeToggles: ToggleItem[];
  send: (msg: ClientMessage) => void;
}

type View = "root" | "servers" | "skills" | "nudges" | SettingsSection;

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
  view, onView, onClose, settings, contextUsage,
  subAgentLevel, onSubAgentLevelChange, serverToggles, skillToggles, nudgeToggles, send,
}) => {
  if (view === "root") {
    const used = contextUsage ? `${contextReading(contextUsage).label} · ` : "";
    return (
      <>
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
      </>
    );
  }
  return (
    <>
      <button className="menu-back" onClick={() => onView("root")}>
        <ChevronIcon />
        <span>Settings</span>
      </button>
      {view === "servers" ? (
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
