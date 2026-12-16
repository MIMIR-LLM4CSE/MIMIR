import React, { useEffect, useRef, useState } from "react";
import { PanelResizer, usePanelWidth } from "./PanelResizer";
import { drawerDocks, type DrawerTab } from "./drawerUtils";

const TABS: { tab: DrawerTab; label: string; title: string }[] = [
  { tab: "sessions", label: "History", title: "Chat history" },
  { tab: "subagents", label: "Sub-agents", title: "Sub-agents" },
  { tab: "science", label: "Science", title: "Scientific computing" },
];

interface Props {
  tab: DrawerTab;
  onTab: (tab: DrawerTab) => void;
  onClose: () => void;
  /** Sub-agents at work, counted on their tab. */
  runningSubAgents: number;
  /** Other conversations parked on a card, marked on the History tab. */
  waitingSessions: number;
  /** The open tab's own buttons (refresh), beside the close button. */
  actions?: React.ReactNode;
  children: React.ReactNode;
}

/**
 * The one drawer beside the chat, its tabs the session list, the sub-agents and the
 * scientific-computing sections.
 *
 * One drawer, so opening a second view swaps the tab instead of adding a column; and it
 * sits beside the chat only while the chat keeps `CHAT_MIN_WIDTH`, over it otherwise
 * (`drawerDocks`), so opening it never leaves a conversation too narrow to read. Over the
 * chat, a click beside it or Escape closes it.
 */
export const Drawer: React.FC<Props> = ({
  tab, onTab, onClose, runningSubAgents, waitingSessions, actions, children,
}) => {
  const { width, panelRef, handleProps } = usePanelWidth("drawer", 300);
  const [viewport, setViewport] = useState(() => window.innerWidth);
  useEffect(() => {
    const onResize = () => setViewport(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  const docked = drawerDocks(viewport, width);

  // Escape closes a drawer over the chat from anywhere; one beside it only from inside,
  // where the reader's attention is.
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (docked && !panelRef.current?.contains(document.activeElement)) return;
      closeRef.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [docked, panelRef]);

  const index = TABS.findIndex((t) => t.tab === tab);
  const current = TABS[index];
  return (
    <>
      {!docked && <div className="drawer-scrim" aria-hidden="true" onClick={onClose} />}
      <aside
        className={`drawer is-${tab} ${docked ? "is-docked" : "is-overlay"}`}
        ref={panelRef}
        style={{ width }}
        aria-label={current.title}
      >
        <div className="drawer-header">
          <span className="drawer-title">
            <span className="drawer-dot" aria-hidden="true" />
            {current.title}
          </span>
          {actions}
          <button className="drawer-btn" title="Close (Esc)" aria-label="Close the drawer" onClick={onClose}>
            ✕
          </button>
        </div>
        <div className="drawer-tabs" role="tablist" style={{ ["--tab" as any]: index }}>
          <span className="drawer-tab-indicator" aria-hidden="true" />
          {TABS.map((t) => (
            <button
              key={t.tab}
              role="tab"
              className={`drawer-tab is-${t.tab}${t.tab === tab ? " is-active" : ""}`}
              aria-selected={t.tab === tab}
              title={t.title}
              onClick={() => onTab(t.tab)}
            >
              <span className="drawer-tab-label">{t.label}</span>
              {t.tab === "subagents" && runningSubAgents > 0 && (
                <span className="drawer-tab-count">{runningSubAgents}</span>
              )}
              {t.tab === "sessions" && waitingSessions > 0 && (
                <span className="drawer-tab-alert" title={`${waitingSessions} waiting on you`} />
              )}
            </button>
          ))}
        </div>
        {/* Keyed on the tab, so a switch fades the new one in rather than morphing. */}
        <div className="drawer-body" role="tabpanel" key={tab}>
          {children}
        </div>
        <PanelResizer label="drawer" handleProps={handleProps} />
      </aside>
    </>
  );
};
