import React from "react";
import type { ChatMessage as IChatMessage, DiffEntry } from "../types";
import { MarkdownContent } from "./MarkdownContent";
import { FileDiff, openDiff } from "./FileDiff";
import { countDiffLines } from "./diffUtils";
import { ToolActivityList } from "./ToolActivityList";
import { CommandResult } from "./CommandResult";
import { ThinkingPanel } from "./ThinkingPanel";
import { CompletionReport } from "./CompletionReport";
import { splitAnswerCompletion } from "./completionUtils";
import { splitAnswerLedger } from "./ledgerUtils";
import { MentionText } from "./MentionText";
import type { SkillNames } from "./mentionHighlight";
import { MessageEditor } from "./MessageEditor";
import type { Rewind } from "../hooks/useRewind";
import { useRowChoice } from "../hooks/useRowChoice";

interface Props {
  message: IChatMessage;
  /** When provided, an error card shows a "Retry" button that re-runs the turn. */
  onRetry?: () => void;
  /** Reopen this message for editing (a double-click); offered on the user messages that opened a turn. */
  onEdit?: (id: string) => void;
  /** Set on the one message being edited only, so every other bubble stays memoized. */
  edit?: Rewind;
  /** The skills a "/name" in a user message invokes, drawn as chips. */
  skills?: SkillNames;
  /** The thread's latest command, set on the message that holds it only, as for `edit`. */
  latestExec?: string;
}

/** A file the agent wrote, one step of the rail: its diff opens under its line. */
const EditedFile: React.FC<{ id: string; diff: DiffEntry; live: boolean }> = ({ id, diff, live }) => {
  const [open, setOpen] = useRowChoice(id);
  const { adds, dels } = countDiffLines(diff.patch ?? "");
  const name = diff.file.split("/").pop() || diff.file;
  // The directory alone, never the path again: the row shows the file name beside it.
  // Empty for a file at the root.
  const dir = diff.file.slice(0, diff.file.length - name.length).replace(/\/$/, "");
  return (
    <div className="edit-file rail-step" data-tone="edit">
      <div className={`edit-file-row${live ? " edit-file-row--live" : ""}`}>
        <span className={`step-dot${live ? " step-dot--live" : ""}`} aria-hidden="true" />
        <span className="tool-kind">
          {live ? "Changing" : diff.is_delete ? "Deleted" : diff.is_new ? "Created" : "Changed"}
        </span>
        <button className="edit-file-name" title={diff.file} onClick={() => openDiff(diff)}>
          {name}
        </button>
        {dir && <span className="edit-file-path" title={diff.file}>{dir}</span>}
        {!live && (
          <>
            <span className="edit-stat edit-stat--add">+{adds}</span>
            <span className="edit-stat edit-stat--del">−{dels}</span>
          </>
        )}
        {diff.patch && (
          <button
            className="edit-file-disclose"
            onClick={() => setOpen(!open)}
            aria-expanded={!!open}
            aria-label={open ? `Hide diff: ${diff.file}` : `Show diff: ${diff.file}`}
          >
            <span className={`edit-file-chevron${open ? " edit-file-chevron--open" : ""}`}>▸</span>
          </button>
        )}
      </div>
      {open && diff.patch && (
        <div className="edit-file-diff">
          <FileDiff diff={diff} hideHeader />
        </div>
      )}
    </div>
  );
};

const ChatMessageInner: React.FC<Props> = ({ message, onRetry, onEdit, edit, skills, latestExec }) => {
  // Approval cards belong to the GlobalApprovalBar above the input; rendering one inline
  // as well would show the same card twice.
  if (message.kind === "approval" && message.approval) {
    return null;
  }

  // Frozen tool-activity block (kind="tools") — a step's tool calls baked into
  // the message stream. Rendered without an avatar so it reads as a sub-step.
  if (message.kind === "tools") {
    return <ToolActivityList tools={message.tools ?? []} latestExec={latestExec} />;
  }

  // The answer to a session command the user typed. Not agent prose, so it gets
  // neither the bubble nor the markdown pass — it is a result, and it says which
  // command produced it.
  if (message.kind === "command" && message.command) {
    return <CommandResult result={message.command} />;
  }

  // Frozen reasoning block (kind="thinking") — a collapsed, re-openable panel.
  if (message.kind === "thinking") {
    return (
      <ThinkingPanel
        id={message.id}
        text={message.text ?? ""}
        live={false}
        durationMs={message.thinkingDurationMs}
        tokens={message.thinkingTokens}
      />
    );
  }

  if (message.kind === "editing") {
    return (
      <div className="edit-card">
        {(message.diffs ?? []).map((d) => (
          <EditedFile key={d.file} id={`${message.id}:${d.file}`} diff={d} live={!!message.live} />
        ))}
      </div>
    );
  }

  const isUser = message.role === "user";
  // The verification ledger and the completion report both ride at the end of the
  // answer text (history keeps them for the model). The ledger is stripped and not
  // shown; it is appended last, so it comes off first and the report is the tail.
  const { body: withReport } = splitAnswerLedger(message.text ?? "");
  const { body: answerBody, report } = splitAnswerCompletion(withReport);

  // A message that opened a turn is edited by double-clicking it; its tint on hover
  // says so. Editing it goes back to it.
  const editable = isUser && !edit && !!onEdit && !!message.opensTurn && !message.queued
    && message.kind === "text";
  const editProps = editable ? {
    className: "message-body message-body--editable",
    title: "Double-click to edit — goes back to this message",
    tabIndex: 0,
    onDoubleClick: () => onEdit!(message.id),
    // A double-click would otherwise select a word before the editor replaces it.
    onMouseDown: (e: React.MouseEvent) => { if (e.detail > 1) e.preventDefault(); },
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.key === "Enter" && e.target === e.currentTarget) { e.preventDefault(); onEdit!(message.id); }
    },
  } : { className: edit ? "message-body message-body--editing" : "message-body" };

  return (
    // A user message keeps the colour of the mode it was sent in.
    <div className={`chat-message ${isUser ? "user" : "agent"}`} data-mode={isUser && !edit ? message.mode : undefined}>
      <div {...editProps}>
        {/* Main content */}
        {message.kind === "error" ? (
          <div className="error-card" role="alert">
            <span className="error-card__icon" aria-hidden="true">⚠</span>
            <div className="error-card__body">
              <div className="error-card__title">Something went wrong</div>
              <div className="error-card__text">{message.text}</div>
              {onRetry && (
                <button className="error-card__retry" onClick={onRetry}>
                  Retry
                </button>
              )}
            </div>
          </div>
        ) : message.kind === "text" && !isUser ? (
          <>
            {/* Reasoning is rendered in-stream via kind="thinking" panels, so it
                is intentionally NOT duplicated on the answer bubble here. */}
            <MarkdownContent text={answerBody} />
            {report && <CompletionReport block={report} />}
            {(message.diffs ?? []).length > 0 && (
              <div className="diff-list">
                {(message.diffs ?? []).map((d, i) => (
                  <FileDiff key={i} diff={d} />
                ))}
              </div>
            )}
          </>
        ) : (
          edit ? (
            <MessageEditor initialText={message.text ?? ""} rewind={edit} />
          ) : (
            <div className="user-text">
              <MentionText text={message.text ?? ""} skills={skills} />
              {message.queued && (
                <span className="steer-badge" title="Queued — will reach MIMIR at its next step">
                  ↯ queued
                </span>
              )}
            </div>
          )
        )}
      </div>
    </div>
  );
};

// Memoized so streaming a new bubble doesn't re-render every prior message.
// Props are stable per message id; callbacks from App are useCallback-wrapped.
export const ChatMessage = React.memo(ChatMessageInner);
