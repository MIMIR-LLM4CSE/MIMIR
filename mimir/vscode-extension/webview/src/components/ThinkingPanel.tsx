import React, { useLayoutEffect } from "react";
import { useElapsed, formatDuration } from "../hooks/useElapsed";
import { useRowChoice } from "../hooks/useRowChoice";
import { useStickToBottom } from "../hooks/useStickToBottom";
import { estimateTokens, formatTokens } from "./tokens";

interface Props {
  id: string;
  /** Accumulated reasoning text. */
  text: string;
  /** True while the model is still emitting reasoning tokens. */
  live: boolean;
  /** Epoch ms when reasoning began (drives the live timer). */
  startedAt?: number;
  /** Final reasoning duration for a frozen panel. */
  durationMs?: number;
  /** Reasoning size in tokens, reported by the server when the block closed. */
  tokens?: number;
}

const TokenCount: React.FC<{ tokens: number }> = ({ tokens }) => (
  <span className="thinking-duration step-tokens" title={`About ${tokens.toLocaleString("en-US")} tokens of reasoning`}>
    {formatTokens(tokens)}
  </span>
);

/**
 * A model reasoning ("thinking") block, a step of the rail like the tool rows:
 *   - live  → its line, with the reasoning streaming below in dim italics;
 *   - frozen → a closed <details> line the reader can open.
 */
export const ThinkingPanel: React.FC<Props> = ({ id, text, live, startedAt, durationMs, tokens }) => {
  const [open, setOpen] = useRowChoice(id);
  const elapsed = useElapsed(startedAt ?? Date.now(), live);
  // The reasoning stream follows its own bottom as tokens land, and lets go when
  // the reader scrolls up to re-read (see useStickToBottom).
  const { ref: contentRef, scrollToBottom, onScroll } = useStickToBottom<HTMLPreElement>(24);

  useLayoutEffect(() => {
    if (live) scrollToBottom();
  }, [text, live, scrollToBottom]);

  if (live) {
    return (
      <div className="thinking-block thinking-block--live rail-step" data-tone="think">
        <div className="thinking-summary">
          <span className="step-dot step-dot--live" aria-hidden="true" />
          <span className="thinking-summary-label">Thinking</span>
          <span className="thinking-duration">{formatDuration(elapsed)}</span>
          <TokenCount tokens={estimateTokens(text)} />
        </div>
        <pre className="thinking-content" ref={contentRef} onScroll={onScroll}>{text}</pre>
      </div>
    );
  }

  return (
    <details
      className="thinking-block rail-step"
      data-tone="think"
      open={!!open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary className="thinking-summary">
        <span className="step-dot" aria-hidden="true" />
        <span className="thinking-summary-label">Thinking</span>
        {durationMs !== undefined && (
          <span className="thinking-duration">{formatDuration(durationMs)}</span>
        )}
        {!!tokens && <TokenCount tokens={tokens} />}
      </summary>
      <pre className="thinking-content">{text}</pre>
    </details>
  );
};
