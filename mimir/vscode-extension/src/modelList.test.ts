import { describe, it, expect } from "vitest";
import * as http from "http";
import type { AddressInfo } from "net";
import { explainFetchError, fetchModels, HttpStatusError, modelsUrl, parseAnthropicModels, parseModels } from "./modelList";

describe("modelsUrl", () => {
  it("builds the OpenAI models path for vLLM", () => {
    expect(modelsUrl("vllm", "http://10.0.0.4:8000")).toBe("http://10.0.0.4:8000/v1/models");
  });

  it("does not double the /v1 the user already typed", () => {
    expect(modelsUrl("vllm", "https://gpu.internal/v1/")).toBe("https://gpu.internal/v1/models");
  });

  it("builds the OpenAI models path for Ray Serve", () => {
    expect(modelsUrl("ray", "http://head:8000")).toBe("http://head:8000/v1/models");
  });

  it("keeps a Ray app's route prefix ahead of /v1", () => {
    expect(modelsUrl("ray", "http://head:8000/llm/")).toBe("http://head:8000/llm/v1/models");
  });

  it("builds the tags path for Ollama", () => {
    expect(modelsUrl("ollama", "http://127.0.0.1:11434/")).toBe("http://127.0.0.1:11434/api/tags");
  });
});

describe("parseModels", () => {
  it("reads data[].id from a vLLM response", () => {
    const body = { object: "list", data: [{ id: "Qwen3-32B" }, { id: "/models/devstral" }] };
    expect(parseModels("vllm", body)).toEqual(["Qwen3-32B", "/models/devstral"]);
  });

  it("reads data[].id from a Ray Serve response", () => {
    const body = { object: "list", data: [{ id: "Qwen3-32B" }] };
    expect(parseModels("ray", body)).toEqual(["Qwen3-32B"]);
  });

  it("reads models[].name from an Ollama response", () => {
    const body = { models: [{ name: "qwen3:8b", size: 5 }, { name: "llama3:70b" }] };
    expect(parseModels("ollama", body)).toEqual(["qwen3:8b", "llama3:70b"]);
  });

  it("drops blank entries and duplicates", () => {
    const body = { data: [{ id: "a" }, { id: "" }, { id: "a" }, { nope: 1 }] };
    expect(parseModels("vllm", body)).toEqual(["a"]);
  });

  it("returns [] for a shape it does not recognise", () => {
    expect(parseModels("vllm", { error: "not found" })).toEqual([]);
    expect(parseModels("ollama", null)).toEqual([]);
    expect(parseModels("vllm", "plain text")).toEqual([]);
  });
});

describe("fetchModels always settles", () => {
  /** Start a server running *handler*, and return its base URL. */
  async function serving(
    handler: http.RequestListener,
  ): Promise<{ url: string; close: () => Promise<void> }> {
    const server = http.createServer(handler);
    await new Promise<void>(done => server.listen(0, "127.0.0.1", done));
    const { port } = server.address() as AddressInfo;
    return {
      url: `http://127.0.0.1:${port}`,
      close: () => new Promise<void>(done => { server.closeAllConnections?.(); server.close(() => done()); }),
    };
  }

  it("rejects an endpoint that accepts the connection and never answers", async () => {
    // The form waits on this promise. A request that neither resolves nor rejects
    // leaves it saying "asking…" forever, with no cause to show — the failure the
    // deadline exists to prevent.
    const { url, close } = await serving(() => { /* deliberately no response */ });
    try {
      await expect(fetchModels("vllm", url, { timeoutMs: 150 })).rejects.toThrow(/timed out/);
    } finally {
      await close();
    }
  });

  it("names the phase the request reached, so a hang points somewhere", async () => {
    const { url, close } = await serving(() => {});
    try {
      // Connected and silent is the endpoint's fault; never getting a socket would
      // be the route's or the proxy's. The message has to tell those apart.
      await expect(fetchModels("vllm", url, { timeoutMs: 150 })).rejects.toThrow(/waiting for a response/);
    } finally {
      await close();
    }
  });

  it("reads the list when the endpoint answers", async () => {
    const { url, close } = await serving((_req, res) => {
      res.setHeader("content-type", "application/json");
      res.end(JSON.stringify({ object: "list", data: [{ id: "a" }, { id: "b" }] }));
    });
    try {
      await expect(fetchModels("vllm", url, { timeoutMs: 2000 })).resolves.toEqual(["a", "b"]);
    } finally {
      await close();
    }
  });

  it("sends the key as a Bearer token, and none when there is none", async () => {
    const seen: (string | undefined)[] = [];
    const { url, close } = await serving((req, res) => {
      seen.push(req.headers.authorization);
      res.end(JSON.stringify({ data: [] }));
    });
    try {
      await fetchModels("vllm", url, { apiKey: "k" });
      await fetchModels("vllm", url);
      expect(seen).toEqual(["Bearer k", undefined]);
    } finally {
      await close();
    }
  });

  it("reports a refusal rather than waiting out the deadline", async () => {
    const { url, close } = await serving(() => {});
    await close();  // nothing is listening on that port any more
    await expect(fetchModels("vllm", url, { timeoutMs: 2000 })).rejects.toThrow(/ECONNREFUSED/);
  });
});

describe("explainFetchError", () => {
  const base = "http://10.0.0.1:8000";
  const sys = (code: string, message = code) => Object.assign(new Error(message), { code });

  it("says no server runs there, not ECONNREFUSED", () => {
    const text = explainFetchError(sys("ECONNREFUSED", "connect ECONNREFUSED 10.0.0.1:8000"), base);
    expect(text).toMatch(/No server is running at 10\.0\.0\.1:8000/);
    expect(text).not.toMatch(/ECONNREFUSED/);
  });

  it("points an untrusted certificate at the setting that fixes it", () => {
    const text = explainFetchError(sys("SELF_SIGNED_CERT_IN_CHAIN", "self-signed certificate in certificate chain"), "https://h:443");
    expect(text).toMatch(/certificate is not trusted/);
    expect(text).toMatch(/Vllm Verify Ssl/);
  });

  it("tells a missing key from a refused one", () => {
    const err = new HttpStatusError(401, `${base}/v1/models`);
    expect(explainFetchError(err, base)).toMatch(/needs an API key/);
    expect(explainFetchError(err, base, true)).toMatch(/refused this API key/);
  });

  it("reads a timeout, a 404 and a bad address", () => {
    expect(explainFetchError(new Error("timed out after 5000 ms — x"), base)).toMatch(/did not answer in time/);
    expect(explainFetchError(new Error(`HTTP 404 from ${base}/v1/models`), base)).toMatch(/no model list/);
    expect(explainFetchError(new Error("invalid URL"), "not a url")).toMatch(/not a valid address/);
  });
});

describe("parseAnthropicModels", () => {
  it("reads the ids of a Models API answer, once each", () => {
    expect(parseAnthropicModels({ data: [{ id: "claude-opus-5-5" }, { id: "claude-haiku-5-5" },
                                         { id: "claude-opus-5-5" }, { id: "" }, {}] }))
      .toEqual(["claude-opus-5-5", "claude-haiku-5-5"]);
    expect(parseAnthropicModels({ error: "nope" })).toEqual([]);
  });
});
