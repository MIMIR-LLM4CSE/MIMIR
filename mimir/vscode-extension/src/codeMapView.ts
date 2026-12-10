/**
 * The code map: one editor tab drawing the workspace's architecture, from the map the
 * server answers (`shared.code_map`). The page is its own bundle (`dist/codemap.js`); it
 * asks for the map once loaded, opens files at a line through the host, and asks the
 * server again on its ⟳, for another bench's steps (or every bench's), or for another
 * tree where benches live.
 */
import * as vscode from "vscode";
import * as fs from "fs";
import { openFile } from "./editors";
import { getNonce } from "./webviewHtml";

/** The tab, while it is open. */
let mapPanel: vscode.WebviewPanel | undefined;

/** Set while the tab's own refresh is on its way: its answer does not reveal the tab. */
let quiet = false;

/** The last answer, for a page that loads after it arrived. */
let last: { map: unknown; session?: unknown; focus?: string } = { map: undefined };

/** What the tab can ask of the host. */
type TabMessage =
  | { type: "ready" }
  | { type: "refresh"; bench?: string; combined?: boolean; benches?: string[]; root?: string }
  | { type: "open_file"; file: string; rel?: string; line?: number }
  | { type: "prompt"; prompt: string; args?: Record<string, unknown> }
  | { type: "reveal_in_chat"; token: string; session?: string }
  | { type: "file_search"; query: string };

/** Whose steps the tab asks for: a bench's, those ticked together, or every bench's; the
 *  active session's without. In another tree than the workspace's, its *root*. */
export interface StepsPick { bench?: string; combined?: boolean; benches?: string[]; root?: string }

/** What the tab can ask of the chat: the map again, a request put to the agent, or the
 *  workspace's files the chat's "@" lists. */
export interface MapActions {
  refresh: (pick: StepsPick) => void;
  /** Ask the agent what a state offered: the prompt's name, with the reader's args. */
  prompt: (name: string, args: Record<string, unknown>) => void;
  /** Show, in the chat, the conversation of a request and the agent's answer to it. */
  reveal: (token: string, session?: string) => void;
  files: (query: string) => Promise<string[]>;
}

/** Open the tab at once, saying it is mapping the code, while the server answers: the
 *  first map of a session can take a while (servers cold, snapshots read back). */
export function openCodeMap(extensionUri: vscode.Uri, actions: MapActions): void {
  if (mapPanel) {
    mapPanel.reveal(undefined, false);
    void mapPanel.webview.postMessage({ type: "mapping" });
    return;
  }
  // A tab opened before its answer must not draw a previous one meanwhile.
  last = { map: undefined };
  createPanel(extensionUri, actions);
}

/** Show *map* (and the session's steps) in the tab, opening it if needed, on the
 *  component *focus* when given; *actions* ask the server again or put a request to the agent. */
export function showCodeMap(map: unknown, session: unknown, focus: string | undefined,
                            extensionUri: vscode.Uri, actions: MapActions): void {
  last = { map, session, focus };
  const store = (session as { store?: unknown } | undefined)?.store;
  watchDrawn(typeof store === "string" ? store : "");
  if (!mapPanel) createPanel(extensionUri, actions);
  else {
    if (!quiet) mapPanel.reveal(undefined, false);
    quiet = false;
    void mapPanel.webview.postMessage({ type: "map", ...last });
  }
}

/** The tab, its page and what it asks of the host. */
function createPanel(extensionUri: vscode.Uri, actions: MapActions): void {
  mapPanel = vscode.window.createWebviewPanel(
    "mimir.codeMap",
    "Code map",
    { viewColumn: vscode.ViewColumn.Active, preserveFocus: false },
    { enableScripts: true, retainContextWhenHidden: true,
      localResourceRoots: [vscode.Uri.joinPath(extensionUri, "dist")] }
  );
  mapPanel.webview.html = pageHtml(mapPanel.webview, extensionUri);
  mapPanel.webview.onDidReceiveMessage((m: TabMessage) => {
    // A tab that loads before its answer says it is mapping; one that loads after draws it.
    if (m?.type === "ready") void mapPanel?.webview.postMessage(last.map ? { type: "map", ...last } : { type: "mapping" });
    else if (m?.type === "refresh") {
      // The answer to the tab's own question updates it where it is: the tab asks again
      // on its own while a request is at work, and must not take the focus each time.
      quiet = true;
      actions.refresh({
        ...(typeof m.root === "string" && m.root ? { root: m.root } : {}),
        ...(typeof m.bench === "string" && m.bench ? { bench: m.bench } : {}),
        ...(m.combined === true ? { combined: true } : {}),
        ...(Array.isArray(m.benches) && m.benches.length > 1 && m.benches.every((p) => typeof p === "string")
          ? { benches: m.benches } : {}),
      });
    }
    else if (m?.type === "prompt" && typeof m.prompt === "string") {
      actions.prompt(m.prompt, m.args && typeof m.args === "object" ? m.args : {});
    }
    else if (m?.type === "reveal_in_chat" && typeof m.token === "string") {
      actions.reveal(m.token, typeof m.session === "string" && m.session ? m.session : undefined);
    }
    else if (m?.type === "file_search" && typeof m.query === "string") {
      const { query } = m;
      void actions.files(query).then((files) => mapPanel?.webview.postMessage({ type: "file_results", query, files }));
    }
    else if (m?.type === "open_file" && typeof m.file === "string") {
      // The server's absolute path when it exists on this machine, else the path
      // relative to the map's root, resolved against the open folder.
      const file = fs.existsSync(m.file) || !m.rel ? m.file : m.rel;
      openFile({ type: "open_file", file, line: m.line });
    }
  });
  mapPanel.onDidDispose(() => { mapPanel = undefined; watchDrawn(""); });
}

/** Tell an open tab that the server had no map to give, so a ⟳ it waits on says so
 *  instead of turning for ever; *unmapped*, the other tree it asked for that could not be mapped. */
export function codeMapUnavailable(reason?: string, unmapped?: string): void {
  quiet = false;
  void mapPanel?.webview.postMessage({ type: "unavailable", ...(reason ? { reason } : {}),
                                       ...(unmapped ? { unmapped } : {}) });
}

/** Tell an open tab that what it draws may have moved; it asks for the map again itself,
 *  with its own pick of bench. Nothing when no tab is open. */
export function codeMapStale(): void {
  void mapPanel?.webview.postMessage({ type: "stale" });
}

/** What the bench and lab servers write in their store when a trial settles, a profile
 *  lands, a request is recorded or a merge moves, whichever session did it: a sub-agent's
 *  says nothing to this window, so the tab watches the files themselves. */
export const STORE_FILES = "{*/campaigns/*/ledger.jsonl,*/lab/requests.json,*/lab/merge.json,*/lab/profiles/*/*/profile.json}";

/** The store the tab draws (outside the workspace, under MIMIR's state), while it draws it. */
let drawn: { store: string; watcher: vscode.Disposable } | undefined;

function watchDrawn(store: string): void {
  if (drawn?.store === store) return;
  drawn?.watcher.dispose();
  drawn = undefined;
  if (!store) return;
  const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(store), STORE_FILES));
  watcher.onDidCreate(codeMapStale);
  watcher.onDidChange(codeMapStale);
  drawn = { store, watcher };
}

function pageHtml(webview: vscode.Webview, extensionUri: vscode.Uri): string {
  const script = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "dist", "codemap.js"));
  const nonce = getNonce();
  return /* html */ `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta http-equiv="Content-Security-Policy"
    content="default-src 'none'; script-src 'nonce-${nonce}'; style-src ${webview.cspSource} 'unsafe-inline';">
  <title>Code map</title>
</head>
<body>
  <div id="root"></div>
  <script nonce="${nonce}" src="${script}"></script>
</body>
</html>`;
}
