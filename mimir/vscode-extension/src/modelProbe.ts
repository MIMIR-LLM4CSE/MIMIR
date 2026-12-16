/**
 * Asking an endpoint what models it serves, for the connect form. Runs in the host
 * because the webview's CSP forbids HTTP. A failure is reported as text under the
 * address field, never as a modal: the user can still connect (the server resolves
 * the served model itself).
 */
import * as vscode from "vscode";
import type { EndpointKeys } from "./endpointKeys";
import { ADDRESSED_BACKENDS } from "./endpoints";
import {
  ANTHROPIC_API, endpointAnswered, explainFetchError, fetchAnthropicModels, fetchModels, refusedAccess,
  type DiscoverableBackend,
} from "./modelList";
import { configuredServerEnv } from "./serverEnv";
import { API_KEY_ENV, type KeyState } from "./shared/apiKey";

/** What an endpoint answered: its models, or why not, and what it said of a key. */
export interface Listing {
  models: string[];
  key?: KeyState;
  failure?: unknown;
}

export class ModelProbe {
  /**
   * Which probe the webview is still waiting on. A probe waits up to 30 s, and the form
   * fires one per address the user pauses on: a slow reply for an address since retyped
   * would otherwise land last and replace a good list with its own failure. Only the
   * newest probe may post.
   */
  private seq = 0;
  /**
   * Log channel for the results, created on first use; its own, apart from the server's,
   * since the connect form probes before any server is started.
   */
  private log: vscode.OutputChannel | undefined;

  constructor(
    private readonly post: (message: Record<string, unknown>) => void,
    private readonly keys: Pick<EndpointKeys, "recall">,
  ) {}

  /**
   * Ask the endpoint at *baseUrl* what it serves, with the key *typed*, else the one given
   * for this address before. The key of the environment names no address, so it is sent
   * only once the endpoint has refused a request without one.
   */
  async list(backend: string, baseUrl: string, typed = ""): Promise<Listing> {
    const verifySsl = vscode.workspace.getConfiguration("mimir").get<boolean>("vllmVerifySsl", true);
    const takesKey = backend in API_KEY_ENV;
    const ask = async (apiKey: string, from?: KeyState["from"]): Promise<Listing> => {
      try {
        const models = await fetchModels(backend as DiscoverableBackend, baseUrl, { verifySsl, apiKey });
        if (takesKey && models.length === 0) return { models, key: { status: "unclear", from } };
        return { models, key: from && { status: "accepted", from } };
      } catch (failure) {
        if (!takesKey || !endpointAnswered(failure)) return { models: [], failure };
        if (!refusedAccess(failure)) return { models: [], failure, key: { status: "unclear", from } };
        return { models: [], failure, key: from ? { status: "refused", from } : { status: "required" } };
      }
    };
    if (typed) return ask(typed, "typed");
    const saved = await this.keys.recall(backend, baseUrl);
    if (saved) return ask(saved, "saved");
    const open = await ask("");
    if (open.key?.status !== "required") return open;
    const exported = (configuredServerEnv()[API_KEY_ENV[backend]] ?? "").trim();
    // "EMPTY" is how the server spells "no key".
    return exported && exported !== "EMPTY" ? ask(exported, "env") : open;
  }

  /** Ask *baseUrl* for its models (see `list`) and post them, or why not, to the webview.
   *  Claude's are asked with *apiKey*, else the host's ANTHROPIC_API_KEY; without either the form
   *  keeps the list from settings. */
  async probe(backend: string, baseUrl: string, apiKey = ""): Promise<void> {
    if (backend === "anthropic") {
      await this.probeAnthropic(apiKey || process.env.ANTHROPIC_API_KEY || "");
      return;
    }
    if (backend === "copilot") {
      // Copilot's own list needs a signed-in runtime: the form offers the one in settings,
      // and the connected server sends the plan's models.
      ++this.seq;
      this.post({ type: "models", backend: "copilot", models: [] });
      return;
    }
    if (!ADDRESSED_BACKENDS.includes(backend)) {
      return;
    }
    const seq = ++this.seq;
    const { models, key, failure } = await this.list(backend, baseUrl, apiKey.trim());
    // Also to the output channel: the panel shows one line under the address, which the
    // user may have moved past by the time they come looking for why the list was empty.
    this.channel().appendLine(failure === undefined
      ? `Model list from ${baseUrl}: ${models.length ? models.join(", ") : "(none named)"}`
      : `Model list from ${baseUrl} failed: ${failure instanceof Error ? failure.message : String(failure)}`);
    if (seq !== this.seq) return;
    // The panel gets the plain-words version; the raw reason stays in the log.
    this.post({
      type: "models", backend, models, key,
      ...(failure === undefined
        ? {}
        : { error: explainFetchError(failure, baseUrl, key?.status === "refused") }),
    });
  }

  private async probeAnthropic(apiKey: string): Promise<void> {
    const seq = ++this.seq;
    if (!apiKey) {
      this.post({ type: "models", backend: "anthropic", models: [] });
      return;
    }
    const base = process.env.ANTHROPIC_BASE_URL || ANTHROPIC_API;
    try {
      const models = await fetchAnthropicModels(apiKey, base);
      this.channel().appendLine(`Claude models for this key: ${models.join(", ") || "(none)"}`);
      if (seq !== this.seq) return;
      this.post({ type: "models", backend: "anthropic", models });
    } catch (err) {
      const reason = err instanceof Error ? err.message : String(err);
      this.channel().appendLine(`Claude model list failed: ${reason}`);
      if (seq !== this.seq) return;
      this.post({ type: "models", backend: "anthropic", models: [],
                  error: `Could not list the models for this key (${reason}); the list below is the one in settings.` });
    }
  }

  private channel(): vscode.OutputChannel {
    return (this.log ??= vscode.window.createOutputChannel("MIMIR Model Discovery"));
  }
}
