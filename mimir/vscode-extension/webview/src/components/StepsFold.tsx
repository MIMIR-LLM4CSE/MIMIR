import React, { useState } from "react";
import type { ToolActivity } from "../types";
import { formatDuration } from "../hooks/useElapsed";
import { ToolActivityList } from "./ToolActivityList";
import { ChevronIcon } from "./icons";
import { formatTokens } from "./tokens";
import { foldLabel, type StepSummary } from "./threadBlocks";

interface Props {
  summary: StepSummary;
  /** Rows shown under the line while it is closed: what a fold must not hide. */
  pinned: ToolActivity[];
  /** The steps, built only once the line is opened. */
  children: () => React.ReactNode;
}

/** The work of a finished turn on one line, which opens on its steps. */
export const StepsFold: React.FC<Props> = ({ summary, pinned, children }) => {
  const [open, setOpen] = useState(false);
  return (
    <div className="steps-fold">
      <button className="steps-fold-line" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <ChevronIcon />
        <span>{foldLabel(summary)}</span>
        {summary.verdict && (
          <span
            className={`tool-verdict tool-verdict--${summary.verdict}`}
            title={`The model judged this work's last run: ${summary.verdict}`}
          >
            {summary.verdict}
          </span>
        )}
        {summary.durationMs > 0 && (
          <span className="steps-fold-time">{formatDuration(summary.durationMs)}</span>
        )}
        {summary.tokens > 0 && (
          <span className="steps-fold-time" title="Estimated tokens: the reasoning, the calls and their results">
            {formatTokens(summary.tokens)}
          </span>
        )}
      </button>
      {open ? (
        <div className="steps-fold-body">{children()}</div>
      ) : pinned.length > 0 ? (
        <div className="rail"><ToolActivityList tools={pinned} /></div>
      ) : null}
    </div>
  );
};
