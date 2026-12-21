import React from "react";
import type { ApprovalMode } from "../types";
import { APPROVAL_OPTIONS } from "./ApprovalSwitcher";
import { DetachIcon } from "./icons";

/** What detaching means at *mode*, or what taking it back does once *detached*. At
 *  `manual` a detached run parks at its first sensitive tool, and the title says so. */
export function detachTitle(mode: ApprovalMode, detached: boolean): string {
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
 * The standing sign, beside the composer's settings, that the run outlives this window;
 * a click takes that back. The settings menu holds the switch that sets it.
 */
export const DetachedMark: React.FC<{ mode: ApprovalMode; onReattach: () => void }> = ({
  mode, onReattach,
}) => (
  <button
    className="detach-btn"
    onClick={onReattach}
    title={detachTitle(mode, true)}
    aria-label="Stop keeping the server alive without this window"
  >
    <DetachIcon />
  </button>
);
