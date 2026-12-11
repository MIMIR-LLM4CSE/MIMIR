import * as http from "http";
import type { AddressInfo } from "net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("vscode", () => ({
  workspace: {
    getConfiguration: () => ({
      get: (_key: string, fallback?: unknown) => fallback,
      inspect: () => undefined,
    }),
  },
  window: { createOutputChannel: () => ({ appendLine: (line: string) => { logged.push(line); } }) },
}));

import { ModelProbe } from "./modelProbe";

const logged: string[] = [];
let server: http.Server;
let url: string;
/** The key the endpoint accepts, "" when it asks for none; and what each request sent. */
let accepts: string;
let sent: string[];

beforeEach(async () => {
  accepts = "right";
  sent = [];
  logged.length = 0;
  vi.stubEnv("VLLM_API_KEY", "");
  server = http.createServer((req, res) => {
    sent.push(req.headers.authorization ?? "");
    res.statusCode = !accepts || req.headers.authorization === `Bearer ${accepts}` ? 200 : 401;
    res.end(JSON.stringify({ data: [{ id: "m" }] }));
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

afterEach(() => {
  vi.unstubAllEnvs();
  server.close();
});

/** What the form is told after asking with *typed*, *saved* being kept for the address. */
async function probed(typed = "", saved = "", backend = "vllm"): Promise<Record<string, unknown>> {
  const posts: Record<string, unknown>[] = [];
  await new ModelProbe((m) => posts.push(m), { recall: async () => saved }).probe(backend, url, typed);
  expect(posts).toHaveLength(1);
  return posts[0];
}

describe("the key an endpoint asks for", () => {
  it("is not mentioned by an endpoint that needs none", async () => {
    accepts = "";
    const answer = await probed();
    expect(answer).toMatchObject({ models: ["m"] });
    expect(answer.key).toBeUndefined();
  });

  it("is reported as required, then refused, then accepted", async () => {
    expect(await probed()).toMatchObject({
      models: [], key: { status: "required" }, error: expect.stringMatching(/needs an API key/) });
    expect(await probed("wrong")).toMatchObject({
      models: [], key: { status: "refused", from: "typed" }, error: expect.stringMatching(/refused this API key/) });
    expect(await probed(" right ")).toMatchObject({
      models: ["m"], key: { status: "accepted", from: "typed" } });
    expect(logged.join()).not.toMatch(/Bearer|wrong|right/);
  });

  it("is the one kept for the address when none is typed", async () => {
    expect(await probed("", "right")).toMatchObject({ key: { status: "accepted", from: "saved" } });
    expect(await probed("", "old")).toMatchObject({ key: { status: "refused", from: "saved" } });
    expect(sent).toEqual(["Bearer right", "Bearer old"]);
  });

  it("comes from the environment only once the endpoint has asked", async () => {
    vi.stubEnv("VLLM_API_KEY", "right");
    expect(await probed()).toMatchObject({ models: ["m"], key: { status: "accepted", from: "env" } });
    expect(sent).toEqual(["", "Bearer right"]);
    accepts = "";
    sent = [];
    await probed();
    expect(sent).toEqual([""]);
  });

  it("is not the EMPTY the server reads as none", async () => {
    vi.stubEnv("VLLM_API_KEY", "EMPTY");
    expect(await probed()).toMatchObject({ key: { status: "required" } });
    expect(sent).toEqual([""]);
  });

  it("is never asked of Ollama, which has none", async () => {
    expect((await probed("", "", "ollama")).key).toBeUndefined();
  });
});
