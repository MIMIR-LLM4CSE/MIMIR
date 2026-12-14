import React, { useCallback, useEffect, useState } from "react";
import type { PanelGroupCall, PanelSection, WatchedRun } from "../types";
import { PanelGroupList, RunBadge } from "./PanelGroups";
import { PanelCurve } from "./PanelCurve";
import { PanelMiniMap } from "./PanelMiniMap";
import { badgeKey, isFilled, readStoredRecord, sectionRunCounts, storeRecord, toggle } from "./panelGroupUtils";

/** While the drawer is open, ask again this often. */
const PANEL_POLL_MS = 10000;

/** Accent for the sections MIMIR ships; a plugin's own section gets the fallback. */
const SECTION_ACCENT: Record<string, string> = {
  machine: "var(--ui-cyan)",
  cluster: "var(--ui-blue)",
  bench: "var(--ui-coral)",
  architecture: "var(--ui-violet)",
  runs: "var(--ui-blue)",
};
const FALLBACK_ACCENT = "var(--ui-violet)";

const icon = (paths: React.ReactNode) => (
  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.4}
       strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    {paths}
  </svg>
);

/** A glyph per section MIMIR ships, in the section's accent; a plugin's gets the dot. */
const SECTION_ICON: Record<string, React.ReactNode> = {
  machine: icon(<><rect x="4" y="4" width="8" height="8" rx="1.5" />
    <path d="M6 1.5V4M10 1.5V4M6 12v2.5M10 12v2.5M1.5 6H4M1.5 10H4M12 6h2.5M12 10h2.5" /></>),
  cluster: icon(<><rect x="2" y="2.5" width="12" height="3" rx="1" /><rect x="2" y="6.5" width="12" height="3" rx="1" />
    <rect x="2" y="10.5" width="12" height="3" rx="1" /></>),
  bench: icon(<><path d="M2 13.5h12" /><path d="M3 11l3.2-3.4 2.6 2L13 4.5" /><path d="M10.5 4.5H13V7" /></>),
  architecture: icon(<><rect x="6" y="1.8" width="4" height="3.2" rx=".8" /><rect x="1.8" y="11" width="4" height="3.2" rx=".8" />
    <rect x="10.2" y="11" width="4" height="3.2" rx=".8" /><path d="M8 5v3M3.8 11V8.6h8.4V11" /></>),
  runs: icon(<><circle cx="8" cy="8" r="5.5" /><path d="M8 5v3.2l2 1.3" /></>),
};
const FALLBACK_ICON = icon(<circle cx="8" cy="8" r="2.5" />);

/** Where the sections the reader folded are kept between openings of the drawer. */
const FOLDED_KEY = "mimir.scienceFolded";

/** A section as the drawer draws it; the runs one carries its badges itself. */
type ShownSection = PanelSection & { unplaced?: WatchedRun[] };

interface Props {
  sections: PanelSection[];
  /** Runs the watcher holds that no machine row claimed. */
  runs: WatchedRun[];
  /** Stop a run with the cancel op its server named. */
  onCancelRun: (jobKey: string) => void;
  /** Run a call a row offers, once the reader confirmed it. */
  onCall: (call: PanelGroupCall) => void;
  /** Show *value* of what a section offers to pick ("" for its server's default). */
  onChoose: (section: string, value: string) => void;
  /** Ask again, serving whatever the servers have cached. The timer's call, and the
   *  tab's on opening; the drawer's ⟳ reads past the caches. */
  onRefresh: () => void;
  /** Whether the servers that fill the sections are up. */
  agentReady: boolean;
  /** Put a request to the model, as the user's own turn. */
  onPrompt: (text: string) => void;
  /** Open a view a section offers, by the name the section gave it ("code_map"), on
   *  *focus* when given (a component of the map). */
  onOpenView: (view: string, focus?: string) => void;
}

/**
 * What is specific to scientific computing, as the drawer's Science tab: the host, the clusters it
 * reaches, the benches measuring its code, each section filled by the server that owns
 * it, asked by capability.
 *
 * Runs in flight appear as badges on the machines they run on. Which rows are open
 * belongs to the reader, so it is held here.
 */
export const SciencePanel: React.FC<Props> = ({
  sections,
  runs,
  onCancelRun,
  onCall,
  onChoose,
  onRefresh,
  agentReady,
  onPrompt,
  onOpenView,
}) => {
  // Which rows are open, keyed on the servers' own ids so the answer survives a
  // refresh. Everything starts closed: a workspace that reaches three clusters would
  // otherwise open onto a page of machines.
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const toggleGroup = useCallback(
    (key: string) => setOpenGroups((open) => toggle(open, key)),
    [],
  );
  // Which sections are folded, keyed on the section's id, kept across openings of the
  // drawer and reloads of the window. A section never folded is open: it is shown only
  // once it has something in it, and that is what to read.
  const [foldedSections, setFoldedSections] = useState<Record<string, boolean>>(() =>
    readStoredRecord<boolean>(FOLDED_KEY),
  );
  const toggleSection = useCallback(
    (key: string) =>
      setFoldedSections((folded) => {
        const next = toggle(folded, key);
        storeRecord(FOLDED_KEY, next);
        return next;
      }),
    [],
  );
  // The runs no machine claimed, as a section of their own: a run the user cannot see
  // is one they cannot stop either.
  const shown = [
    ...sections.filter(isFilled),
    ...(runs.length > 0
      ? [{ section: "runs", title: "Runs", lines: [], unplaced: runs }]
      : []),
  ] as ShownSection[];

  // Opening the drawer serves whatever the servers have cached, and starts this
  // conversation's agent if it has none. It is not a re-read: a drawer that probed
  // every cluster each time it was opened took seconds to say what it already knew.
  useEffect(() => {
    onRefresh();
  }, [onRefresh]);

  // And while it stays open. A queue moves, a job ends, a partition fills — none of
  // which happens inside a turn, so the panel cannot be left to the turn's own
  // refreshes. Cheap by construction: every section is served from the servers' caches
  // unless the reader asks for a re-read.
  useEffect(() => {
    const timer = setInterval(onRefresh, PANEL_POLL_MS);
    return () => clearInterval(timer);
  }, [onRefresh]);

  return (
    <div className="sessions-list science-list">
        {!agentReady && shown.length === 0 && (
          <div>
            <div className="science-skeleton" aria-hidden="true">
              <span />
              <span />
              <span />
            </div>
            <div className="sessions-empty">
              Starting this conversation's agent — the servers that fill this panel are
              coming up.
            </div>
          </div>
        )}

        {agentReady && shown.length === 0 && (
          <div className="sessions-empty">Nothing to report for this workspace yet.</div>
        )}

        {shown.map((section) => {
          const accent = SECTION_ACCENT[section.section.toLowerCase()] ?? FALLBACK_ACCENT;
          const isOpen = !foldedSections[section.section];
          const bodyId = `ps-${section.section}`;
          // Folded, the title says how many runs it hides, the conversation's apart from
          // the sub-agents', in their badges' colours.
          const counts = isOpen ? null : sectionRunCounts(section);
          return (
          <div
            className={`science-section${isOpen ? "" : " is-folded"}`}
            key={section.section}
            style={{ ["--section-accent" as any]: accent }}
          >
            <button
              className="science-section-title"
              aria-expanded={isOpen}
              aria-controls={bodyId}
              onClick={() => toggleSection(section.section)}
            >
              <span className="science-section-icon" aria-hidden="true">
                {SECTION_ICON[section.section.toLowerCase()] ?? FALLBACK_ICON}
              </span>
              <span className="science-section-heading">
                <span className="science-section-label">{section.title}</span>
                {section.summary && (
                  <span className="science-section-summary" title={section.summary}>{section.summary}</span>
                )}
              </span>
              {counts && counts.main > 0 && (
                <span
                  className="science-section-count is-main"
                  title={`${counts.main} run${counts.main === 1 ? "" : "s"} of this conversation`}
                >
                  {counts.main}
                </span>
              )}
              {counts && counts.subagent > 0 && (
                <span
                  className="science-section-count is-subagent"
                  title={`${counts.subagent} run${counts.subagent === 1 ? "" : "s"} of its sub-agents`}
                >
                  {counts.subagent}
                </span>
              )}
              <span className="drawer-chevron" aria-hidden="true" />
            </button>
            {isOpen && (
              <div className="science-section-body" id={bodyId} role="group">
                {section.choice && (
                  <label className="science-choice">
                    <span className="science-line-label">{section.choice.label}</span>
                    <span className="science-choice-select">
                      <select
                        value={section.choice.value}
                        title={section.choice.options.find((o) => o.value === section.choice!.value)?.label}
                        onChange={(e) => onChoose(section.section, e.target.value)}
                      >
                        {section.choice.options.map((o) => (
                          <option key={o.value} value={o.value}>{o.label}</option>
                        ))}
                      </select>
                    </span>
                  </label>
                )}
                {section.chart && section.chart.points.length > 0 && (
                  <PanelCurve chart={section.chart} />
                )}
                {section.lines.map((line, i) => (
                  <div className="science-line" key={i}>
                    <span className="science-line-label" title={line.label}>{line.label}</span>
                    <span
                      className={`science-line-value ${line.state ? `is-${line.state}` : ""}`}
                      title={line.value}
                    >
                      {line.value}
                    </span>
                  </div>
                ))}
                {section.groups && section.groups.length > 0 && (
                  <PanelGroupList
                    groups={section.groups}
                    open={openGroups}
                    onToggle={toggleGroup}
                    onPrompt={onPrompt}
                    onCancelRun={onCancelRun}
                    onCall={onCall}
                  />
                )}
                {section.unplaced && (
                  <div className="science-badges is-flat">
                    {section.unplaced.map((run) => (
                      <RunBadge
                        key={run.job_key}
                        run={run}
                        open={!!openGroups[badgeKey(run)]}
                        onToggle={() => toggleGroup(badgeKey(run))}
                        onCancel={onCancelRun}
                      />
                    ))}
                  </div>
                )}
                {section.detail && <div className="science-detail">{section.detail}</div>}
                {section.map && section.open && section.map.components.length > 0 && (
                  <PanelMiniMap map={section.map} onOpen={(id) => onOpenView(section.open!, id)} />
                )}
                {section.open === "code_map" && (
                  <button className="science-open" onClick={() => onOpenView("code_map")}>
                    Open map
                  </button>
                )}
              </div>
            )}
          </div>
          );
        })}
    </div>
  );
};
