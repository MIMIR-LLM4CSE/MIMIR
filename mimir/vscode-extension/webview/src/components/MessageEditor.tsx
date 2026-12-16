import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Rewind } from "../hooks/useRewind";

interface Props {
  initialText: string;
  rewind: Rewind;
}

/** Tallest the editor grows before it scrolls, as a share of the window. */
const MAX_EDITOR_SHARE = 0.5;

/** The card's head: what is happening, and what sending it costs. */
const EditHead: React.FC<{ title: string; note?: string }> = ({ title, note }) => (
  <div className="message-editor__head">
    <span className="message-editor__icon" aria-hidden="true">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5}
           strokeLinecap="round" strokeLinejoin="round">
        <path d="M10.8 2.7l2.5 2.5L6 12.5 3 13l.5-3z" />
        <path d="M9.5 4l2.5 2.5" />
      </svg>
    </span>
    <span className="message-editor__title">{title}</span>
    {note && <span className="message-editor__note">{note}</span>}
  </div>
);

/**
 * A sent message reopened for editing: the bubble turns into a card the width of the
 * thread, the text as large as the chat's and growing with it, and what follows the
 * message is dimmed, since sending removes it. Sending it shows what going
 * back to it undoes — files put back or removed, runs stopped, the turn in flight — and
 * waits for a confirmation; with nothing to undo it goes at once.
 */
export const MessageEditor: React.FC<Props> = ({ initialText, rewind }) => {
  const [text, setText] = useState(initialText);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const { plan, pendingText, working } = rewind;

  useEffect(() => {
    const area = areaRef.current;
    if (!area) return;
    area.focus({ preventScroll: true });
    area.setSelectionRange(area.value.length, area.value.length);
    // The card is taller than the bubble was: once the thread has settled, bring all of
    // it into view, the double-click that opened it having released the bottom pin.
    const frame = requestAnimationFrame(() =>
      area.closest(".message-body")?.scrollIntoView?.({ block: "nearest" }));
    return () => cancelAnimationFrame(frame);
  }, []);

  // The box is as tall as its text, up to half the window: the whole message is read
  // as it is edited, never through a two-line slot.
  useLayoutEffect(() => {
    const area = areaRef.current;
    if (!area) return;
    area.style.height = "auto";
    const ceiling = Math.round(window.innerHeight * MAX_EDITOR_SHARE);
    area.style.height = `${Math.min(area.scrollHeight + 2, ceiling)}px`;
    area.style.overflowY = area.scrollHeight + 2 > ceiling ? "auto" : "hidden";
  }, [text, pendingText]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      rewind.cancel();
    } else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      rewind.submit(text);
    }
  };

  if (pendingText !== null) {
    if (working || !plan) {
      return (
        <div className="rewind-card rewind-card--busy" role="status">
          <span className="inline-spinner" aria-hidden="true" />
          {working ? "Going back…" : "Checking what this undoes…"}
        </div>
      );
    }
    if (!plan.available) {
      return (
        <div className="rewind-card" role="alert">
          <EditHead title={plan.reason ? "Could not go back" : "This message cannot be edited"} />
          <div className="rewind-card__row">
            {plan.reason || "No checkpoint was kept for it, so going back to it is not possible."}
          </div>
          <div className="message-editor__foot">
            <button className="rewind-btn" onClick={rewind.cancel}>Close</button>
          </div>
        </div>
      );
    }
    return <RewindConfirm plan={plan} onConfirm={rewind.confirm} onBack={rewind.back} />;
  }

  return (
    <div className="message-editor">
      <EditHead title="Edit message" note="what follows it is removed when you send" />
      <textarea
        ref={areaRef}
        className="message-editor__input"
        value={text}
        rows={1}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        aria-label="Edit message"
      />
      <div className="message-editor__foot">
        <span className="message-editor__keys">
          <kbd>Enter</kbd> send · <kbd>Shift</kbd>+<kbd>Enter</kbd> new line · <kbd>Esc</kbd> cancel
        </span>
        <button className="rewind-btn" onClick={rewind.cancel}>Cancel</button>
        <button className="rewind-btn rewind-btn--primary" disabled={!text.trim()}
                onClick={() => rewind.submit(text)}>
          Send <span aria-hidden="true">↑</span>
        </button>
      </div>
    </div>
  );
};

interface ConfirmProps {
  plan: NonNullable<Rewind["plan"]>;
  onConfirm: () => void;
  onBack: () => void;
}

/** What going back undoes, before anything is touched. */
export const RewindConfirm: React.FC<ConfirmProps> = ({ plan, onConfirm, onBack }) => {
  const files = plan.files ?? [];
  const runs = plan.runs ?? [];
  const conflicts = plan.conflicts ?? [];
  const unrestorable = plan.unrestorable ?? [];
  return (
    <div className="rewind-card">
      <EditHead title="Go back to this message?" note="what follows it is removed from the conversation" />
      {plan.turn_running && <div className="rewind-card__row">The turn in progress is stopped.</div>}
      {files.length > 0 && (
        <Section title={`Files put back (${files.length})`}
                 items={files.map((f) => `${f.action === "delete" ? "remove" : "restore"} · ${f.path}`)} />
      )}
      {runs.length > 0 && (
        <Section title={`Runs stopped (${runs.length})`}
                 items={runs.map((r) => r.cancellable ? r.job_key : `${r.job_key} (cannot be stopped from here)`)} />
      )}
      {conflicts.length > 0 && (
        <Section warn title="Left as they are — changed since by someone else" items={conflicts} />
      )}
      {unrestorable.length > 0 && (
        <Section warn title="Not put back — no copy was kept" items={unrestorable} />
      )}
      <div className="message-editor__foot">
        <button className="rewind-btn" onClick={onBack}>Back</button>
        <button className="rewind-btn rewind-btn--primary" onClick={onConfirm}>Go back and send</button>
      </div>
    </div>
  );
};

const Section: React.FC<{ title: string; items: string[]; warn?: boolean }> = ({ title, items, warn }) => (
  <div className={`rewind-card__section${warn ? " rewind-card__section--warn" : ""}`}>
    <div className="rewind-card__section-title">{title}</div>
    <ul>
      {items.map((item) => <li key={item}>{item}</li>)}
    </ul>
  </div>
);
