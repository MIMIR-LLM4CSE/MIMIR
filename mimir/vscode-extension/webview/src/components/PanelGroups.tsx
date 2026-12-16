import React from "react";
import type { PanelGroup, PanelGroupCall, PanelMeter, PanelTable, WatchedRun } from "../types";
import { badgeDetailRows, badgeKey, badgeLabel, kindLabel, originKind, originLabel } from "./panelGroupUtils";

interface Props {
  groups: PanelGroup[];
  open: Record<string, boolean>;
  onToggle: (key: string) => void;
  onPrompt: (text: string) => void;
  /** Stop a run by its key; offered only on a run whose server named how. */
  onCancelRun: (jobKey: string) => void;
  /** Run a call a row offers, once confirmed. */
  onCall: (call: PanelGroupCall) => void;
  depth?: number;
}

/**
 * A section's nested half: a scheduler, the kinds of machine on it, what one of them is.
 *
 * Renders whatever a server put in `groups` without knowing what it means. Open state is
 * held by the panel, keyed on the server's ids, so a fresh `panel_report` does not
 * collapse what the reader opened.
 */
export const PanelGroupList: React.FC<Props> = ({
  groups,
  open,
  onToggle,
  onPrompt,
  onCancelRun,
  onCall,
  depth = 0,
}) => (
  <>
    {groups.map((group) => {
      const isOpen = !!open[group.id];
      const bodyId = `pg-${group.id}`;
      return (
        <div className="science-group" key={group.id} style={{ ["--depth" as any]: depth }}>
          <button
            className={`science-group-row${isOpen ? " is-open" : ""}`}
            aria-expanded={isOpen}
            aria-controls={bodyId}
            onClick={() => onToggle(group.id)}
          >
            <span className="drawer-chevron" aria-hidden="true" />
            <span className="science-group-label" title={group.label}>{group.label}</span>
            {group.value && (
              <span
                className={`science-group-value${group.state ? ` is-${group.state}` : ""}`}
                title={group.value}
              >
                {group.value}
              </span>
            )}
          </button>

          {/* Outside the row's own button: a badge is a control of its own, and a
              button inside a button is not something a browser will render. */}
          {(group.badges?.length ?? 0) > 0 && (
            <div className="science-badges">
              {group.badges!.map((run) => (
                <RunBadge
                  key={run.job_key}
                  run={run}
                  open={!!open[badgeKey(run)]}
                  onToggle={() => onToggle(badgeKey(run))}
                  onCancel={onCancelRun}
                />
              ))}
            </div>
          )}

          {isOpen && (
            <div className="science-group-body" id={bodyId} role="group">
              {group.meters && group.meters.length > 0 ? (
                <PanelMeters meters={group.meters} />
              ) : group.table && group.table.rows.length > 0 && (
                <PanelTableView table={group.table} />
              )}
              {(group.lines ?? []).map((line, i) => (
                <div className="science-line" key={i}>
                  <span className="science-line-label" title={line.label}>{line.label}</span>
                  <span
                    className={`science-line-value${line.state ? ` is-${line.state}` : ""}`}
                    title={line.value}
                  >
                    {line.value}
                  </span>
                </div>
              ))}
              {group.detail && <div className="science-detail">{group.detail}</div>}
              {group.action && (
                <GroupAction
                  label={group.action.label}
                  prompt={group.action.prompt}
                  onPrompt={onPrompt}
                />
              )}
              {group.call && <GroupCall call={group.call} onCall={onCall} />}
              {group.groups && group.groups.length > 0 && (
                <PanelGroupList
                  groups={group.groups}
                  open={open}
                  onToggle={onToggle}
                  onPrompt={onPrompt}
                  onCancelRun={onCancelRun}
                  onCall={onCall}
                  depth={depth + 1}
                />
              )}
            </div>
          )}
        </div>
      );
    })}
  </>
);

/** A bar per part of a row: how full it is, and its figures beside the name. */
export const PanelMeters: React.FC<{ meters: PanelMeter[] }> = ({ meters }) => (
  <div className="science-meters">
    {meters.map((m) => {
      const share = m.total > 0 ? Math.max(0, Math.min(1, m.used / m.total)) : 0;
      return (
        <div className={`science-meter${m.state ? ` is-${m.state}` : ""}`} key={m.label}>
          <div className="science-meter-head">
            <span className="science-meter-label" title={m.label}>{m.label}</span>
            <span className="science-meter-caption" title={m.caption}>{m.caption}</span>
          </div>
          <span
            className="drawer-meter"
            role="meter"
            aria-label={`${m.label}: ${m.used} of ${m.total} busy`}
            aria-valuemin={0}
            aria-valuemax={m.total}
            aria-valuenow={m.used}
          >
            <span style={{ width: `${Math.round(share * 100)}%` }} />
          </span>
        </div>
      );
    })}
  </div>
);

/** A server's table: its header, then its rows; the first column names the row. */
export const PanelTableView: React.FC<{ table: PanelTable }> = ({ table }) => (
  <div className="science-table-wrap">
    <table className="science-table">
      <thead>
        <tr>
          {table.columns.map((column, i) => (
            <th key={i} scope="col">{column}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {table.rows.map((row, r) => (
          <tr key={r}>
            {row.map((cell, c) =>
              c === 0 ? (
                <th key={c} scope="row" title={cell}>{cell}</th>
              ) : (
                <td key={c}>{cell}</td>
              ),
            )}
          </tr>
        ))}
      </tbody>
    </table>
  </div>
);

/**
 * A run on this machine, and what it is when opened.
 *
 * The disclosure is a row inside the tree rather than a tooltip: a command is too long
 * to hover over, and a reader using the keyboard gets nothing from a hover at all.
 */
export const RunBadge: React.FC<{
  run: WatchedRun;
  open: boolean;
  onToggle: () => void;
  onCancel: (jobKey: string) => void;
}> = ({ run, open, onToggle, onCancel }) => (
  <>
    <button
      className={`science-badge is-${originKind(run)}${run.state === "running" ? " is-running" : ""}`}
      style={typeof run.percent === "number"
        ? { ["--progress" as any]: `${Math.max(0, Math.min(100, run.percent))}%` }
        : undefined}
      aria-expanded={open}
      title={`${run.kind || "run"} — ${badgeLabel(run)} — ${originLabel(run.origin)}`}
      onClick={onToggle}
    >
      {badgeLabel(run)}
    </button>
    {open && <RunDetail run={run} onCancel={onCancel} />}
  </>
);

/**
 * An opened run: what it is and how far along, the command it runs, where and whose —
 * and the way to stop it, when its server said how.
 */
const RunDetail: React.FC<{ run: WatchedRun; onCancel: (jobKey: string) => void }> = ({
  run,
  onCancel,
}) => {
  const percent = typeof run.percent === "number"
    ? Math.max(0, Math.min(100, run.percent))
    : null;
  return (
    <div className="science-run">
      <div className="science-run-head">
        <span className="science-run-kind">{kindLabel(run)}</span>
        {run.state && (
          <span className={`science-run-state is-${run.state}`}>{run.state}</span>
        )}
      </div>
      {(run.phase || percent !== null) && (
        <div className="science-run-progress">
          {percent !== null && (
            <div className="science-run-count">
              <div className="science-run-bar" aria-hidden="true">
                <span style={{ width: `${percent}%` }} />
              </div>
              <span className="science-run-percent">{Math.round(percent)}%</span>
            </div>
          )}
          {run.phase && <div className="science-run-phase">{run.phase}</div>}
        </div>
      )}
      {run.command && <code className="science-run-command">{run.command}</code>}
      {badgeDetailRows(run).map((row) => (
        <div className="science-line" key={row.label}>
          <span className="science-line-label" title={row.label}>{row.label}</span>
          <span className="science-line-value" title={row.value}>{row.value}</span>
        </div>
      ))}
      {run.cancellable && <CancelRun jobKey={run.job_key} onCancel={onCancel} />}
    </div>
  );
};

/**
 * Stopping a run, asked twice: what it had not written yet is lost. Once sent it stays
 * "Stopping…" until the run leaves the panel, which is the watcher seeing it end.
 */
const CancelRun: React.FC<{ jobKey: string; onCancel: (jobKey: string) => void }> = ({
  jobKey,
  onCancel,
}) => {
  const [step, setStep] = React.useState<"idle" | "asking" | "sent">("idle");
  if (step === "sent") {
    return <div className="science-run-actions"><span className="science-detail">Stopping…</span></div>;
  }
  if (step === "idle") {
    return (
      <div className="science-run-actions">
        <button className="science-group-action is-danger" onClick={() => setStep("asking")}>
          Cancel
        </button>
      </div>
    );
  }
  return (
    <div className="science-group-confirm">
      <div className="science-detail">
        Stop this run? Whatever it has not written yet is lost. MIMIR is told when it ends.
      </div>
      <div className="science-group-confirm-row">
        <button
          className="science-group-action is-danger"
          onClick={() => {
            setStep("sent");
            onCancel(jobKey);
          }}
        >
          Stop it
        </button>
        <button className="science-group-action" onClick={() => setStep("idle")}>
          Keep running
        </button>
      </div>
    </div>
  );
};

/**
 * What the panel offers when an answer is missing: the request that would get it. The
 * click sends the server's sentence to the conversation, so the tool still asks for
 * approval; the confirmation is here because a submission is a decision.
 */
const GroupAction: React.FC<{
  label: string;
  prompt: string;
  onPrompt: (text: string) => void;
}> = ({ label, prompt, onPrompt }) => {
  const [asking, setAsking] = React.useState(false);
  if (!asking) {
    return (
      <button className="science-group-action" onClick={() => setAsking(true)}>
        {label}
      </button>
    );
  }
  return (
    <div className="science-group-confirm">
      <div className="science-detail">{prompt}</div>
      <div className="science-group-confirm-row">
        <button
          className="science-group-action"
          onClick={() => {
            setAsking(false);
            onPrompt(prompt);
          }}
        >
          Ask for it
        </button>
        <button className="science-group-action" onClick={() => setAsking(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
};

/**
 * A call the server offers on its row, run as is once confirmed: it acts without the
 * model (forgetting a cluster, say), so the confirmation says what it will do.
 */
const GroupCall: React.FC<{
  call: PanelGroupCall;
  onCall: (call: PanelGroupCall) => void;
}> = ({ call, onCall }) => {
  const [asking, setAsking] = React.useState(false);
  if (!asking) {
    return (
      <div className="science-run-actions">
        <button className="science-group-action is-danger" onClick={() => setAsking(true)}>
          {call.label}
        </button>
      </div>
    );
  }
  return (
    <div className="science-group-confirm">
      <div className="science-detail">{call.confirm}</div>
      <div className="science-group-confirm-row">
        <button
          className="science-group-action is-danger"
          onClick={() => {
            setAsking(false);
            onCall(call);
          }}
        >
          {call.label}
        </button>
        <button className="science-group-action" onClick={() => setAsking(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
};
