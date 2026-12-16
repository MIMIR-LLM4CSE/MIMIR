/**
 * The MIMIR server this window is responsible for: a child it spawned, or the pid of one
 * it attached to, and whether it has detached (then it is not this window's to end).
 */
import * as vscode from "vscode";
import * as cp from "child_process";
import * as fs from "fs";
import * as path from "path";
import { describeDiskFull, diagnoseDiskFull } from "./diskFull";
import { serverChannel } from "./serverChannel";
import type { ServerConnection } from "./connection";
import { findLiveServer, logPath, stateDir, waitForServer, type ServerEntry } from "./serverRegistry";
import { configuredServerEnv, mimirServerEnv, noProxyFor, resolvePython, settingsEnv } from "./serverEnv";
import { API_KEY_ENV } from "./shared/apiKey";
import { workspaceRoot } from "./workspace";
import { showToast } from "./notifications";

/** What a connect asks the server to run on. */
export interface SpawnRequest {
  model: string;
  backend: string;
  baseUrl: string;
  /** The endpoint's key, "" for none. Reaches the server through its environment only,
   *  never its command line. */
  apiKey: string;
  /** Variables that sign a hosted backend in (Copilot's token): environment only, likewise. */
  authEnv?: Record<string, string>;
  /** A startup connect: the log channel is not brought to the front. */
  silent: boolean;
}

/** How a spawn ended: listening at *url*, given up on, or replaced while it started. */
export type SpawnOutcome =
  | { kind: "listening"; url: string; token?: string }
  | { kind: "gave_up" }
  | { kind: "superseded" };

/**
 * The arguments that start a server on *workspace*. It runs from the extension's directory:
 * `python -m` puts the current directory first on `sys.path`, where a project's `argparse.py`
 * would run. `--cwd` moves the server to the workspace, away from `sys.path`.
 *
 * Spawned without a shell: the model name comes from the endpoint's own answer, which
 * whoever listens on its port writes, and an argv element is never read as a command.
 */
export const serverArgs = (workspace: string, args: string[]): string[] =>
  ["-m", "mimir.client.ui.ws.server.main", "--cwd", workspace, ...args];

/** The flags naming the backend a connect asked for, and its endpoint. */
const backendArgs = (backend: string, baseUrl: string): string[] =>
  backend === "vllm" ? ["--backend", "vllm", "--vllm-base-url", baseUrl]
  : backend === "ray" ? ["--backend", "ray", "--ray-base-url", baseUrl]
  : backend === "ollama" ? ["--backend", "ollama", "--ollama-base-url", baseUrl]
  : backend === "anthropic" ? ["--backend", "anthropic"]
  : backend === "copilot" ? ["--backend", "copilot"]
  : [];

/** Backends reached over the internet, where the no-proxy list for an on-prem address has no place. */
const HOSTED_BACKENDS: readonly string[] = ["anthropic", "copilot"];

/** What the server answers a `shutdown` with. */
const SHUTDOWN_ANSWERS = ["shutting_down", "shutdown_refused"] as const;

/** *argv* as it reads in the output channel. */
const shown = (argv: string[]): string => argv.map((a) => (/^[\w@%+=:,./-]+$/.test(a) ? a : JSON.stringify(a))).join(" ");

export class LocalServer {
  private child: cp.ChildProcess | undefined;
  /**
   * Set once the server reports it has detached. From then on it is not ours to end: it
   * re-pointed its output away from us and left our process group precisely so that
   * closing this window leaves it working.
   */
  private detached = false;
  /**
   * The pid of a server this window attached to rather than started (from this
   * workspace's registry entry), so leaving the window can end it. A server reached
   * through `mimir.wsUrl` is the user's own, and never recorded here.
   */
  private attachedPid: number | undefined;
  /** Stops the timer mirroring the server's log file into its output channel. */
  private logTail: vscode.Disposable | undefined;

  constructor(private readonly extensionRoot: string) {}

  /** A child this window spawned is still alive. */
  get childRunning(): boolean {
    return this.child !== undefined && !this.child.killed;
  }

  /** The server said it detached (or took that back). */
  noteDetached(detached: boolean): void {
    this.detached = detached;
  }

  /** This window is now responsible for the server at *pid*, which it did not spawn. */
  adopt(pid: number): void {
    this.attachedPid = pid;
  }

  /**
   * End the server this window is responsible for. SIGTERM, so the server's own handler
   * reaps the MCP servers. A detached server is exempt: it was kept going on purpose.
   */
  endUnlessKeptRunning(): void {
    if (!this.detached) {
      if (this.child && !this.child.killed) {
        this.child.kill();
      } else if (this.attachedPid !== undefined) {
        try {
          process.kill(this.attachedPid, "SIGTERM");
        } catch {
          // Already gone, or not ours to signal. Either way there is nothing to end,
          // and a window closing must not fail over it.
        }
      }
    }
    this.child = undefined;
    this.attachedPid = undefined;
  }

  /** Stop mirroring the log, and end the server unless it is kept running. */
  release(): void {
    this.logTail?.dispose();
    this.logTail = undefined;
    this.endUnlessKeptRunning();
  }

  /**
   * Spawn a server for this workspace and wait for the address it publishes.
   *
   * *onExit* runs when the child exits while still the current one.
   */
  async spawn(req: SpawnRequest, onExit: () => void): Promise<SpawnOutcome> {
    const pythonPath = resolvePython(this.extensionRoot);
    const cwd = workspaceRoot();

    const outputChannel = serverChannel();
    // A connect the user clicked shows its log; one we started at VS Code launch
    // stays out of the way (the channel is still there to open by hand).
    if (!req.silent) outputChannel.show();

    const { backend, baseUrl } = req;
    // An HTTP proxy silently swallows requests to an on-prem endpoint, so
    // ws_server would hang on model resolution before ever binding its port.
    const noProxyEnv = HOSTED_BACKENDS.includes(backend) ? {} : noProxyFor(baseUrl);
    // The backend's key variable is set only when the connect carries a key; otherwise
    // whatever is exported is inherited, so a key set in the shell needs no retyping.
    const keyName = API_KEY_ENV[backend];
    const keyEnv = keyName && req.apiKey ? { [keyName]: req.apiKey } : {};
    // Our own child supersedes any attached pid.
    this.attachedPid = undefined;
    // Anchor the agent's per-workspace state dir (.mimir) and the file-server root to
    // the opened workspace, regardless of the process cwd. The base env is
    // mimirServerEnv(): the user's PYTHONHOME/PYTHONPATH never reach the server's
    // interpreter (see there).
    const env = {
      ...mimirServerEnv(), MCP_FILES_ROOT: cwd, ...noProxyEnv, ...settingsEnv(),
      ...keyEnv, ...(req.authEnv ?? {}),
    };

    // The log sits in the state dir the server's own environment resolves. Made here:
    // a directory that cannot be created leaves no log to say why, so it is said here.
    const serverLog = logPath(cwd, new Date().toISOString().replace(/[:.]/g, "-"), env);
    let logFd: number;
    try {
      fs.mkdirSync(path.dirname(serverLog), { recursive: true, mode: 0o700 });
      logFd = fs.openSync(serverLog, "a", 0o600);
    } catch (err) {
      const message =
        `MIMIR cannot create its state directory ${path.dirname(serverLog)} ` +
        `(${(err as Error).message}). Make it writable by this user, or point ` +
        "the setting mimir.workspace.stateHome at a directory you own.";
      outputChannel.appendLine(message);
      void showToast("error", message);
      return { kind: "gave_up" };
    }
    // `--port 0`: the OS picks a free port, which the server publishes. Output goes to a
    // file: a pipe held by this host would SIGPIPE a server meant to outlive the window.
    const args = serverArgs(cwd, [
      "--port", "0", ...(req.model ? ["--model", req.model] : []), ...backendArgs(backend, baseUrl)]);
    // The command only: the API key and Copilot's token go through the environment, so they
    // never land in the output channel.
    outputChannel.appendLine(`Starting server: ${shown([pythonPath, ...args])}`);

    const spawned = cp.spawn(pythonPath, args, {
      cwd: this.extensionRoot,
      env,
      // Its own process session, from birth. Nothing about this window's teardown can
      // then reach it implicitly — not a process-group signal, not a SIGHUP, not the
      // editor tidying up its tree — so the only thing that ends it is the explicit
      // SIGTERM of `endUnlessKeptRunning`, skipped once it has detached. Arranging this
      // after the fact, by having the server leave the group itself, depends on it
      // not already being a group leader, and a detachment that quietly does not hold
      // is worse than none.
      detached: true,
      stdio: ["ignore", logFd, logFd],
    });
    // The child holds its own copy of the descriptor.
    fs.closeSync(logFd);
    this.child = spawned;
    // So this window's exit is not waited on by Node for a process it no longer owns.
    spawned.unref();

    outputChannel.appendLine(`Output: ${serverLog}`);
    this.tailLog(outputChannel, serverLog);

    let listening = false;
    spawned.on("error", (err) => {
      if (this.child !== spawned) return;
      outputChannel.appendLine(`\nCould not start ${pythonPath}: ${err.message}`);
      this.child = undefined;
      onExit();
    });
    spawned.on("exit", (code) => {
      if (this.child !== spawned) return;
      outputChannel.appendLine(`\nServer exited (code ${code}) — see ${serverLog}`);
      // A full disk is named outright: its log is usually empty, and nothing else says why.
      // Where the server writes is the user's choice, so each place is tried: its log,
      // its state dir as its own environment sets it, and the workspace.
      const full = !listening && code !== 0
        ? diagnoseDiskFull(serverLog, [stateDir(cwd, env), cwd])
        : undefined;
      if (full) {
        const message = describeDiskFull(full);
        outputChannel.appendLine(message);
        void showToast("error", message);
      }
      this.child = undefined;
      onExit();
    });

    // The address is not knowable in advance (the OS assigns the port) and there is no
    // pipe to read it from, so it is taken from the registry the server publishes once
    // its socket is bound. Everything before that — MCP handshakes, model resolution —
    // can take a while on a cold start.
    const entry = await waitForServer(cwd, spawned.pid, env);
    listening = entry !== undefined;
    if (this.child !== spawned && entry === undefined) return { kind: "superseded" };
    if (!entry) {
      outputChannel.appendLine(
        "\nServer did not publish a listening address within 120s — giving up. " +
        `Check the endpoint above is reachable, then connect again. Its log: ${serverLog}`
      );
      return { kind: "gave_up" };
    }
    if (entry.pid !== this.child?.pid) {
      // Ours stood down: this workspace already had a server, and starting a second
      // would have both write the same session journal. We are responsible for the one
      // that won, so its pid takes the place of the child we no longer have.
      outputChannel.appendLine(
        `\nThis workspace already had a server (pid ${entry.pid}); attached to it.`);
      this.child = undefined;
      this.attachedPid = entry.pid;
    }
    return { kind: "listening", url: entry.url, token: entry.token };
  }

  /**
   * The `mimir.startServer` command: a server on the fixed port 8765, to point
   * `mimir.wsUrl` at (an OS-assigned port could not be written down in a setting). If
   * 8765 is taken, the bind error shows up in the output channel.
   */
  startOnFixedPort(context: vscode.ExtensionContext): void {
    const pythonPath = resolvePython(this.extensionRoot);

    if (this.childRunning) {
      showToast("info", "MIMIR WS server is already running.");
      return;
    }

    const outputChannel = serverChannel();
    outputChannel.show();

    const cwd = workspaceRoot();
    const args = serverArgs(cwd, ["--port", "8765"]);

    // A child of our own from here on: whatever pid we were attached to before is not
    // the server this window is responsible for any more.
    this.attachedPid = undefined;
    const child = cp.spawn(pythonPath, args, {
      cwd: this.extensionRoot,
      // Anchor the agent's per-workspace state dir (.mimir) and the file-server
      // root to the opened workspace, regardless of the process cwd. Same
      // python-env isolation and settings as the connect path (see mimirServerEnv).
      env: { ...mimirServerEnv(), MCP_FILES_ROOT: cwd, ...settingsEnv() },
      stdio: ["ignore", "pipe", "pipe"],
    });
    this.child = child;

    child.stdout?.on("data", (d: Buffer) => outputChannel.append(d.toString()));
    child.stderr?.on("data", (d: Buffer) => outputChannel.append(d.toString()));
    child.on("error", (err) => {
      outputChannel.appendLine(`\nCould not start ${pythonPath}: ${err.message}`);
      this.child = undefined;
    });
    child.on("exit", (code) => {
      outputChannel.appendLine(`\nServer exited (code ${code})`);
      this.child = undefined;
    });

    showToast("info", "MIMIR WS server started.");
    // Not left running on window close: ended through the one path out, like every
    // other departure.
    context.subscriptions.push({ dispose: () => this.endUnlessKeptRunning() });
  }

  /**
   * The `mimir.stopServer` command: stop the server this workspace has, detached or
   * not. Asked through *line* when this window's socket reaches it: the server stops
   * when idle, and otherwise says what still runs, which the user may stop anyway.
   * Signalled when no socket reaches it or nothing answers, after confirming; SIGTERM,
   * so its exit reaps the MCP servers.
   */
  async stopFromCommand(line?: Pick<ServerConnection, "dials" | "ask">): Promise<void> {
    const entry = await findLiveServer(workspaceRoot(), configuredServerEnv());
    if (!entry) {
      showToast(
        "info",
        "No MIMIR server is running for this workspace."
      );
      return;
    }
    const what = entry.detached
      ? `the detached MIMIR server (pid ${entry.pid})`
      : `the MIMIR server (pid ${entry.pid})`;
    if (line?.dials(entry.url)) {
      const reply = await line.ask({ type: "shutdown" }, SHUTDOWN_ANSWERS);
      if (reply?.type === "shutting_down") return this.stopping(entry);
      if (reply?.type === "shutdown_refused") {
        const reasons = Array.isArray(reply.reasons) ? reply.reasons.map(String) : [];
        const answer = await vscode.window.showWarningMessage(
          `Stop ${what}? It is still working: ${reasons.join("; ") || "something runs"}. ` +
          `What runs ends with it.`,
          { modal: true },
          "Stop anyway"
        );
        if (answer !== "Stop anyway") return;
        const forced = await line.ask({ type: "shutdown", force: true }, SHUTDOWN_ANSWERS);
        if (forced?.type === "shutting_down") return this.stopping(entry);
        return this.signal(entry);
      }
    }
    const answer = await vscode.window.showWarningMessage(
      `Stop ${what}? Any turn still running, and any background job it is waiting on, ` +
      `ends with it.`,
      { modal: true },
      "Stop server"
    );
    if (answer !== "Stop server") return;
    this.signal(entry);
  }

  /** Send *entry*'s process SIGTERM. */
  private signal(entry: ServerEntry): void {
    try {
      process.kill(entry.pid, "SIGTERM");
    } catch (err) {
      showToast(
        "error",
        `Could not stop pid ${entry.pid}: ${(err as Error).message}`
      );
      return;
    }
    this.stopping(entry);
  }

  /** *entry*'s server is on its way out: this window no longer holds it. */
  private stopping(entry: ServerEntry): void {
    this.detached = false;
    this.child = undefined;
    this.attachedPid = undefined;
    showToast("info", `Asked pid ${entry.pid} to stop.`);
  }

  /**
   * Mirror a server's log file into its output channel.
   *
   * A detached server writes to a file rather than a pipe, so the channel reads that
   * file. Polled on a timer: the file is appended to by a process in another session,
   * and a watcher adds nothing a cheap stat does not already give.
   */
  private tailLog(channel: vscode.OutputChannel, file: string): void {
    this.logTail?.dispose();
    let offset = 0;
    const timer = setInterval(() => {
      try {
        const size = fs.statSync(file).size;
        if (size < offset) offset = 0;      // truncated or replaced
        if (size === offset) return;
        const fd = fs.openSync(file, "r");
        try {
          const buf = Buffer.alloc(size - offset);
          fs.readSync(fd, buf, 0, buf.length, offset);
          offset = size;
          channel.append(buf.toString());
        } finally {
          fs.closeSync(fd);
        }
      } catch {
        // Not written yet, or gone. Either way there is nothing to mirror.
      }
    }, 500);
    this.logTail = { dispose: () => clearInterval(timer) };
  }
}
