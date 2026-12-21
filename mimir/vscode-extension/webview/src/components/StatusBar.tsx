// The line above the chat: the drawer's button, the conversation's title, a new one. While
// a connection is being made, what it is doing and the way out.

import React from "react";
import type { ConnectionState } from "../types";
import { PanelIcon, PlusIcon } from "./icons";

interface Props {
  connection: ConnectionState;
  /** The title of the conversation on screen. */
  title: string;
  runningSubAgents: number;
  drawerOpen: boolean;
  onToggleDrawer: () => void;
  onNewSession: () => void;
  onCancelConnect: () => void;
  /** Given while a question stands in for the composer, whose menu holds it otherwise. */
  onDisconnect?: () => void;
}

export const StatusBar: React.FC<Props> = ({
  connection, title, runningSubAgents, drawerOpen, onToggleDrawer, onNewSession, onCancelConnect,
  onDisconnect,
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
      {onDisconnect && (
        <button className="status-text-btn" onClick={onDisconnect}>Disconnect</button>
      )}
      <button className="status-btn" title="New session" aria-label="New session" onClick={onNewSession}>
        <PlusIcon />
      </button>
    </div>
  );
};
