// What streams in during a step: prose, reasoning, transient status, command
// replies and the edit card a write opens.

import type { ChatMessage, DiffEntry } from "../../types";
import { type ChatHandlers, type ChatState } from "../chatState";
import { appendStamped, flushLive, commitDraft } from "./transcript";
import { noticeCard } from "../../notices";

/**
 * Stray output (whatever a tool printed): not shown, but noted, so the next token opens
 * a fresh bubble. Never read for its meaning: what MIMIR says comes as a `notice`.
 */
function noteActivity(state: ChatState, text: string): ChatState {
  return text.trim() ? { ...state, toolCallAfterToken: true } : state;
}

export const STREAM_HANDLERS: ChatHandlers = {
  token: (state, action, makeId) => {
    const delta = action.text;
    const isNewLLMStep = state.toolCallAfterToken;
    let s: ChatState = { ...state, toolCallAfterToken: false };
    if (isNewLLMStep) {
      // Only a step that actually produced cards is a boundary worth breaking
      // the prose at: prose written before this step's tools belongs above
      // them, so it is committed first and the cards are frozen in under it.
      // A bare status flagged activity that has nothing to show, and splitting
      // one turn's prose over it would fragment it for nothing.
      const hasCards =
        s.liveToolCalls.length > 0 ||
        s.liveThinkingBlocks.some((b) => b.text.trim().length > 0);
      if (hasCards) {
        s = flushLive(s, makeId);
      } else if (s.draft && !/\s$/.test(s.draft) && !/^\s/.test(delta)) {
        s = { ...s, draft: s.draft + "\n\n" };
      }
    }
    // The stamp of the first token is what later places this prose among the
    // step's cards; it is cleared with the draft, so a flush re-stamps.
    if (s.draftSeq === null) s = { ...s, draftSeq: s.nextSeq, nextSeq: s.nextSeq + 1 };
    return { ...s, draft: s.draft + delta };
  },

  stream_reset: (state, action) => {
    const textChars = Math.max(0, action.text_chars ?? 0);
    const thinkingChars = Math.max(0, action.thinking_chars ?? 0);
    const draft = state.draft.slice(0, Math.max(0, state.draft.length - textChars));
    const lastIdx = state.liveThinkingBlocks.length - 1;
    const liveThinkingBlocks = thinkingChars > 0 && lastIdx >= 0
      ? state.liveThinkingBlocks.map((b, i) =>
        i === lastIdx ? { ...b, text: b.text.slice(0, Math.max(0, b.text.length - thinkingChars)) } : b)
      : state.liveThinkingBlocks;
    return { ...state, draft, draftSeq: draft ? state.draftSeq : null, liveThinkingBlocks };
  },

  thinking_start: (state, _action, makeId) => {
    const s = { ...state, toolCallAfterToken: true };
    const last = s.liveThinkingBlocks[s.liveThinkingBlocks.length - 1];
    if (last && !last.done) return s; // reuse active block
    return {
      ...s,
      nextSeq: s.nextSeq + 1,
      liveThinkingBlocks: [
        ...s.liveThinkingBlocks,
        { id: makeId(), text: "", done: false, collapsed: false, startedAt: Date.now(), seq: s.nextSeq },
      ],
    };
  },

  thinking: (state, action, makeId) => {
    const thinkChunk = action.text;
    const s = { ...state, pendingThinking: state.pendingThinking + thinkChunk };
    if (s.liveThinkingBlocks.length === 0) {
      return {
        ...s,
        nextSeq: s.nextSeq + 1,
        liveThinkingBlocks: [{ id: makeId(), text: thinkChunk, done: false, collapsed: false, startedAt: Date.now(), seq: s.nextSeq }],
      };
    }
    const lastIdx = s.liveThinkingBlocks.length - 1;
    const last = s.liveThinkingBlocks[lastIdx];
    if (!last.done) {
      return {
        ...s,
        liveThinkingBlocks: s.liveThinkingBlocks.map((b, i) =>
          i === lastIdx
            ? { ...b, text: b.text + thinkChunk }
            : b
        ),
      };
    }
    return {
      ...s,
      nextSeq: s.nextSeq + 1,
      liveThinkingBlocks: [
        ...s.liveThinkingBlocks,
        { id: makeId(), text: thinkChunk, done: false, collapsed: false, startedAt: Date.now(), seq: s.nextSeq },
      ],
    };
  },

  thinking_end: (state, action) => {
    // It stays in the live stream, above the calls it led to, until the step freezes.
    const lastIdx = state.liveThinkingBlocks.length - 1;
    if (lastIdx < 0 || state.liveThinkingBlocks[lastIdx].done) return state;
    const now = Date.now();
    return {
      ...state,
      liveThinkingBlocks: state.liveThinkingBlocks.map((b, i) =>
        i === lastIdx
          ? { ...b, done: true, tokens: action.tokens, durationMs: Math.max(0, now - b.startedAt) }
          : b
      ),
    };
  },

  toggle_thinking: (state, action) => {
    const { id } = action;
    let liveThinkingBlocks = state.liveThinkingBlocks;
    if (liveThinkingBlocks.some((b) => b.id === id)) {
      liveThinkingBlocks = liveThinkingBlocks.map((b) =>
        b.id === id ? { ...b, collapsed: !b.collapsed } : b
      );
    }
    // 'live' doubles as the "expanded" flag for frozen thinking messages.
    const messages = state.messages.map((m) =>
      m.id === id && m.kind === "thinking" ? { ...m, live: !m.live } : m
    );
    return { ...state, liveThinkingBlocks, messages };
  },

  output: (state, action) => noteActivity(state, action.text),

  // What the engine or the harness tells of, worded here (`notices.ts`), as a command
  // card without a command: a rule across the thread, or a warning.
  notice: (state, action, makeId) => {
    const card = noticeCard(action);
    if (!card) return state;
    const s = commitDraft(state, makeId);
    return {
      ...s,
      nextSeq: s.nextSeq + 1,
      messages: appendStamped(s.messages, {
        id: makeId(), seq: s.nextSeq, role: "agent", kind: "command",
        command: {
          type: "command_output", command: "", title: card.title, items: card.items ?? [],
          note: card.note ?? "", tone: card.tone, transient: card.transient ?? false,
        },
      }),
    };
  },

  // The answer to a command the user typed. Unlike "output" — transient tool
  // chatter this reducer deliberately drops — it is rendered, because dropping it
  // made "/memory list" print nothing and "/memory clear" wipe the store in
  // silence. Does not touch `busy`: a session command runs beside a turn, not
  // as one.
  command_output: (state, action, makeId) => {
    const title = (action.title ?? "").trim();
    if (!title) return state;
    const s = commitDraft(state, makeId);
    return {
      ...s,
      nextSeq: s.nextSeq + 1,
      messages: appendStamped(s.messages, {
          id: makeId(),
          seq: s.nextSeq,
          role: "agent",
          kind: "command",
          // Carried whole rather than flattened to a line: the card decides how
          // a setting change and a twenty-row listing each want to look.
          command: {
            type: "command_output",
            command: action.command ?? "",
            title,
            items: (action.items ?? []).filter((i) => (i?.label ?? "").trim()),
            note: (action.note ?? "").trim(),
            tone: action.tone ?? "ok",
            transient: action.transient ?? false,
          },
      }),
    };
  },

  file_progress: (state, action, makeId) => {
    const progressDiffs: DiffEntry[] = action.diffs ?? [];
    if (progressDiffs.length === 0) return state;
    const s0 = commitDraft(state, makeId);
    const liveIdx = s0.messages.findIndex((m) => m.kind === "editing" && m.live);
    let messages: ChatMessage[];
    if (liveIdx >= 0) {
      messages = s0.messages.map((m, i) => {
        if (i !== liveIdx) return m;
        const existing = m.diffs ?? [];
        const merged = [...existing];
        for (const d of progressDiffs) {
          const fi = merged.findIndex((e) => e.file === d.file);
          if (fi >= 0) merged[fi] = d;
          else merged.push(d);
        }
        return { ...m, diffs: merged };
      });
    } else {
      // Stamped: the write that produced these diffs is a tool row of the step
      // in flight, and the card belongs under it rather than above the step.
      messages = appendStamped(s0.messages, {
        id: makeId(), seq: s0.nextSeq,
        role: "agent", kind: "editing", live: true, diffs: progressDiffs,
      });
      return { ...s0, nextSeq: s0.nextSeq + 1, messages };
    }
    return { ...s0, messages };
  },
};
