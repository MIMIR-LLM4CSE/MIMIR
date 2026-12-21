import React, { useEffect, useRef, useState } from "react";
import type { TodoItem } from "../types";
import { ChevronIcon } from "./icons";

/** Past this many steps the dashes would crowd the step's own words out. */
const MAX_DASHES = 8;

interface Props {
  items: TodoItem[];
  busy: boolean;
  onClear?: () => void;
}

export const PlanBar: React.FC<Props> = ({ items, busy, onClear }) => {
  const [expanded, setExpanded] = useState(false);

  const doneCount = items.filter((i) => i.done).length;
  const total = items.length;
  const allDone = total > 0 && doneCount === total;

  // Current step: first pending item, or last item when all done.
  const currentIdx = allDone
    ? total - 1
    : items.findIndex((i) => !i.done);
  const currentItem = items[currentIdx];

  const progressPct = total > 0 ? Math.round((doneCount / total) * 100) : 0;

  // The expanded list is height-capped, so on a long plan the step being worked
  // on is usually below the fold. Bring it into view when the list opens and
  // whenever it moves on — unfolding a plan to look for the current step and
  // having to scroll for it is the whole point of the cap undone.
  const currentRef = useRef<HTMLLIElement | null>(null);
  useEffect(() => {
    if (!expanded) return;
    currentRef.current?.scrollIntoView({ block: "nearest" });
  }, [expanded, currentIdx]);

  if (total === 0) return null;

  return (
    <div className={`plan-bar ${expanded ? "plan-bar--expanded" : ""} ${allDone ? "plan-bar--done" : ""}`}>
      {/* ── Collapsed header (always visible) ──────────────────────── */}
      <div
        className="plan-bar-header"
        onClick={() => setExpanded((v) => !v)}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => e.key === "Enter" && setExpanded((v) => !v)}
      >
        {/* One dash per step while they fit, a filling bar past that */}
        {total <= MAX_DASHES ? (
          <span className="plan-bar-dashes" aria-hidden="true">
            {items.map((item, i) => <span key={i} className={item.done ? "done" : ""} />)}
          </span>
        ) : (
          <div className="plan-bar-progress-track">
            <div className="plan-bar-progress-fill" style={{ width: `${progressPct}%` }} />
          </div>
        )}

        {/* Current step label */}
        <div className="plan-bar-current">
          {allDone ? (
            <span className="plan-bar-done-label">Plan complete</span>
          ) : (
            <span className="plan-bar-step-label">
              {currentItem?.text}
            </span>
          )}
        </div>

        {/* Clear button */}
        {onClear && (
          <button
            className="plan-bar-clear"
            title="Clear plan"
            onClick={(e) => { e.stopPropagation(); onClear(); }}
            tabIndex={-1}
          >
            ✕
          </button>
        )}

        <span className="plan-bar-step-counter">{allDone ? total : currentIdx + 1} of {total}</span>

        {/* Expand chevron */}
        <button
          className="plan-bar-chevron"
          title={expanded ? "Collapse plan" : "Show all steps"}
          onClick={(e) => { e.stopPropagation(); setExpanded((v) => !v); }}
          tabIndex={-1}
        >
          <ChevronIcon />
        </button>
      </div>

      {/* ── Expanded step list ──────────────────────────────────────── */}
      {expanded && (
        <ul className="plan-bar-list">
          {items.map((item, idx) => {
            const isCurrent = idx === currentIdx && !allDone;
            return (
              <li
                key={idx}
                ref={isCurrent ? currentRef : undefined}
                className={`plan-bar-item ${item.done ? "done" : ""} ${isCurrent ? "current" : ""}`}
              >
                <span className="plan-bar-item-icon">
                  {item.done ? "✔" : isCurrent ? (busy ? "⟳" : "▶") : "○"}
                </span>
                <span className="plan-bar-item-text">{item.text}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};
