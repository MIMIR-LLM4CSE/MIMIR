// The composer: one card with the attachments, the message box, and under it the mode, the
// approval mode, the context, the settings, and send or stop.

import React from "react";
import type { ApprovalMode } from "../types";
import type { useComposer } from "../hooks/useComposer";
import { ApprovalSwitcher } from "./ApprovalSwitcher";
import { DraftAttachments } from "./DraftAttachments";
import { DraftHighlight } from "./DraftHighlight";
import type { SkillNames } from "./mentionHighlight";
import { MentionAutocomplete } from "./MentionAutocomplete";
import { SlashAutocomplete } from "./SlashAutocomplete";
import { PlusIcon, SendIcon, StopIcon } from "./icons";
import { wrapIndex } from "./mentionUtils";

interface Props {
  composer: ReturnType<typeof useComposer>;
  busy: boolean;
  enabled: boolean;
  approvalMode: ApprovalMode;
  onApprovalModeChange: (mode: ApprovalMode) => void;
  onStop: () => void;
  /** Left of the card's foot, before the approval mode. */
  mode: React.ReactNode;
  /** After the approval mode. */
  model: React.ReactNode;
  /** Right of the foot, before send. */
  controls: React.ReactNode;
  /** The skills a "/name" in the draft invokes, tinted as typed. */
  skills?: SkillNames;
}

export const Composer: React.FC<Props> = ({
  composer, busy, enabled, approvalMode, onApprovalModeChange, onStop, mode, model, controls, skills,
}) => {
  const {
    input, activeEditor, textareaRef,
    mentionOpen, mentionItems, mentionIndex, setMentionIndex, pickMention,
    slashOpen, slashItems, slashIndex, setSlashIndex, pickSlash,
    attachActiveEditor, detachMention, submitQuery, handleKeyDown,
    onChange, onSelect, onBlur,
  } = composer;
  return (
    <div className="composer">
          {activeEditor && enabled && (
            <div className="active-file-bar">
              <button
                className="active-file-chip"
                onClick={attachActiveEditor}
                title="Attach the active editor file (and selection) to your message"
              >
                <PlusIcon />
                <span className="af-name">
                  {activeEditor.file}
                  {activeEditor.selection ? `:${activeEditor.selection}` : ""}
                </span>
              </button>
            </div>
          )}
          <DraftAttachments text={input} onRemove={detachMention} />
          <div className="input-row">
          {mentionOpen && (
            <MentionAutocomplete
              items={mentionItems}
              activeIndex={wrapIndex(mentionIndex, mentionItems.length)}
              onPick={pickMention}
              onHover={setMentionIndex}
            />
          )}
          {slashOpen && (
            <SlashAutocomplete
              items={slashItems}
              activeIndex={wrapIndex(slashIndex, slashItems.length)}
              onPick={pickSlash}
              onHover={setSlashIndex}
            />
          )}
          <div className="chat-input-wrap">
          <DraftHighlight text={input} inputRef={textareaRef} skills={skills} />
          <textarea
            ref={textareaRef}
            className="chat-input"
            rows={2}
            placeholder={
              busy
                ? "Steer MIMIR while it works"
                : "Message MIMIR, @ to attach, / for commands"
            }
            value={input}
            disabled={!enabled}
            onChange={onChange}
            onSelect={onSelect}
            onBlur={onBlur}
            onKeyDown={handleKeyDown}
          />
          </div>
          </div>
          <div className="composer-foot">
            {mode}
            <ApprovalSwitcher mode={approvalMode} onModeChange={onApprovalModeChange} />
            {model}
            <div className="composer-foot-end">
              {controls}
              {busy ? (
                <>
                  {input.trim() && (
                    <button
                      className="send-btn"
                      onClick={submitQuery}
                      title="Send steer (Enter) — queued for the agent's next step"
                      aria-label="Send steer message"
                    >
                      <SendIcon />
                    </button>
                  )}
                  <button
                    className="stop-btn"
                    onClick={onStop}
                    title="Stop (cancel current query)"
                    aria-label="Stop current query"
                  >
                    <StopIcon />
                  </button>
                </>
              ) : (
                <button
                  className="send-btn"
                  onClick={submitQuery}
                  disabled={!input.trim() || !enabled}
                  title="Send (Enter)"
                  aria-label="Send message"
                >
                  <SendIcon />
                </button>
              )}
            </div>
          </div>
    </div>
  );
};
