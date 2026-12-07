/** The socket to the MIMIR server: connecting with retries, and what is sent before it opens. */
import * as vscode from "vscode";
import WebSocket = require("ws");
import { showToast } from "./notifications";
import { MAX_FRAME_BYTES } from "./shared/limits";

export interface ConnectionHooks {
  /** A message for the webview. */
  post(message: Record<string, unknown>): void;
  /** Every frame the server sends, after it is forwarded to the webview. */
  onServerText(text: string): void;
  /** True while a server this window spawned may still be coming up. */
  serverStarting(): boolean;
}

export class ServerConnection {
  private ws: WebSocket | undefined;
  private pending: string[] = [];
  /**
   * Bumped by every new connect attempt. A retry chain carries the generation it was
   * born with, so the one a superseded attempt left running goes inert instead of
   * reclaiming the socket and then reporting the connection closed.
   */
  private gen = 0;
  /**
   * Address of the server this window talks to, learned from the registry the server
   * publishes (it binds an OS-assigned port, so each window gets its own) or copied
   * from the `mimir.wsUrl` override. Every reconnect goes through this.
   */
  private url: string | undefined;
  /** What the server at `url` asks of a connection; every reconnect presents it. */
  private token: string | undefined;
  /**
   * Log channel of an attach (to `mimir.wsUrl`, or to a server the workspace already
   * had), or undefined when this window spawned the server. Kept so a failed attach can
   * name the setting responsible.
   */
  attachLog: vscode.OutputChannel | undefined;
  /** The replies `ask` awaits: each listener sees every frame and keeps the one it waits for. */
  private readonly waiting = new Set<(frame: Record<string, unknown>) => void>();

  constructor(private readonly hooks: ConnectionHooks) {}

  /** A socket exists, open or still connecting. */
  get active(): boolean {
    return this.ws !== undefined;
  }

  /** Whether an open socket reaches the server at *url* (its host and port). */
  dials(url: string): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN || !this.url) return false;
    try {
      const mine = new URL(this.url), theirs = new URL(url);
      return mine.hostname === theirs.hostname && mine.port === theirs.port;
    } catch {
      return false;
    }
  }

  /**
   * Send *message* and resolve with the first frame whose type is one of *answers*;
   * undefined when no socket is open, or nothing answers within *timeoutMs*.
   */
  ask(message: Record<string, unknown>, answers: readonly string[],
      timeoutMs = 5000): Promise<Record<string, unknown> | undefined> {
    const ws = this.ws;
    if (ws?.readyState !== WebSocket.OPEN) return Promise.resolve(undefined);
    return new Promise((resolve) => {
      const done = (frame: Record<string, unknown> | undefined) => {
        clearTimeout(timer);
        this.waiting.delete(listen);
        resolve(frame);
      };
      const listen = (frame: Record<string, unknown>) => {
        if (answers.includes(String(frame.type))) done(frame);
      };
      const timer = setTimeout(() => done(undefined), timeoutMs);
      this.waiting.add(listen);
      ws.send(JSON.stringify(message));
    });
  }

  /** Connect to *url* with its *token*, superseding any attempt still retrying. */
  connect(url: string, token?: string): void {
    this.url = url;
    this.token = token;
    this.attempt(url, 0);
  }

  /**
   * Replace a live socket with a fresh one to the same address, so the server greets
   * a newly mounted webview with `ready`. The old socket's close drives nothing.
   */
  reopen(): void {
    const live = this.ws;
    if (!live || !this.url) return;
    this.ws = undefined;
    live.close();
    this.attempt(this.url, 0);
  }

  /** Send *payload* now, or once the socket opens. */
  send(payload: string): void {
    // Dropping the one message costs that message; sending it costs the connection,
    // and a transcript resent on reconnect would cost the next one too.
    if (Buffer.byteLength(payload, "utf8") > MAX_FRAME_BYTES) {
      showToast("warn", "MIMIR: a message to the server was too large to send and was dropped.");
      return;
    }
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(payload);
    } else {
      this.pending.push(payload);
    }
  }

  /** Close the socket. */
  close(): void {
    this.ws?.close();
    this.ws = undefined;
  }

  /**
   * Close the socket and stop its retry chain: the process it belongs to is being
   * released, and a chain outliving it would hunt a port nobody serves.
   */
  retire(): void {
    this.gen++;
    this.close();
  }

  /** Hand a frame to whoever waits for a reply. */
  private answer(text: string): void {
    let frame: unknown;
    try {
      frame = JSON.parse(text);
    } catch {
      return;
    }
    if (!frame || typeof frame !== "object") return;
    for (const listen of [...this.waiting]) listen(frame as Record<string, unknown>);
  }

  /** Open the socket, retrying while the server is still coming up. */
  private attempt(url: string, retryCount: number, gen?: number): void {
    const maxRetries = 40; // retry for up to ~40 seconds while server starts
    const myGen = gen ?? ++this.gen;
    if (myGen !== this.gen) return; // superseded while this retry waited

    const headers = this.token ? { Authorization: `Bearer ${this.token}` } : {};
    const ws = new WebSocket(url, { headers });
    this.ws = ws;
    let refused = false;

    ws.on("open", () => {
      if (myGen !== this.gen) {
        ws.close();
        return;
      }
      // Flush any messages queued before the connection was ready
      for (const m of this.pending) {
        ws.send(m);
      }
      this.pending = [];
    });

    ws.on("message", (data: WebSocket.RawData) => {
      if (myGen !== this.gen) return;
      const text = data.toString();
      this.hooks.post({ type: "ws", payload: text });
      this.hooks.onServerText(text);
      if (this.waiting.size) this.answer(text);
    });

    ws.on("close", () => {
      // A socket replaced on purpose (`reopen`) must not drive the retry/teardown of
      // the one that took its place.
      if (myGen !== this.gen || this.ws !== ws) return;
      if (refused) {
        const message =
          `MIMIR: the server at ${url} refused this window's token. For a server you run ` +
          `yourself, set "mimir.wsToken" to its MIMIR_WS_TOKEN.`;
        this.attachLog?.appendLine(message);
        void showToast("error", message);
        this.hooks.post({ type: "ws_closed" });
      } else if (retryCount < maxRetries && this.hooks.serverStarting()) {
        // Server still starting up — retry after 2 seconds
        setTimeout(() => this.attempt(url, retryCount + 1, myGen), 2000);
      } else {
        // In attach mode there is no server log to consult, so the reason the
        // connection never came up would otherwise go unrecorded entirely.
        this.attachLog?.appendLine(
          `Nothing answered at ${url}. That address comes from the "mimir.wsUrl" ` +
          `setting; clear it (check the workspace's .vscode/settings.json) to have ` +
          `MIMIR start its own server instead.`
        );
        // No auto-reconnect: the user connects again.
        this.hooks.post({ type: "ws_closed" });
      }
    });

    ws.on("error", (err: Error) => {
      if (myGen !== this.gen) return;
      refused = err.message.includes("401");
      // close fires right after error and handles reconnect/teardown; this is the
      // distinct signal the webview shows an error state on.
      this.hooks.post({ type: "ws_error" });
    });
  }
}
