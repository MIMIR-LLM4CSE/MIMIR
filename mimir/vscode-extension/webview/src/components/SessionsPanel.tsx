import React, { useState, useRef, useCallback } from "react";
import type { SessionMeta } from "../types";
import { groupSessions, sessionLabel } from "./drawerUtils";

interface Props {
  sessions: SessionMeta[];
  activeSessionId: string | null;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
  onRename: (id: string, title: string) => void;
}

function relativeTime(isoString: string): string {
  if (!isoString) return "";
  const now = Date.now();
  const then = new Date(isoString).getTime();
  const diffMs = now - then;
  const diffSec = Math.floor(diffMs / 1000);
  if (diffSec < 60) return "just now";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  if (diffDay < 30) return `${diffDay}d ago`;
  return new Date(isoString).toLocaleDateString();
}

/** The badge for what a conversation is doing, or nothing when it is idle.
 *
 *  Conversations run turns at once, so one the user is not reading can be working —
 *  invisible without this. "Waiting on you" outranks "running" because it is the one that
 *  needs an action: the agent blocks on that answer with no timeout, so the conversation
 *  stays stopped until somebody answers it.
 */
function activityOf(session: SessionMeta): Activity | null {
  if (session.parked) return { kind: "parked", label: "waiting on you", title: "Waiting for your answer" };
  if (session.running) return { kind: "running", label: "running", title: "A turn is in flight" };
  if (session.queued) return { kind: "queued", label: "queued", title: "Starts when an agent slot frees" };
  return null;
}

interface Activity {
  kind: "parked" | "running" | "queued";
  label: string;
  title: string;
}

/**
 * The History tab: the conversations to come back to, by the day each was last touched,
 * with a search over what their rows say. Double-click a title to rename it.
 */
export const SessionsPanel: React.FC<Props> = ({
  sessions,
  activeSessionId,
  onSelect,
  onDelete,
  onRename,
}) => {
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [query, setQuery] = useState("");
  const renameInputRef = useRef<HTMLInputElement>(null);

  const startRename = useCallback((session: SessionMeta, e: React.MouseEvent) => {
    e.stopPropagation();
    setRenamingId(session.id);
    setRenameValue(session.title || "");
    setTimeout(() => renameInputRef.current?.select(), 0);
  }, []);

  const commitRename = useCallback(
    (id: string) => {
      const title = renameValue.trim();
      if (title) onRename(id, title);
      setRenamingId(null);
    },
    [renameValue, onRename]
  );

  const handleRenameKey = useCallback(
    (e: React.KeyboardEvent, id: string) => {
      if (e.key === "Enter") {
        e.preventDefault();
        commitRename(id);
      } else if (e.key === "Escape") {
        // Escape ends the rename, not the drawer around it.
        e.preventDefault();
        setRenamingId(null);
      }
    },
    [commitRename]
  );

  const groups = groupSessions(sessions, query);
  return (
    <div className="sessions-list">
      {sessions.length > 0 && (
        <label className="drawer-search">
          <span className="drawer-search-icon" aria-hidden="true">
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round">
              <circle cx="7" cy="7" r="4.3" />
              <path d="M10.2 10.2 14 14" />
            </svg>
          </span>
          <input
            type="search"
            placeholder="Search conversations…"
            aria-label="Search conversations"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && query) {
                e.preventDefault();
                setQuery("");
              }
            }}
          />
        </label>
      )}
      {sessions.length === 0 && <div className="sessions-empty">No sessions yet</div>}
      {sessions.length > 0 && groups.length === 0 && (
        <div className="sessions-empty">No conversation matches “{query.trim()}”.</div>
      )}
      {groups.map((group) => (
        <section className="session-group" key={group.day} aria-label={group.day}>
          <div className="session-group-label">{group.day}</div>
          {group.sessions.map((session) => {
            const activity = activityOf(session);
            return (
              <div
                key={session.id}
                className={`session-item ${session.id === activeSessionId ? "active" : ""}`}
                onClick={() => {
                  if (renamingId !== session.id) onSelect(session.id);
                }}
              >
                <span className={`session-dot${activity ? ` is-${activity.kind}` : ""}`} aria-hidden="true" />
                <div className="session-item-body">
                  {renamingId === session.id ? (
                    <input
                      ref={renameInputRef}
                      className="session-rename-input"
                      value={renameValue}
                      onChange={(e) => setRenameValue(e.target.value)}
                      onBlur={() => commitRename(session.id)}
                      onKeyDown={(e) => handleRenameKey(e, session.id)}
                      onClick={(e) => e.stopPropagation()}
                      autoFocus
                    />
                  ) : (
                    <span
                      className="session-title"
                      onDoubleClick={(e) => startRename(session, e)}
                      title={sessionLabel(session) + "\n\nDouble-click to rename"}
                    >
                      {sessionLabel(session)}
                    </span>
                  )}
                  <span className="session-time">
                    {relativeTime(session.updated_at)}
                    {activity && (
                      <span className={`session-activity ${activity.kind}`} title={activity.title}>
                        {activity.label}
                      </span>
                    )}
                  </span>
                </div>
                <button
                  className="session-delete-btn"
                  title="Delete session"
                  aria-label="Delete session"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDelete(session.id);
                  }}
                >
                  ×
                </button>
              </div>
            );
          })}
        </section>
      ))}
    </div>
  );
};
