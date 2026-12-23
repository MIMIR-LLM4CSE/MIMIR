import React, { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ChatMessage, ToolActivity } from "../types";
import type { ThinkingBlock } from "../state/chatReducer";
import { ChatMessage as ChatMessageView } from "./ChatMessage";
import { MarkdownContent } from "./MarkdownContent";
import { ToolActivityList } from "./ToolActivityList";
import { ThinkingPanel } from "./ThinkingPanel";
import { GlobalApprovalBar } from "./GlobalApprovalBar";
import { StreamingStatus } from "./StreamingStatus";
import { StepsFold } from "./StepsFold";
import { orderLiveStream } from "./liveStreamUtils";
import { isStep, latestExecId, layoutThread, type ThreadBlock } from "./threadBlocks";
import { RowChoices } from "../hooks/useRowChoice";
import type { Rewind } from "../hooks/useRewind";
import type { SkillNames } from "./mentionHighlight";

/** Messages rendered at first, and added each time the reader reaches the top. */
export const THREAD_WINDOW_STEP = 120;
/** How close to the top, in px, counts as reaching it. */
const GROW_THRESHOLD_PX = 300;

interface Props {
  messages: ChatMessage[];
  busy: boolean;
  /** The turn waits on its agent being built, not on the model. */
  starting?: boolean;
  /** Prose of the turn in flight. Rendered below the transcript, never in it:
   *  the loop may still send the model back to work, and a draft that lived in
   *  the transcript would then have to be deleted out of it. */
  draft?: string;
  /** Arrival stamp of the draft's first token — places the prose among this
   *  step's cards. Null while there is no prose. */
  draftSeq?: number | null;
  /** Tool calls for the current (in-flight) step, not yet frozen into a message. */
  liveToolCalls?: ToolActivity[];
  /** Reasoning blocks for the current (in-flight) step, not yet frozen. */
  liveThinkingBlocks?: ThinkingBlock[];
  /** Rendered in place of the message list when there are no messages. */
  emptyState?: React.ReactNode;
  /** The turn waits on the user's answer to a question: not over, though not busy. */
  parked?: boolean;
  /** Shown at the end of the thread, under the last message. */
  tail?: React.ReactNode;
  /** When true, a spinner replaces the thread (e.g. while a session loads). */
  loading?: boolean;
  chatThreadRef: React.RefObject<HTMLDivElement>;
  bottomRef: React.RefObject<HTMLDivElement>;
  lastUserMsgRef: React.RefObject<HTMLDivElement>;
  onScroll: () => void;
  onApprovalResponse: (id: string, choice: "y" | "n" | "a", approvedFiles?: string[]) => void;
  /** Re-runs the last turn; surfaced as a Retry button on the latest error card. */
  onRetry?: () => void;
  /** Detach a still-running tool call. Offered on live rows only — a frozen row
   *  has already ended, and there is nothing left to move. */
  onDivert?: (id: string) => void;
  /** Editing a sent message: which one is open, and the means to rewind to it. */
  rewind?: Rewind;
  /** The skills a "/name" in a user message invokes. */
  skills?: SkillNames;
}

/**
 * The scrollable conversation pane: messages by kind, frozen tool and reasoning cards,
 * and the live ones at the bottom until they freeze. Purely presentational.
 */
export const ChatThread: React.FC<Props> = ({
  messages,
  busy,
  starting = false,
  draft = "",
  draftSeq = null,
  liveToolCalls = [],
  liveThinkingBlocks = [],
  emptyState,
  parked = false,
  tail,
  loading,
  chatThreadRef,
  bottomRef,
  lastUserMsgRef,
  onScroll,
  onApprovalResponse,
  onRetry,
  onDivert,
  rewind,
  skills,
}) => {
  // All message kinds render via renderMessage; thinking blocks (frozen) and
  // tool lists each have their own render branch in ChatMessage.
  const visible = messages;

  const lastIdx = visible.length - 1;
  let lastUserIdx = -1;
  for (let i = lastIdx; i >= 0; i--) {
    if (visible[i].role === "user") { lastUserIdx = i; break; }
  }

  const liveBlocks = liveThinkingBlocks.filter((b) => b.text.trim().length > 0);
  const liveDraftSeq = draft.trim().length > 0 ? draftSeq ?? 0 : null;

  // A message can land while the step is still in flight — a steer bubble, an edit
  // card, a session-command reply. It sits at the tail of the transcript, stamped,
  // and is drawn inside the live area at its stamp: rendering the whole transcript
  // above the live area put a steer bubble above the prose it interrupted.
  const liveFloor = Math.min(
    liveDraftSeq ?? Infinity,
    ...liveBlocks.map((b) => b.seq),
    ...liveToolCalls.map((t) => t.seq ?? Infinity),
  );
  let settledCount = visible.length;
  while (settledCount > 0) {
    const seq = visible[settledCount - 1].seq;
    if (seq === undefined || seq <= liveFloor) break;
    settledCount--;
  }
  const duringStep = visible.slice(settledCount);

  // Only the tail of a long history is rendered: a session of thousands of rows cost
  // every render and every relayout. The window starts at the last STEP messages of
  // the conversation on screen, and opening another conversation starts it again.
  const firstId = visible[0]?.id;
  const [win, setWin] = useState<{ first: string | undefined; start: number }>(
    () => ({ first: firstId, start: Math.max(0, settledCount - THREAD_WINDOW_STEP) }));
  let start = win.start;
  if (win.first !== firstId) {
    start = Math.max(0, settledCount - THREAD_WINDOW_STEP);
    setWin({ first: firstId, start });
  }
  start = Math.min(start, settledCount);

  // Forgotten with the conversation: the ids of its rows are only unique within one.
  const rowChoices = useMemo(() => new Map<string, boolean | null>(), [firstId]);

  // Where the reader was when the window grew, so the rows they were looking at stay
  // put once the older ones are inserted above them.
  const anchorRef = useRef<{ height: number; top: number } | null>(null);
  const showEarlier = useCallback(() => {
    const el = chatThreadRef.current;
    if (!el || anchorRef.current) return;
    anchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
    setWin((w) => ({ ...w, start: Math.max(0, w.start - THREAD_WINDOW_STEP) }));
  }, [chatThreadRef]);

  useLayoutEffect(() => {
    const el = chatThreadRef.current;
    const anchor = anchorRef.current;
    if (!el || !anchor) return;
    anchorRef.current = null;
    el.scrollTop = anchor.top + (el.scrollHeight - anchor.height);
  }, [start, chatThreadRef]);

  const working = busy || starting || parked
    || messages.some((m) => m.kind === "approval" && !!m.approval);
  const blocks = useMemo(
    () => layoutThread(messages.slice(start, settledCount), working),
    [messages, start, settledCount, working],
  );

  const latestExec = useMemo(
    () => latestExecId(messages, liveToolCalls), [messages, liveToolCalls]);

  const handleScroll = useCallback(() => {
    onScroll();
    const el = chatThreadRef.current;
    if (el && start > 0 && el.scrollTop < GROW_THRESHOLD_PX) showEarlier();
  }, [onScroll, chatThreadRef, start, showEarlier]);

  const liveEntries = orderLiveStream({
    thinking: liveBlocks,
    tools: liveToolCalls,
    draftSeq: liveDraftSeq,
    messages: duringStep,
  });

  // One animated status line, pinned to the bottom of the thread for as long as
  // the agent is busy — whatever else is on screen. It is the only place the
  // status word shows, so the draft and the live reasoning line carry none.
  // A turn at work, or the agent being built — by a first query or by the drawer, which
  // starts it before any turn exists.
  const showStatusLine = busy || starting;
  const statusLine = showStatusLine && (
    <div className="agent-thinking">
      <StreamingStatus label={starting ? "Starting MIMIR — model backend and MCP servers" : undefined} />
    </div>
  );

  // ── One message → one render path, dispatched by kind ──────────────────────
  const renderMessage = (msg: ChatMessage) => {
    if (msg.kind === "approval" && msg.approval) {
      return (
        <div className="inline-approval-wrap" key={msg.id}>
          <GlobalApprovalBar
            approval={msg.approval}
            onRespond={(choice) => onApprovalResponse(msg.approval!.id, choice)}
          />
        </div>
      );
    }

    // Skip approval shells that carry no content.
    if (msg.kind === "approval") return null;

    const isLastUser = msg === visible[lastUserIdx];
    const isLatestError = msg.kind === "error" && msg === visible[lastIdx];

    return (
      <div key={msg.id} data-msg-id={msg.id} ref={isLastUser ? lastUserMsgRef : undefined}>
        <ChatMessageView
          message={msg}
          onRetry={isLatestError ? onRetry : undefined}
          onEdit={rewind?.start}
          edit={rewind && rewind.editingId === msg.id ? rewind : undefined}
          skills={skills}
          latestExec={msg.tools?.some((t) => t.id === latestExec) ? latestExec : undefined}
        />
      </div>
    );
  };

  const renderBlock = (block: ThreadBlock): React.ReactNode => {
    if (block.kind === "message") return renderMessage(block.message);
    if (block.kind === "rail") {
      return <div className="rail" key={`rail-${block.id}`}>{block.messages.map(renderMessage)}</div>;
    }
    return (
      <StepsFold key={`fold-${block.id}`} summary={block.summary} pinned={block.pinned}>
        {() => block.blocks.map(renderBlock)}
      </StepsFold>
    );
  };

  /** One element of the step in flight, and whether it goes on the rail. */
  const renderLive = (entry: (typeof liveEntries)[number]): { step: boolean; node: React.ReactNode } => {
    switch (entry.kind) {
      case "message":
        return { step: isStep(entry.message), node: renderMessage(entry.message) };
      case "thinking":
        return {
          step: true,
          node: (
            <ThinkingPanel
              key={entry.block.id}
              id={entry.block.id}
              text={entry.block.text}
              live={!entry.block.done}
              startedAt={entry.block.startedAt}
              durationMs={entry.block.durationMs}
              tokens={entry.block.tokens}
            />
          ),
        };
      case "tools":
        return {
          step: true,
          node: (
            <ToolActivityList
              key={`tools-${entry.seq}`}
              tools={entry.tools}
              onDivert={onDivert}
              latestExec={latestExec}
            />
          ),
        };
      // The turn in flight. It joins the transcript only once the loop accepts it; until
      // then it lives here, where clearing it reads as "still working" rather than as an
      // answer being taken away.
      default:
        return {
          step: false,
          node: (
            <div className="chat-message agent chat-draft" key="draft">
              <div className="message-body">
                <MarkdownContent text={draft} />
              </div>
            </div>
          ),
        };
    }
  };
  // Neighbouring steps share a rail, as they do once frozen.
  const live: { step: boolean; nodes: React.ReactNode[] }[] = [];
  for (const entry of liveEntries) {
    const { step, node } = renderLive(entry);
    const last = live[live.length - 1];
    if (step && last?.step) last.nodes.push(node);
    else live.push({ step, nodes: [node] });
  }

  return (
    <div
      className="chat-thread"
      ref={chatThreadRef}
      onScroll={handleScroll}
      role="log"
      aria-live="polite"
      aria-label="Conversation"
    >
      {visible.length === 0 ? (
        <>
          {emptyState}
          {statusLine}
        </>
      ) : loading ? (
        <div className="session-loading">
          <span className="inline-spinner" aria-hidden="true" />
          Loading session…
        </div>
      ) : (
        <RowChoices.Provider value={rowChoices}>
          {start > 0 && (
            <button className="thread-more" onClick={showEarlier}>
              Show earlier messages ({start} hidden)
            </button>
          )}
          {blocks.map(renderBlock)}

          {/* The step in flight, in the order it arrived: prose, reasoning and
              tool rows are three separate streams, and orderLiveStream reads
              their arrival stamps back into one list. The freeze goes through
              the same function, so nothing moves when the step ends. */}
          {live.map(({ step, nodes }, i) =>
            step ? <div className="rail" key={`live-rail-${i}`}>{nodes}</div> : nodes)}

          {/* Animated status line — pinned to the bottom while the agent is busy */}
          {statusLine}
        </RowChoices.Provider>
      )}
      {!loading && tail}
      <div ref={bottomRef} />
    </div>
  );
};
