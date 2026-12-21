import React from "react";

export interface ContextUsage {
  used_tokens: number;
  total_tokens: number;
  reserved_tokens: number;
  overhead_tokens?: number;
  /** True once the overhead is the server's own count rather than an estimate. */
  overhead_measured?: boolean;
  /** True while the conversation has no agent yet, so the system prompt and tools are
   *  missing from `used_tokens` — the figure is a floor, not a reading. */
  provisional?: boolean;
  /** Messages in the window the model sees this turn. */
  history_messages?: number;
  /** Messages in the untrimmed record kept on disk — larger once the budget has
   *  trimmed the window. */
  history_messages_full?: number;
}

/** How full the window is, against what is usable of it. */
export function contextReading(usage: ContextUsage): {
  pct: number; level: "ok" | "warn" | "full" | "floor"; label: string; detail: string;
} {
  const {
    used_tokens, total_tokens, reserved_tokens, overhead_tokens, overhead_measured,
    history_messages, history_messages_full, provisional,
  } = usage;
  const usable = Math.max(1, total_tokens - reserved_tokens);
  const overBy = used_tokens - usable;
  const over = overBy > 0 && !provisional;
  const pct = Math.min(100, Math.round((used_tokens / usable) * 100));

  const usedK = (used_tokens / 1000).toFixed(1);
  const totalK = (total_tokens / 1000).toFixed(0);
  const resK = (reserved_tokens / 1000).toFixed(0);
  const overK = (overBy / 1000).toFixed(1);

  const overheadNote = overhead_tokens
    ? ` · incl. ${(overhead_tokens / 1000).toFixed(1)}K system prompt + tools`
      + ` (${overhead_measured ? "measured" : "estimated"})`
    : provisional
      ? " · the system prompt and tools (~30K) are not counted yet — this conversation"
        + " has no agent running. The figure completes on the first query."
      : "";
  const trimNote =
    history_messages !== undefined && history_messages_full !== undefined
      && history_messages_full > history_messages
      ? ` · ${history_messages_full - history_messages} earlier message(s) trimmed from `
        + `the window (kept on disk, restored on resume)`
      : "";
  return {
    pct,
    level: provisional ? "floor" : over || pct >= 90 ? "full" : pct >= 70 ? "warn" : "ok",
    label: over ? `+${overK}K over` : provisional ? `≥${pct}%` : `${pct}%`,
    detail: over
      ? `Context OVERFLOW: ~${usedK}K used vs ${(usable / 1000).toFixed(0)}K usable `
        + `(+${overK}K over) · ${resK}K reserved for answer${overheadNote}${trimNote}`
      : `Context: ${provisional ? "at least" : "~"}${usedK}K / ${totalK}K tokens used`
        + ` · ${resK}K reserved for answer${overheadNote}${trimNote}`,
  };
}

const RADIUS = 6;
const LENGTH = 2 * Math.PI * RADIUS;

/** The context window as a ring that fills; the figure is written out once it is worth
 *  a look, and in the tooltip always. */
export const ContextRing: React.FC<{ usage: ContextUsage }> = ({ usage }) => {
  const { pct, level, label, detail } = contextReading(usage);
  return (
    <span className={`ctx-ring ctx-ring--${level}`} title={detail} role="img" aria-label={detail}>
      <svg viewBox="0 0 16 16" fill="none" strokeWidth={2} aria-hidden="true">
        <circle className="ctx-ring-track" cx="8" cy="8" r={RADIUS} />
        <circle
          className="ctx-ring-fill" cx="8" cy="8" r={RADIUS} transform="rotate(-90 8 8)"
          strokeDasharray={`${((LENGTH * pct) / 100).toFixed(1)} ${LENGTH.toFixed(1)}`}
        />
      </svg>
      {(level === "warn" || level === "full") && <span className="ctx-ring-label">{label}</span>}
    </span>
  );
};
