import React, { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import katex from "katex";
import type { ExecResult, FileTarget, MathResult, ToolActivity } from "../types";
import { vscodePostMessage } from "../hooks/useWebSocket";
import { subAgentTail } from "./subAgentUtils";
import { iconForKind, labelForKind } from "./toolIcons";
import { useElapsed, formatDuration } from "../hooks/useElapsed";

/** Terminal-style in/out panel for an exec-shaped result: the command (IN) and its
 *  output (OUT), each scrolling inside its own cap. stderr turns red only on a failed
 *  exit. While `pending` (it runs, or waits for approval) an empty OUT is not
 *  "(no output)". */
const ExecOutput: React.FC<{ exec: ExecResult; pending?: boolean }> = ({
  exec,
  pending,
}) => {
  const [full, setFull] = useState(false);
  const inRef = useRef<HTMLPreElement>(null);
  const outRef = useRef<HTMLDivElement>(null);
  const [overflows, setOverflows] = useState(false);

  const commandLines = (exec.command ?? "").split("\n");
  const noOutput = !exec.stdout && !exec.stderr;
  const awaitingOutput = !!pending && noOutput;
  // A detached run carries no exit code: without the first clause every diverted
  // run would read as a failure, since `undefined !== 0`.
  const failed = exec.returncode !== undefined && exec.returncode !== 0;
  const showNotes =
    failed || !!exec.truncated || (noOutput && !pending) || !!exec.running;

  // Detect whether *either* pane clips its content, so the expand control only
  // appears when it would actually do something (or to collapse back).
  useEffect(() => {
    const clipped = (el: HTMLElement | null) =>
      !!el && el.scrollHeight > el.clientHeight + 2;
    setOverflows(clipped(inRef.current) || clipped(outRef.current));
  }, [exec.command, exec.stdout, exec.stderr, full]);
  const showResize = overflows || full;

  return (
    <div
      className={
        "tool-exec" +
        (full ? " tool-exec--full" : "") +
        (failed ? " tool-exec--failed" : "")
      }
    >
      <div className="tool-exec-body">
        {exec.command && (
          <div className="tool-exec-section tool-exec-section--in">
            <span className="tool-exec-tag tool-exec-tag--in">IN</span>
            <pre
              className="tool-exec-cmd tool-exec-body-col"
              ref={inRef}
              title={exec.cwd ? `cwd: ${exec.cwd}` : undefined}
            >
              {commandLines.map((line, i) => (
                <div key={i}>
                  <span className="tool-exec-prompt" aria-hidden="true">{i === 0 ? "$" : "›"}</span>
                  {line}
                </div>
              ))}
            </pre>
          </div>
        )}
        {(!noOutput || awaitingOutput) && (
          <div className="tool-exec-section">
            <span className="tool-exec-tag tool-exec-tag--out">OUT</span>
            <div className="tool-exec-out tool-exec-body-col" ref={outRef}>
              {exec.stdout && <pre className="tool-exec-stdout">{exec.stdout}</pre>}
              {exec.stderr && <pre className="tool-exec-stderr">{exec.stderr}</pre>}
              {/* The pane is kept, empty, rather than left out: dropping it would
                  reflow the panel the moment the output lands. */}
              {awaitingOutput && (
                <pre className="tool-exec-waiting">no output yet…</pre>
              )}
            </div>
          </div>
        )}
      </div>
      {(showNotes || showResize) && (
        <div className="tool-exec-meta">
          {exec.running ? (
            <span
              className="tool-exec-badge tool-exec-badge--bg"
              title="Still running in the background — this is the output it had produced when it was detached"
            >
              background{exec.job_key ? ` · ${exec.job_key}` : ""}
            </span>
          ) : (
            failed && <span className="tool-exec-badge">exit {exec.returncode}</span>
          )}
          {noOutput && !pending && <span className="tool-exec-note">(no output)</span>}
          {exec.truncated && <span className="tool-exec-note">output truncated</span>}
          {showResize && (
            <button
              className="tool-exec-resize"
              onClick={() => setFull((f) => !f)}
            >
              {full ? "Collapse" : "Expand"}
            </button>
          )}
        </div>
      )}
    </div>
  );
};

/** A calculation typeset as one display equation: what was computed and its result.
 *  Built by the tool, so the row shows the work the way a reader writes it rather
 *  than as the call's argument string. A formula KaTeX cannot parse falls back to
 *  its source, never to an exception that would take the transcript down. */
const MathOutput: React.FC<{ math: MathResult }> = ({ math }) => {
  const html = useMemo(
    () =>
      katex.renderToString(math.latex, {
        displayMode: true,
        throwOnError: false,
        output: "htmlAndMathml",
      }),
    [math.latex],
  );
  return (
    <div
      className="tool-math"
      title={math.latex}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
};

/** Full-width panel carrying the error text of a failed tool call, wrapped and scrolling
 *  past a bounded height. Its button closes the row itself: the row's expand/collapse is
 *  the one control. */
const ErrorOutput: React.FC<{ error: string; onCollapse: () => void }> = ({
  error,
  onCollapse,
}) => (
  <div className="tool-error">
    <div className="tool-error-body">
      <span className="tool-exec-tag tool-exec-tag--err">ERR</span>
      <pre className="tool-error-text">{error}</pre>
    </div>
    <div className="tool-exec-meta">
      <button className="tool-exec-resize" onClick={onCollapse}>
        Collapse
      </button>
    </div>
  </div>
);

/** Open the file a row touched, with the lines it covered selected. */
function openTarget(target: FileTarget): void {
  vscodePostMessage({
    type: "open_file",
    file: target.path,
    line: target.line,
    end_line: target.end_line,
  });
}

/** *text* with the first occurrence of the target's file name made a link. The
 *  row head is itself a button, so the link stops the click from toggling the row.
 *  Text that does not contain the name is returned as is. */
function withFileLink(text: string, target?: FileTarget): React.ReactNode {
  const at = target ? text.lastIndexOf(target.name) : -1;
  if (!target || !target.name || at < 0) return text;
  const lines = target.line
    ? target.end_line && target.end_line !== target.line
      ? `:${target.line}-${target.end_line}`
      : `:${target.line}`
    : "";
  const open = (e: React.SyntheticEvent) => {
    e.stopPropagation();
    e.preventDefault();
    openTarget(target);
  };
  return (
    <>
      {text.slice(0, at)}
      <span
        className="tool-file-link"
        role="link"
        tabIndex={0}
        title={`Open ${target.path}${lines}`}
        onClick={open}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") open(e);
        }}
      >
        {target.name}
      </span>
      {text.slice(at + target.name.length)}
    </>
  );
}

/** What the row says: the tool's family of work, then what this call is doing.
 *
 *  The family is one declared word ("edit", "bash"), the one the icon is drawn from
 *  (`labelForKind` capitalises it). Beside it, dim, the model's sentence about this call;
 *  without one, the derived label, which is also the tooltip. */
const ToolHead: React.FC<{
  kind: string;
  doing?: string;
  target?: FileTarget;
  label: string;
}> = ({ kind, doing, label, target }) => (
  <>
    <span className="tool-kind">{labelForKind(kind)}</span>
    {(doing || label) && (
      <span className="tool-doing">{withFileLink(doing || label, target)}</span>
    )}
  </>
);

interface RowProps {
  tool: ToolActivity;
  /** Rows a delegating call produced — rendered as its collapsible content. */
  childRows?: ToolActivity[];
  /** Detach this run, keeping what it has already done. Absent on frozen rows. */
  onDivert?: (id: string) => void;
}

/** The custom properties the progress fill is drawn from. The count is passed twice:
 *  as a width, and as a bare number the stylesheet uses to stretch the MIMIR gradient
 *  over the whole row, so the fill uncovers it as the run advances instead of
 *  squeezing all of it into whatever width is done. Floored at 1 — it is a divisor. */
export function progressStyle(pct: number): CSSProperties {
  return {
    "--tool-progress": `${pct}%`,
    "--tool-progress-n": Math.max(1, pct),
  } as CSSProperties;
}

const ToolRow: React.FC<RowProps> = ({ tool, childRows = [], onDivert }) => {
  const isError = tool.status === "error";
  const hasExec = tool.exec !== undefined;
  const hasError = isError && !!tool.error;
  const hasChildren = childRows.length > 0;
  const hasMath = !isError && tool.math !== undefined;
  // Anything the row can reveal — exec panel, error text or a sub-agent's steps —
  // makes the head a working toggle. An inert failed row leaves its only explanation
  // cropped in the tail.
  const canExpand = hasExec || hasError || hasChildren || hasMath;
  // The tail is a narrow, single-line slot: an error there renders as a fragment
  // cropped mid-sentence. Failed rows keep it clear — the ✕ carries the status and
  // the full command/error is one click away.
  const tailSummary = isError ? "" : tool.summary;
  // Successful exec rows open by default (the IN/OUT panel visible), others stay
  // collapsed. Derived during render, so the panel opens in the same commit as the
  // result and the bottom-pinned thread sees its full height; a click overrides it.
  const [toggled, setToggled] = useState<boolean | null>(null);
  // A typeset calculation opens the same way: the equation is the result.
  const openByDefault = (hasExec && !isError) || hasMath;
  const expanded = toggled ?? openByDefault;
  const setExpanded = (next: boolean | ((prev: boolean) => boolean)) =>
    setToggled((prev) => {
      const current = prev ?? openByDefault;
      return typeof next === "function" ? next(current) : next;
    });

  // A row whose panel below carries the same thing in full does not say it on the line
  // too: the command of an exec row, the expression under its typeset equation. The
  // panel exists from the moment the call is made — the IN half is sent with the
  // `tool_call` event — so this holds whether it is open or closed. A failed exec row
  // is collapsed and still has its command one click away, which is where it belongs:
  // cropped at 38% of a line, it was a fragment of a command pretending to be one.
  const panelRestatesIt = (hasExec && !!tool.exec?.command) || hasMath;

  // The file name opens the file only once the call has succeeded on it: a failed
  // read or edit says nothing reliable about the file, and a running write may not
  // have created it yet. The description carries the link when the model happened to
  // name the file; otherwise the detail does, so it is never shown twice.
  const fileTarget = tool.status === "ok" ? tool.target : undefined;
  // Whichever of the two the row is showing is the one that may already carry the file
  // name — the label templates name it as often as a description does.
  const said = tool.doing || tool.label;
  const linkInDoing = !!fileTarget && said.includes(fileTarget.name);

  // The family of work: the word the row shows, and what its icon is drawn from. Both
  // derived here rather than carried on the row, because the icon is a *function* of the
  // family — and because one of them is an element (the GitHub mark), which would not
  // survive the trip through the stored transcript's JSON and would come back as a dead
  // object React refuses to render.
  //
  // Defaulted here and not only server-side: a row restored from a session recorded
  // before the field existed has no family, and the generic glyph is the honest answer.
  const kind = tool.kind || "tool";

  // Beside the description, the salient argument (the url, the job id, the file): what
  // the call acts on. Dropped where the panel below restates it (an open IN pane, a
  // typeset equation); the file name stands in when there is no preview.
  const detail = tool.detail || (!linkInDoing && fileTarget ? fileTarget.name : "");

  const running = tool.status === "running";
  // Latched locally rather than waiting for the row to change status: the request
  // travels to the shell server and back, and a control that stays live in the
  // meantime invites a second click on a run already on its way out.
  const [diverting, setDiverting] = useState(false);
  const canDivert = running && !!tool.divertible && !!onDivert;
  // A percentage is only meaningful while the run is going: a settled row's bar
  // would describe a moment that has passed. A backgrounded row is settled for the
  // turn but its run is not, and its watcher is what keeps the count current.
  const hasProgress =
    (running || tool.status === "background") && typeof tool.percent === "number";
  const pct = hasProgress ? Math.max(0, Math.min(100, tool.percent as number)) : 0;
  const elapsed = useElapsed(tool.startedAt, running);
  const duration = tool.durationMs ?? elapsed;

  // A run's exit code and its result are different facts: the badge carries what the
  // model said the output showed, and only appears once it has said it.
  const verdictBadge = tool.verdict ? (
    <span
      className={`tool-verdict tool-verdict--${tool.verdict}`}
      title={`The model judged this run's output: ${tool.verdict}`}
    >
      {tool.verdict}
    </span>
  ) : null;

  return (
    <div
      className={`tool-row tool-row--${tool.status}${tool.parentId ? " tool-row--child" : ""}`}
      // How anything outside this list finds the row again: the progress dock
      // watches it to know whether it has scrolled away, and scrolls back to it.
      data-tool-id={tool.id}
    >
      <div
        className={`tool-row-line${hasProgress ? " tool-row-line--progress" : ""}`}
        // The fill is a custom property rather than an element: the row is a button
        // whose hover paints its own background, so a bar *under* it would vanish on
        // hover and one beside it would cost the row a second line. The stylesheet
        // draws it as a translucent overlay from this one number.
        style={hasProgress ? progressStyle(pct) : undefined}
        role={hasProgress ? "progressbar" : undefined}
        aria-valuenow={hasProgress ? pct : undefined}
        aria-valuemin={hasProgress ? 0 : undefined}
        aria-valuemax={hasProgress ? 100 : undefined}
        aria-label={hasProgress ? tool.phase || tool.doing || tool.label : undefined}
      >
      <button
        className="tool-row-head"
        onClick={() => canExpand && setExpanded((e) => !e)}
        // Not `disabled`: a disabled button swallows the clicks of what it holds,
        // and the file name inside it must still open the file.
        aria-disabled={!canExpand || undefined}
        tabIndex={canExpand ? undefined : -1}
        title={tool.error || tool.label || tool.detail}
      >
        {/* Success is the norm and needs no mark; only failure gets a glyph, and it
            leads the row so the status is read before the label. */}
        {isError && (
          <span className="tool-status-glyph tool-status-glyph--error" aria-label="failed">
            ✕
          </span>
        )}
        {/* The bar already says the run is moving; a spinner on top of it only
            adds motion. It stays for runs that report no count. */}
        {running && !hasProgress ? (
          <span className="tb-spinner" aria-hidden="true" />
        ) : (
          <span className="tool-icon" aria-hidden="true">{iconForKind(kind)}</span>
        )}
        {/* Whose work this is. Several sub-agents run at once, and their rows sit in
            the same list as the agent's own — without the badge a reader cannot tell
            which run a line belongs to. */}
        {tool.origin && (
          <span className="tool-origin" title={`Work of sub-agent ${tool.origin}`}>
            {tool.origin}
          </span>
        )}
        <ToolHead
          kind={kind}
          doing={tool.doing}
          label={tool.label}
          target={linkInDoing ? fileTarget : undefined}
        />
        {detail && !panelRestatesIt && (
          // Its own tooltip, because this is the slot that gets cut: it is capped at a
          // share of the line and ellipsised there, and a url or a repository path is
          // exactly the kind of value whose *end* was the point. The head's tooltip
          // says what was called; this one says what it was called on.
          <span className="tool-detail" title={detail}>
            {withFileLink(detail, linkInDoing ? undefined : fileTarget)}
          </span>
        )}
        <span className="tool-row-tail">
          {/* What the run is doing. The dots are what say it is still doing it: a
              phase that only changes every few minutes would otherwise read as a
              frozen label on a row that has stopped. */}
          {tool.phase && running && (
            <span className="tool-phase" title={tool.phase}>
              {/* The text truncates on its own so the dots are never the part that
                  gets clipped — they are the half that says the run is still alive. */}
              <span className="tool-phase-text">{tool.phase}</span>
              <span className="streaming-dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
            </span>
          )}
          {tool.waiting && tool.status === "running" && (
            <span
              className="tool-summary"
              title="The sub-agent is in a model turn — no step to show yet"
            >
              {tool.waiting}
            </span>
          )}
          {hasChildren && (
            <span className="tool-summary tool-steps">{subAgentTail([tool, ...childRows], tool.id)}</span>
          )}
          {tool.childrenDropped ? (
            <span
              className="tool-summary"
              title="Sub-agent steps that were shed rather than shown"
            >
              +{tool.childrenDropped} more
            </span>
          ) : null}
          {tailSummary && <span className="tool-summary">{tailSummary}</span>}
          {verdictBadge}
          {hasProgress && <span className="tool-percent">{Math.round(pct)}%</span>}
          <span className="tool-duration">{formatDuration(duration)}</span>
          {canExpand && (
            <span className="tool-chevron" aria-hidden="true">
              {expanded ? "▾" : "▸"}
            </span>
          )}
        </span>
      </button>
      {/* Icon-only: the row is dense, and the label repeated what the tooltip and
          the aria-label already say. A sibling of the head rather than a child — the
          head is itself a button, and a button inside a button is not valid markup. */}
      {canDivert && (
        <button
          className="tool-divert"
          disabled={diverting}
          aria-label="Move this run to the background without interrupting it"
          title={
            diverting
              ? "Moving it to the background…"
              : "Move this run to the background without interrupting it"
          }
          onClick={(e) => {
            e.stopPropagation();
            setDiverting(true);
            onDivert!(tool.id);
          }}
        >
          <span className="tool-divert-icon" aria-hidden="true">
            {diverting ? "⋯" : "↗"}
          </span>
        </button>
      )}
      </div>
      {expanded && tool.exec && (
        <ExecOutput exec={tool.exec} pending={running} />
      )}
      {expanded && hasMath && <MathOutput math={tool.math!} />}
      {expanded && hasError && (
        <ErrorOutput error={tool.error!} onCollapse={() => setExpanded(false)} />
      )}
      {expanded && hasChildren && (
        <div className="tool-children">
          {childRows.map((c) => (
            <ToolRow key={c.id} tool={c} />
          ))}
        </div>
      )}
    </div>
  );
};

interface Props {
  tools: ToolActivity[];
  /** Detach a running row. Passed only for the live list: frozen rows are settled. */
  onDivert?: (id: string) => void;
}

/** Renders a list of tool invocations (live or frozen) as a compact card.
 *
 *  A sub-agent's steps are its parent's content, not siblings of the agent's own
 *  work: a delegated run can be dozens of rows, and flat they buried the turn. They
 *  are grouped under the delegating row and folded away until asked for. A child
 *  whose parent is gone from this list still gets rendered, flat, rather than lost. */
export const ToolActivityList: React.FC<Props> = ({ tools, onDivert }) => {
  if (tools.length === 0) return null;
  const ids = new Set(tools.map((t) => t.id));
  const childrenOf = new Map<string, ToolActivity[]>();
  for (const t of tools) {
    if (t.parentId && ids.has(t.parentId)) {
      childrenOf.set(t.parentId, [...(childrenOf.get(t.parentId) ?? []), t]);
    }
  }
  return (
    <div className="tool-card">
      {tools
        .filter((t) => !(t.parentId && ids.has(t.parentId)))
        .map((t) => (
          <ToolRow
            key={t.id}
            tool={t}
            childRows={childrenOf.get(t.id)}
            onDivert={onDivert}
          />
        ))}
    </div>
  );
};
