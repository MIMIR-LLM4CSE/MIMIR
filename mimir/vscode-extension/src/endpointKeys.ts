/**
 * The API key of the endpoint in use: kept for this window, and in VS Code's secret
 * storage when the user asked to remember the address. A key is given back only for the
 * address it was given for. Free of `vscode`, so unit-testable.
 */
import { ADDRESSED_BACKENDS } from "./endpoints";
import { modelsUrl, type DiscoverableBackend } from "./modelList";

/** The secret holding the remembered endpoint's key, as JSON (`EndpointKey`). */
export const KEY_SECRET = "mimir.rememberedEndpointKey";

/** The part of `vscode.SecretStorage` used here. */
export interface SecretStore {
  get(name: string): PromiseLike<string | undefined>;
  store(name: string, value: string): PromiseLike<void>;
  delete(name: string): PromiseLike<void>;
}

interface EndpointKey {
  backend: string;
  baseUrl: string;
  key: string;
}

/** Whether *entry* was given for *baseUrl*, a trailing slash or `/v1` aside. */
function isFor(entry: EndpointKey | undefined, backend: string, baseUrl: string): entry is EndpointKey {
  if (!entry || entry.backend !== backend) return false;
  const at = (url: string) => modelsUrl(backend as DiscoverableBackend, url);
  return at(entry.baseUrl) === at(baseUrl);
}

export class EndpointKeys {
  /** The key this window last connected with, remembered or not: Reconnect needs it. */
  private held: EndpointKey | undefined;
  /** False once the storage failed to answer: what it holds is unknown, not absent. */
  private readable = true;

  /** *report* is told, in words, when the storage fails; the key is never in them. */
  constructor(
    private readonly secrets: SecretStore,
    private readonly report: (problem: string) => void,
  ) {}

  /** The key given for this address, or "" when there is none. */
  async recall(backend: string, baseUrl: string): Promise<string> {
    if (isFor(this.held, backend, baseUrl)) return this.held.key;
    const saved = await this.saved();
    return isFor(saved, backend, baseUrl) ? saved.key : "";
  }

  /**
   * Keep *key* for this window, and make the storage match *remember*: true stores it,
   * false forgets the stored one, undefined leaves the storage alone.
   */
  async keep(backend: string, baseUrl: string, key: string, remember?: boolean): Promise<void> {
    const keyed = key !== "" && ADDRESSED_BACKENDS.includes(backend);
    this.held = keyed ? { backend, baseUrl, key } : undefined;
    if (remember === undefined) return;
    try {
      if (remember && keyed) {
        await this.secrets.store(KEY_SECRET, JSON.stringify(this.held));
      } else if (!remember || this.readable) {
        // An address remembered without a key forgets the previous one's, unless the
        // storage could not be read: the key may then be this very address's.
        await this.secrets.delete(KEY_SECRET);
      }
    } catch (err) {
      this.report(`MIMIR could not update the remembered API key (${reason(err)}).`);
    }
  }

  private async saved(): Promise<EndpointKey | undefined> {
    let text: string | undefined;
    try {
      text = await this.secrets.get(KEY_SECRET);
      this.readable = true;
    } catch (err) {
      this.readable = false;
      this.report(`MIMIR could not read the remembered API key (${reason(err)}).`);
      return undefined;
    }
    try {
      const entry = JSON.parse(text ?? "null") as Partial<EndpointKey> | null;
      return typeof entry?.backend === "string" && typeof entry.baseUrl === "string"
        && typeof entry.key === "string" ? entry as EndpointKey : undefined;
    } catch {
      return undefined;
    }
  }
}

const reason = (err: unknown): string => (err instanceof Error ? err.message : String(err));
