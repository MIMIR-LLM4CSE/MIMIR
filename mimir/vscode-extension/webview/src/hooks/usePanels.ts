// The drawers beside the chat: the sub-agents of the session and the scientific-
// computing sections. Both read files other processes write, so the panel asks for
// them rather than being pushed to — on opening, at the end of a turn, and while
// anything is still working.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ClientMessage, PanelGroupCall, PanelSection, SubAgent, SubAgentLevel, WatchedRun } from "../types";
import type { ServerHandlers } from "../state/serverMessages";
import { vscodePostMessage } from "./useWebSocket";
import { readStoredRecord, storeRecord } from "../components/panelGroupUtils";
import { DRAWN_ELSEWHERE, orderSections, placeRuns, readsFor, stateSections } from "../views";

/** Where the reader's pins (`PanelChoice`) are kept between reloads. */
const CHOICES_KEY = "mimir.panelChoices";

/** How often the cards are re-read while a turn runs or a sub-agent works. */
const SUBAGENT_POLL_MS = 2000;

interface Activity {
  /** A turn of the conversation on screen is running. */
  busy: boolean;
  /** Bumped on every `ready`: the agent behind the drawer may just have come up. */
  readyCount: number;
  agentReady: boolean;
}

export function usePanels(send: (msg: ClientMessage) => void,
                          { busy, readyCount, agentReady }: Activity) {
  // Work this session sent out, kept apart from the conversations to come back to.
  const [subAgents, setSubAgents] = useState<SubAgent[]>([]);
  const [openedSubAgent, setOpenedSubAgent] = useState<SubAgent | null>(null);
  const [runningSubAgents, setRunningSubAgents] = useState(0);
  const [subAgentLevel, setSubAgentLevel] = useState<SubAgentLevel>("explore");
  const [panelSections, setPanelSections] = useState<PanelSection[]>([]);
  // The runs no machine row claimed: shown on their own rather than not at all.
  const [panelRuns, setPanelRuns] = useState<WatchedRun[]>([]);
  // A ⟳ in flight, so the button can say so: a re-read of the clusters takes seconds.
  const [panelPending, setPanelPending] = useState(false);
  // Whether the last report came from a conversation that has an agent: before one is
  // built there are no servers to fill the sections, and the drawer says so.
  const [panelAgentReady, setPanelAgentReady] = useState(false);
  const [showSciencePanel, setShowSciencePanel] = useState(false);
  const [showSubAgentsPanel, setShowSubAgentsPanel] = useState(false);

  const refreshSubAgents = useCallback(() => send({ type: "list_subagents" }), [send]);
  // The server answers with a fresh report; the watcher wakes the conversation.
  const cancelRun = useCallback(
    (jobKey: string) => send({ type: "cancel_run", job_key: jobKey }),
    [send],
  );
  // A row's own button; the server answers with a fresh report.
  const callPanel = useCallback(
    (call: PanelGroupCall) => send({ type: "panel_call", tool: call.tool, args: call.args }),
    [send],
  );
  // What the reader pinned each section to (which bench), sent with every ask and kept
  // across reloads. A ref, so the asks keep their identity: the drawer's timers are
  // keyed on them.
  const panelChoices = useRef<Record<string, string>>(readStoredRecord<string>(CHOICES_KEY));
  // One call fills the whole drawer from the servers' caches. `build`: before the
  // first query there is no agent holding the servers; a no-op once one is up.
  const refreshPanel = useCallback(
    () => send({ type: "list_panel", build: true, reads: readsFor(panelChoices.current),
                 skip: DRAWN_ELSEWHERE }),
    [send],
  );
  // The ⟳ alone reads past every cache, at the price of an ssh to each cluster.
  const reloadPanel = useCallback(() => {
    setPanelPending(true);
    send({ type: "list_panel", build: true, refresh: true, reads: readsFor(panelChoices.current),
           skip: DRAWN_ELSEWHERE });
  }, [send]);
  // A pick is shown at once: the server answers with the section it names.
  const choosePanel = useCallback((section: string, value: string) => {
    const { [section]: _, ...rest } = panelChoices.current;
    panelChoices.current = value ? { ...rest, [section]: value } : rest;
    storeRecord(CHOICES_KEY, panelChoices.current);
    setPanelPending(true);
    refreshPanel();
  }, [refreshPanel]);
  // A view a section offers ("code_map"): asked of the server, drawn in an editor tab
  // by the extension once the answer comes back, on the component asked for if any.
  const mapFocus = useRef<string | undefined>(undefined);
  const openView = useCallback((view: string, focus?: string) => {
    if (view !== "code_map") return;
    mapFocus.current = focus;
    // The tab opens at once and says it is mapping: a first map can take a while.
    vscodePostMessage({ type: "open_code_map" });
    send({ type: "code_map" });
  }, [send]);
  // Opening another card clears the one on screen; re-reading the same one keeps it
  // until the answer lands, so a live card never empties and the list never jumps.
  const openSubAgent = useCallback((id: string) => {
    setOpenedSubAgent((prev) => (prev?.id === id ? prev : null));
    send({ type: "read_subagent", id });
  }, [send]);
  const changeSubAgentLevel = useCallback((level: SubAgentLevel) => {
    setSubAgentLevel(level);
    send({ type: "command", text: `/subagents ${level}` });
  }, [send]);

  // A turn that delegated left new cards on disk. The cards are read whether the
  // drawer is open or not (the button shows their count); the whole report only for a
  // drawer somebody is looking at.
  const wasBusyRef = useRef(false);
  useEffect(() => {
    const wasBusy = wasBusyRef.current;
    wasBusyRef.current = busy;
    if (busy || !wasBusy) return;
    refreshSubAgents();
    if (showSciencePanel) refreshPanel();
  }, [busy, refreshSubAgents, showSciencePanel, refreshPanel]);

  // The agent came up after the drawer was opened: its first ask found no servers.
  useEffect(() => {
    if (readyCount > 0 && showSciencePanel) {
      if (agentReady && !panelAgentReady) setPanelPending(true);
      refreshPanel();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyCount, showSciencePanel, refreshPanel]);

  // While a turn runs or a sub-agent works, keep asking. The interface polls, never
  // the model: the agent is woken when a run lands.
  const pollCards = showSciencePanel ? refreshPanel : refreshSubAgents;
  useEffect(() => {
    if (!busy && runningSubAgents === 0) return;
    const timer = setInterval(pollCards, SUBAGENT_POLL_MS);
    return () => clearInterval(timer);
  }, [busy, runningSubAgents, pollCards]);

  // What a server said changed: an open map tab reads its states again, and an open
  // drawer the ones it draws. A ref, so the handlers below keep their identity.
  const onStateChanged = useRef<(names: string[]) => void>(() => undefined);
  onStateChanged.current = (names) => {
    if (names.some((n) => DRAWN_ELSEWHERE.includes(n))) vscodePostMessage({ type: "code_map_stale" });
    if (showSciencePanel && names.some((n) => !DRAWN_ELSEWHERE.includes(n))) refreshPanel();
  };

  const on: ServerHandlers = useMemo(() => ({
    subagents_list: (msg) => {
      setSubAgents(msg.subagents ?? []);
      setRunningSubAgents(msg.running ?? 0);
    },
    subagent_level: (msg) => setSubAgentLevel(msg.level),
    panel_report: (msg) => {
      setPanelPending(false);
      setPanelAgentReady(msg.agent_ready !== false);
      setSubAgentLevel(msg.subagent_level);
      setSubAgents(msg.subagents ?? []);
      setRunningSubAgents(msg.running ?? 0);
      // Before the agent is up an empty report keeps what is on screen; the drawer
      // asks again on `ready`.
      // The states are drawn here (`views/`), and the runs go on the machines they run on.
      const { sections, unplaced } = placeRuns(
        orderSections(stateSections(msg.state ?? [])), msg.runs ?? []);
      if (msg.agent_ready !== false || sections.length > 0) {
        setPanelSections(sections);
        setPanelRuns(unplaced);
      }
    },
    subagent: (msg) => setOpenedSubAgent(msg.subagent ?? null),
    state_changed: (msg) => onStateChanged.current(msg.names ?? []),
    code_map: (msg) => {
      if (msg.map) vscodePostMessage({ type: "show_code_map", map: msg.map, session: msg.session,
                                       focus: mapFocus.current });
      // No map (no agent yet, no server that maps, a tree that is gone): an open tab
      // waiting on ⟳ is told.
      else vscodePostMessage({ type: "code_map_unavailable", ...(msg.unmapped ? { unmapped: msg.unmapped } : {}) });
      mapFocus.current = undefined;
    },
  }), []);

  return {
    subAgents, openedSubAgent, runningSubAgents, subAgentLevel, panelSections, panelRuns,
    cancelRun, callPanel, choosePanel,
    panelPending, panelAgentReady, showSciencePanel, showSubAgentsPanel,
    setShowSciencePanel, setShowSubAgentsPanel, setOpenedSubAgent,
    refreshSubAgents, refreshPanel, reloadPanel, openSubAgent, changeSubAgentLevel, openView,
    on,
  };
}
