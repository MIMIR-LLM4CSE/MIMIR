import React from "react";
import type { ApprovalMode } from "../types";
import { APPROVAL_OPTIONS } from "./ApprovalSwitcher";
import { DetachIcon } from "./icons";

/** What detaching means at *mode*, or what taking it back does once *detached*. At
 *  `manual` a detached run parks at its first sensitive tool, and the title says so. */
function detachTitle(mode: ApprovalMode, detached: boolean): string {
  if (detached) {
    return "MIMIR keeps working when this window closes, and reopening the workspace comes back"
      + " to it. Click to take that back: the window owns the server again and closing it stops it.";
  }
  const option = APPROVAL_OPTIONS.find((o) => o.value === mode);
  const consequence = mode === "manual"
    ? "it will park at the first call that needs you, and wait for your return"
    : `it may act on its own: ${option?.desc ?? mode}`;
  return `Keep working without me. At "${option?.label ?? mode}" ${consequence}.`;
}

/**
 * Whether the run outlives this window: a click sets it or takes it back, and the colour
 * is the standing sign that it does.
 */
export const DetachButton: React.FC<{
  mode: ApprovalMode; detached: boolean; onDetach: () => void; onReattach: () => void;
}> = ({ mode, detached, onDetach, onReattach }) => (
  <button
    className={`status-btn ${detached ? "status-btn--detached" : ""}`}
    onClick={detached ? onReattach : onDetach}
    title={detachTitle(mode, detached)}
    aria-label="Keep working without this window"
    aria-pressed={detached}
  >
    <DetachIcon />
  </button>
);
