import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { MarkdownContent } from "./MarkdownContent";
import type { SubAgent } from "../types";
import {
  activityRows,
  anyRunning,
  changesText,
  elapsedText,
  grantSummary,
  parseTodo,
  promptText,
  stateLabel,
  taskTitle,
  workspaceLine,
} from "./subAgentPanelUtils";

interface Props {
  subAgents: SubAgent[];
  /** The one whose card was fetched in full (task, todo, handoff), if any. */
  opened: SubAgent | null;
  onRefresh: () => void;
  onOpen: (id: string) => void;
  onClose: () => void;
}

/**
 * The sub-agents of the session in view, as the drawer's Sub-agents tab: a card each,
 * its state, task and grant; opened, how far its checklist got and the steps it took.
 *
 * Deliberately not in the session list: a sub-agent is not a conversation the user can
 * return to, it is work one of their sessions sent out. So it lives here, under the
 * session that spawned it, and the panel only reads — relaunching one from here would
 * be a second way to delegate, behind the orchestrator's back.
 */
export const SubAgentsPanel: React.FC<Props> = ({
  subAgents,
  opened,
  onRefresh,
  onOpen,
  onClose,
}) => {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  // The cards are files another process writes; ask again on open, and after a run
  // ends the list is refreshed by the caller.
  useEffect(() => {
    onRefresh();
  }, [onRefresh]);

  // While something is working, keep the OPEN card live. The list itself is refreshed
  // by App, which polls for as long as a sub-agent is working whether this drawer is
  // open or not — the count on the button has to come down too, and a panel that owns
  // the only interval cannot make that happen while it is closed.
  const watching = anyRunning(subAgents);
  useEffect(() => {
    if (!watching || !expandedId) return;
    const timer = setInterval(() => onOpen(expandedId), 2000);
    return () => clearInterval(timer);
  }, [watching, expandedId, onOpen]);

  const toggle = (id: string) => {
    if (expandedId === id) {
      setExpandedId(null);
      onClose();
      return;
    }
    setExpandedId(id);
    onOpen(id);
  };

  return (
    <div className="sessions-list subagents-list">
      {subAgents.length === 0 && (
        <div className="sessions-empty">
          Nothing delegated in this session yet.
        </div>
      )}

      {subAgents.map((sub) => {
        const isOpen = expandedId === sub.id;
        const detail = isOpen && opened?.id === sub.id ? opened : null;
        const todo = parseTodo(detail?.todo);
        const done = todo.filter((item) => item.done).length;
        const steps = activityRows(detail?.activity).slice(-40);
        return (
          <div key={sub.id} className={`subagent-row state-${sub.state}${isOpen ? " open" : ""}`}>
            <button
              className="subagent-head"
              onClick={() => toggle(sub.id)}
              aria-expanded={isOpen}
            >
              <span className="subagent-task" title={taskTitle(sub)}>{taskTitle(sub)}</span>
              <span className="subagent-meta">
                <span className={`subagent-state state-${sub.state}`}>
                  {[stateLabel(sub), elapsedText(sub)].filter(Boolean).join(" · ")}
                </span>
                <span className="subagent-grant" title={grantSummary(sub)}>{grantSummary(sub)}</span>
              </span>
              <span className="drawer-chevron" aria-hidden="true" />
            </button>

            {isOpen && (
              <div className="subagent-detail">
                {todo.length > 0 && (
                  <div className="subagent-progress" title={`${done} of ${todo.length} done`}>
                    <span>{done} / {todo.length}</span>
                    <span className="drawer-meter" aria-hidden="true">
                      <span style={{ width: `${(100 * done) / todo.length}%` }} />
                    </span>
                  </div>
                )}
                {sub.model && <div className="subagent-model" title={sub.model}>{sub.model}</div>}
                {detail && workspaceLine(detail) && (
                  <div className="subagent-model" title={workspaceLine(detail)}>
                    {workspaceLine(detail)}
                  </div>
                )}
                {detail && promptText(detail) && (
                  <SubAgentText kind="prompt" title="Task given" text={promptText(detail)} />
                )}
                {steps.length > 0 && (
                  <div className="subagent-steps">
                    {/* Indexed key, not row.id: a status row has no id, and several in
                        a row would otherwise share the empty one. */}
                    {steps.map((row, i) => (
                      <div key={`${row.id}-${i}`} className={`subagent-step step-${row.status}`}>
                        <span className="subagent-step-mark" aria-hidden="true" />
                        <span className="subagent-step-label" title={row.label || row.name}>
                          {row.label || row.name}
                        </span>
                        {row.detail && (
                          <span className="subagent-step-detail" title={row.detail}>{row.detail}</span>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                {todo.length > 0 && (
                  <ul className="subagent-todo">
                    {todo.map((item, i) => (
                      <li key={i} className={item.done ? "done" : ""}>
                        <span className="subagent-todo-mark" aria-hidden="true">{item.done ? "✓" : "○"}</span>
                        <span>{item.text}</span>
                      </li>
                    ))}
                  </ul>
                )}
                {detail?.answer && (
                  <SubAgentText
                    kind="answer"
                    title={sub.state === "running" ? "So far" : sub.state === "finished" ? "Handoff" : "Last words"}
                    text={detail.answer}
                  />
                )}
                {detail && changesText(detail) && (
                  <SubAgentText kind="changes" title="Changes" text={changesText(detail)} />
                )}
                {detail && !detail.answer && todo.length === 0 && (
                  <div className="sessions-empty">
                    It left no checklist and no handoff.
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

const TEXT_ICON = { prompt: "↳", answer: "✦", changes: "±" } as const;

/**
 * What a sub-agent was asked, what it handed back or what it changed: a card with its title, the text as
 * Markdown, folded to a few lines with a fade when it is longer, and opened in place.
 */
const SubAgentText: React.FC<{ kind: keyof typeof TEXT_ICON; title: string; text: string }> = ({
  kind, title, text,
}) => {
  const [open, setOpen] = useState(false);
  const [long, setLong] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const body = bodyRef.current;
    if (body) setLong(body.scrollHeight > body.clientHeight + 4 || open);
  }, [text, open]);
  return (
    <section className={`subagent-text is-${kind}${open ? " is-open" : ""}${long && !open ? " is-clipped" : ""}`}>
      <div className="subagent-text-head">
        <span className="subagent-text-icon" aria-hidden="true">{TEXT_ICON[kind]}</span>
        <span className="subagent-text-title">{title}</span>
        {long && (
          <button className="subagent-text-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            {open ? "Show less" : "Show all"}
          </button>
        )}
      </div>
      <div className="subagent-text-body" ref={bodyRef}>
        <MarkdownContent text={text} />
      </div>
    </section>
  );
};
