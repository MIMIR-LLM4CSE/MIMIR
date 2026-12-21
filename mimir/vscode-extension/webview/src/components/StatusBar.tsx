// The line above the chat: the drawer's button, the conversation's title, keeping the run
// alive without this window, disconnecting, a new one. While a connection is being made,
// what it is doing and the way out.

import React from "react";
import type { ApprovalMode, ConnectionState } from "../types";
import { DetachButton } from "./DetachButton";
import { EjectIcon, PanelIcon, PlusIcon } from "./icons";

interface Props {
  connection: ConnectionState;
  /** The title of the conversation on screen. */
  title: string;
  runningSubAgents: number;
  drawerOpen: boolean;
  onToggleDrawer: () => void;
  onNewSession: () => void;
  onCancelConnect: () => void;
  approvalMode: ApprovalMode;
  detached: boolean;
  onDetach: () => void;
  onReattach: () => void;
  onDisconnect: () => void;
}

export const StatusBar: React.FC<Props> = ({
  connection, title, runningSubAgents, drawerOpen, onToggleDrawer, onNewSession, onCancelConnect,
  approvalMode, detached, onDetach, onReattach, onDisconnect,
}) => {
  if (connection !== "connected") {
    // A connection can hang for the whole backend timeout, or for ever on a wrong
    // address: cancelling goes back to the connect form.
    return (
      <div className="status-bar">
        <span className="status-title" role="status">
          {connection === "connecting" ? "Connecting…"
            : connection === "error" ? "Connection failed, trying again…" : "Not connected"}
        </span>
        {connection === "connecting" && (
          <button className="status-text-btn" onClick={onCancelConnect}>Cancel</button>
        )}
      </div>
    );
  }
  const drawerLabel = "History, sub-agents, scientific computing"
    + (runningSubAgents ? ` (${runningSubAgents} sub-agent(s) working)` : "");
  return (
    <div className="status-bar">
      <button
        className={`status-btn ${drawerOpen ? "active" : ""}`}
        title={drawerLabel}
        aria-label={drawerLabel}
        aria-pressed={drawerOpen}
        onClick={onToggleDrawer}
      >
        <PanelIcon />
        {runningSubAgents > 0 && <span className="subagent-badge">{runningSubAgents}</span>}
      </button>
      <span className="status-title" title={title}>{title}</span>
      <DetachButton mode={approvalMode} detached={detached} onDetach={onDetach} onReattach={onReattach} />
      <button className="status-btn" title="Disconnect" aria-label="Disconnect" onClick={onDisconnect}>
        <EjectIcon />
      </button>
      <button className="status-btn" title="New session" aria-label="New session" onClick={onNewSession}>
        <PlusIcon />
      </button>
    </div>
  );
};
