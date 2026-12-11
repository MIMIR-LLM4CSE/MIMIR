import * as cp from "child_process";
import * as http from "http";
import type { AddressInfo } from "net";
import { afterEach, describe, expect, it, vi } from "vitest";

const registry: { live: { pid: number; url: string } | undefined } = { live: undefined };

vi.mock("vscode", () => ({
  Uri: { joinPath: () => ({}) },
  workspace: {
    getConfiguration: () => ({
      get: (_key: string, fallback?: unknown) => fallback,
      inspect: () => undefined,
    }),
  },
  window: {
    activeTextEditor: undefined,
    state: { focused: true },
    createOutputChannel: () => ({ show() {}, append() {}, appendLine() {} }),
  },
}));

vi.mock("./serverRegistry", () => ({
  findLiveServer: async () => registry.live,
  logPath: () => "/dev/null",
  waitForServer: async () => undefined,
}));

import { MimirAgentViewProvider } from "./chatView";
import { KEY_SECRET } from "./endpointKeys";
import { REMEMBERED_KEY } from "./endpoints";
import { LocalServer } from "./localServer";

const children: cp.ChildProcess[] = [];

afterEach(() => {
  registry.live = undefined;
  for (const child of children.splice(0)) child.kill("SIGKILL");
});

function aServer(): cp.ChildProcess {
  const child = cp.spawn("sleep", ["30"], { stdio: "ignore" });
  children.push(child);
  return child;
}

function ended(child: cp.ChildProcess): Promise<boolean> {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), 1000);
    child.once("exit", () => { clearTimeout(timer); resolve(true); });
  });
}

/** What VS Code keeps for the extension: a memento and a secret storage in one. */
function aStore(entries: Record<string, unknown> = {}) {
  const held = new Map<string, unknown>(Object.entries(entries));
  const put = async (name: string, value: unknown) => {
    if (value === undefined) held.delete(name);
    else held.set(name, value);
  };
  return { held, get: (name: string) => held.get(name), update: put, store: put, delete: put };
}

const settled = () => new Promise((resolve) => setTimeout(resolve, 50));

/** A server whose spawns are recorded instead of started. */
function aRecordedServer() {
  const server = new LocalServer("/ext");
  const spawn = vi.spyOn(server, "spawn").mockResolvedValue({ kind: "gave_up" });
  return { server, spawn };
}

/** A chat view resolved into a fake webview; returns what the webview would send. */
async function aView(
  server: LocalServer, memento = aStore(), secrets = aStore(),
): Promise<(msg: unknown) => void> {
  let fromWebview: (msg: unknown) => void = () => {};
  const provider = new MimirAgentViewProvider(
    {} as never,
    memento as never,
    secrets as never,
    server,
  );
  provider.resolveWebviewView({
    webview: {
      options: {},
      html: "",
      cspSource: "",
      asWebviewUri: () => "uri",
      postMessage: async () => true,
      onDidReceiveMessage: (handler: (msg: unknown) => void) => { fromWebview = handler; },
    },
    visible: true,
  } as never);
  await new Promise((resolve) => setTimeout(resolve, 20));
  return fromWebview;
}

describe("the chat view and the server it leaves", () => {
  it("ends the server on disconnect", async () => {
    const child = aServer();
    const server = new LocalServer("/ext");
    server.adopt(child.pid!);
    const send = await aView(server);
    send({ type: "disconnect" });
    expect(await ended(child)).toBe(true);
  });

  it("spares it as soon as detaching is asked, before the server answers", async () => {
    const child = aServer();
    const server = new LocalServer("/ext");
    server.adopt(child.pid!);
    const send = await aView(server);
    send({ type: "ws_send", payload: JSON.stringify({ type: "detach", enabled: true }) });
    send({ type: "disconnect" });
    expect(await ended(child)).toBe(false);
  });

  it("can end a server it attached to rather than spawned", async () => {
    const child = aServer();
    registry.live = { pid: child.pid!, url: "ws://127.0.0.1:1" };
    const send = await aView(new LocalServer("/ext"));
    send({ type: "disconnect" });
    expect(await ended(child)).toBe(true);
  });
});

describe("the key of an endpoint", () => {
  const endpoint = { backend: "vllm", baseUrl: "http://127.0.0.1:1", model: "m" };
  const savedKey = JSON.stringify({ backend: "vllm", baseUrl: endpoint.baseUrl, key: "sk" });

  it("is remembered with the address, out of the memento, and reused without retyping", async () => {
    const memento = aStore(), secrets = aStore();
    const { server, spawn } = aRecordedServer();
    const send = await aView(server, memento, secrets);
    send({ type: "connect", ...endpoint, apiKey: " sk ", remember: true });
    await settled();
    expect(memento.held.get(REMEMBERED_KEY)).toEqual(endpoint);
    expect(secrets.held.get(KEY_SECRET)).toBe(savedKey);
    send({ type: "connect", ...endpoint, remember: true });
    await settled();
    expect(spawn.mock.calls.map(([req]) => req.apiKey)).toEqual(["sk", "sk"]);
  });

  it("is forgotten with the address, and kept for this window", async () => {
    const memento = aStore(), secrets = aStore({ [KEY_SECRET]: savedKey });
    const { server, spawn } = aRecordedServer();
    const send = await aView(server, memento, secrets);
    send({ type: "connect", ...endpoint, remember: false });
    await settled();
    expect(secrets.held.size + memento.held.size).toBe(0);
    send({ type: "connect", ...endpoint, remember: false });
    await settled();
    expect(spawn.mock.calls.map(([req]) => req.apiKey)).toEqual(["sk", "sk"]);
  });

  it("stays remembered when a connect says nothing of it, as rejoining does", async () => {
    registry.live = { pid: aServer().pid!, url: "ws://127.0.0.1:1" };
    const memento = aStore({ [REMEMBERED_KEY]: endpoint }), secrets = aStore({ [KEY_SECRET]: savedKey });
    const send = await aView(new LocalServer("/ext"), memento, secrets);
    send({ type: "connect", model: "", backend: "vllm", baseUrl: endpoint.baseUrl });
    await settled();
    expect(memento.held.get(REMEMBERED_KEY)).toEqual(endpoint);
    expect(secrets.held.get(KEY_SECRET)).toBe(savedKey);
  });

  it("reconnects at startup with the remembered key, and not with one refused", async () => {
    const guarded = http.createServer((req, res) => {
      res.statusCode = req.headers.authorization === "Bearer sk" ? 200 : 401;
      res.end(JSON.stringify({ data: [{ id: "m" }] }));
    });
    await new Promise<void>((done) => guarded.listen(0, "127.0.0.1", done));
    const here = { ...endpoint, baseUrl: `http://127.0.0.1:${(guarded.address() as AddressInfo).port}` };
    try {
      for (const [key, calls] of [["sk", 1], ["stale", 0]] as const) {
        const { server, spawn } = aRecordedServer();
        await aView(server, aStore({ [REMEMBERED_KEY]: here }),
                    aStore({ [KEY_SECRET]: JSON.stringify({ ...here, key }) }));
        await settled();
        expect(spawn).toHaveBeenCalledTimes(calls);
        if (calls) expect(spawn.mock.calls[0][0].apiKey).toBe("sk");
      }
    } finally {
      guarded.close();
    }
  });
});
