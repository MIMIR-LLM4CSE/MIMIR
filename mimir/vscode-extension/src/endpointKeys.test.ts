import { describe, expect, it } from "vitest";
import { EndpointKeys, KEY_SECRET } from "./endpointKeys";

const URL_A = "http://node:8000";

function aVault(broken: { get?: boolean; store?: boolean } = {}) {
  const held = new Map<string, string>();
  return {
    held,
    broken,
    get: async (name: string) => {
      if (broken.get) throw new Error("locked");
      return held.get(name);
    },
    store: async (name: string, value: string) => {
      if (broken.store) throw new Error("full");
      held.set(name, value);
    },
    delete: async (name: string) => { held.delete(name); },
  };
}

describe("EndpointKeys", () => {
  it("gives a key back to a later window, for its address and backend alone", async () => {
    const vault = aVault();
    await new EndpointKeys(vault, () => {}).keep("vllm", URL_A, "sk", true);
    const later = new EndpointKeys(vault, () => {});
    expect(await later.recall("vllm", URL_A)).toBe("sk");
    expect(await later.recall("vllm", `${URL_A}/v1/`)).toBe("sk");
    expect(await later.recall("vllm", "http://node:8001")).toBe("");
    expect(await later.recall("vllm", "http://node:8000.evil.test")).toBe("");
    expect(await later.recall("ray", URL_A)).toBe("");
  });

  it("keeps an unremembered key for this window only", async () => {
    const vault = aVault();
    const keys = new EndpointKeys(vault, () => {});
    await keys.keep("vllm", URL_A, "sk", false);
    expect(await keys.recall("vllm", URL_A)).toBe("sk");
    expect(vault.held.size).toBe(0);
  });

  it("forgets the previous key when another address is remembered without one", async () => {
    const vault = aVault();
    const keys = new EndpointKeys(vault, () => {});
    await keys.keep("vllm", URL_A, "sk", true);
    expect(await keys.recall("vllm", "http://other:8000")).toBe("");
    await keys.keep("vllm", "http://other:8000", "", true);
    expect(vault.held.size).toBe(0);
  });

  it("never stores a Claude key", async () => {
    const vault = aVault();
    await new EndpointKeys(vault, () => {}).keep("anthropic", "", "sk", true);
    expect(vault.held.size).toBe(0);
  });

  it("says a storage that fails, and does not erase what it could not read", async () => {
    const vault = aVault({ get: true });
    vault.held.set(KEY_SECRET, JSON.stringify({ backend: "vllm", baseUrl: URL_A, key: "sk" }));
    const said: string[] = [];
    const keys = new EndpointKeys(vault, (p) => said.push(p));
    expect(await keys.recall("vllm", URL_A)).toBe("");
    await keys.keep("vllm", URL_A, "", true);
    expect(vault.held.size).toBe(1);
    vault.broken.store = true;
    await keys.keep("vllm", URL_A, "sk-new", true);
    expect(said).toHaveLength(2);
    expect(said.join()).not.toContain("sk");
    expect(await keys.recall("vllm", URL_A)).toBe("sk-new");
  });

  it("reads a damaged secret as none", async () => {
    const vault = aVault();
    for (const text of ["{", "3", '{"backend":"vllm"}']) {
      vault.held.set(KEY_SECRET, text);
      expect(await new EndpointKeys(vault, () => {}).recall("vllm", URL_A)).toBe("");
    }
  });
});
