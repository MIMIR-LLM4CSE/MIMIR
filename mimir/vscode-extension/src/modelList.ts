/**
 * Model discovery — asks the backend endpoint what it serves.
 *
 * The endpoint knows what it serves, so the user only types a URL.
 *
 * The fetch lives in the extension host, not the webview: the webview's CSP only
 * allows `connect-src ws://localhost:*`, so React cannot reach an HTTP endpoint.
 */
import * as https from "https";
import { directGet } from "./directHttp";

/** Where Claude's models are listed, unless ANTHROPIC_BASE_URL names another host. */
export const ANTHROPIC_API = "https://api.anthropic.com";

/** The model ids in a Models API answer (``{data: [{id}, ...]}``); [] for any other shape. */
export function parseAnthropicModels(body: unknown): string[] {
  const data = (body as { data?: unknown } | null)?.data;
  if (!Array.isArray(data)) return [];
  return [...new Set(data
    .map((m) => (m as { id?: unknown } | null)?.id)
    .filter((id): id is string => typeof id === "string" && id.trim() !== ""))];
}

/**
 * The Claude models *apiKey* may use, from the Models API. Through Node's `https`, which
 * VS Code routes through the user's proxy: the public API is reached the way the user's
 * other traffic is, unlike a cluster endpoint (directGet).
 */
export function fetchAnthropicModels(apiKey: string, baseUrl = ANTHROPIC_API,
                                     timeoutMs = 15000): Promise<string[]> {
  const url = new URL("/v1/models?limit=100", baseUrl.replace(/\/+$/, ""));
  return new Promise((resolve, reject) => {
    const req = https.get(url, {
      headers: { "x-api-key": apiKey, "anthropic-version": "2023-06-01" },
      timeout: timeoutMs,
    }, (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => { body += chunk; });
      res.on("end", () => {
        const status = res.statusCode ?? 0;
        if (status < 200 || status >= 300) {
          reject(new Error(status === 401 ? "the API key was refused" : `HTTP ${status} from ${url.host}`));
          return;
        }
        try {
          resolve(parseAnthropicModels(JSON.parse(body)));
        } catch {
          reject(new Error(`unreadable response from ${url.host}`));
        }
      });
    });
    req.on("timeout", () => req.destroy(new Error(`no answer from ${url.host} in ${timeoutMs / 1000} s`)));
    req.on("error", reject);
  });
}

/** Endpoints that can enumerate their own models. Anthropic keeps a static list. */
export type DiscoverableBackend = "vllm" | "ollama" | "ray";

/** Strip trailing slashes so URL joins never double up. */
function trimSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

/**
 * URL that lists the models served at *baseUrl*.
 *
 * vLLM and Ray Serve both speak the OpenAI API, so the list is under `/v1/models` —
 * tolerate a base URL the user already suffixed with `/v1` (or, for Ray, ended with
 * the app's route prefix) rather than producing `/v1/v1`.
 */
export function modelsUrl(backend: DiscoverableBackend, baseUrl: string): string {
  const base = trimSlash(baseUrl);
  if (backend === "ollama") {
    return `${base}/api/tags`;
  }
  return base.endsWith("/v1") ? `${base}/models` : `${base}/v1/models`;
}

/**
 * Extract model names from a parsed models response.
 *
 * Anything that isn't a non-empty string is dropped rather than surfaced as a
 * blank entry in the dropdown; a shape we don't recognise yields `[]`, which the
 * form reports as "no models found" instead of throwing.
 */
export function parseModels(backend: DiscoverableBackend, body: unknown): string[] {
  const rec = body as Record<string, unknown> | null;
  const raw = backend === "ollama" ? rec?.models : rec?.data;
  if (!Array.isArray(raw)) {
    return [];
  }
  const key = backend === "ollama" ? "name" : "id";
  const names = raw
    .map((entry) => (entry as Record<string, unknown> | null)?.[key])
    .filter((n): n is string => typeof n === "string" && n.trim() !== "");
  return [...new Set(names)];
}

/** An endpoint that answered with something other than the list. */
export class HttpStatusError extends Error {
  constructor(readonly status: number, url: string) {
    super(`HTTP ${status} from ${url}`);
  }
}

/** Whether the endpoint turned the request away for want of a key it accepts. */
export function refusedAccess(err: unknown): boolean {
  return err instanceof HttpStatusError && (err.status === 401 || err.status === 403);
}

/** An endpoint that answered with something that is not JSON, e.g. a sign-in page. */
export class UnreadableError extends Error {
  constructor(url: string) {
    super(`unreadable response from ${url}`);
  }
}

/** Whether *err* is an answer from the endpoint, rather than a failure to reach it. */
export function endpointAnswered(err: unknown): boolean {
  return err instanceof HttpStatusError || err instanceof UnreadableError;
}

export interface FetchModelsOptions {
  verifySsl?: boolean;
  timeoutMs?: number;
  /** Sent as a Bearer token; "" sends none. */
  apiKey?: string;
}

/**
 * GET the model list from *baseUrl*, through `directGet` (no proxy, see directHttp).
 *
 * `verifySsl` mirrors `mimir.vllmVerifySsl`. The 30 s default is generous because these
 * endpoints are often slow to answer, not absent (VPN routes, weights still loading).
 */
export async function fetchModels(
  backend: DiscoverableBackend,
  baseUrl: string,
  { verifySsl = true, timeoutMs = 30000, apiKey = "" }: FetchModelsOptions = {},
): Promise<string[]> {
  let url: URL;
  try {
    url = new URL(modelsUrl(backend, baseUrl));
  } catch {
    throw new Error(`invalid URL: ${baseUrl}`);
  }
  const headers: Record<string, string> = apiKey ? { Authorization: `Bearer ${apiKey}` } : {};
  const res = await directGet(url, { verifySsl, timeoutMs, headers });
  if (res.status < 200 || res.status >= 300) {
    throw new HttpStatusError(res.status, url.href);
  }
  try {
    return parseModels(backend, JSON.parse(res.body));
  } catch {
    throw new UnreadableError(url.href);
  }
}

/** Node's codes for a certificate the client would not trust. */
const CERT_CODES = new Set([
  "SELF_SIGNED_CERT_IN_CHAIN",
  "DEPTH_ZERO_SELF_SIGNED_CERT",
  "UNABLE_TO_VERIFY_LEAF_SIGNATURE",
  "UNABLE_TO_GET_ISSUER_CERT",
  "UNABLE_TO_GET_ISSUER_CERT_LOCALLY",
  "CERT_UNTRUSTED",
  "CERT_HAS_EXPIRED",
  "ERR_TLS_CERT_ALTNAME_INVALID",
]);

/**
 * Turn a `fetchModels` failure into a sentence the user can act on.
 *
 * The raw error ("connect ECONNREFUSED 10.0.0.1:8000") says what the socket saw,
 * not what it means or what to try. Each case here names what happened in plain
 * words, then the likely fix. The raw text still goes to the output channel, for
 * whoever needs the code. *keySent*: the request carried an API key.
 */
export function explainFetchError(err: unknown, baseUrl: string, keySent = false): string {
  const e = err as { code?: string; message?: string } | null;
  const code = e?.code ?? "";
  const msg = e?.message ?? String(err);
  let host = baseUrl;
  try {
    host = new URL(baseUrl).host;
  } catch {
    return `“${baseUrl}” is not a valid address. It should look like http://host:port.`;
  }

  if (CERT_CODES.has(code) || /certificate|self.signed/i.test(msg)) {
    return `The server at ${host} answered, but its security certificate is not trusted `
      + `(common for internal servers). If you trust this server, untick `
      + `“Vllm Verify Ssl” in the MIMIR settings, then retry.`;
  }
  if (code === "EPROTO" || /wrong version number/i.test(msg)) {
    return `The server at ${host} does not speak HTTPS. Try the address with http:// instead.`;
  }
  switch (code) {
    case "ECONNREFUSED":
      return `No server is running at ${host}. Check that the model server is started `
        + `and that the port is right.`;
    case "ENOTFOUND":
    case "EAI_AGAIN":
      return `The name “${host}” could not be found. Check the spelling, or your VPN.`;
    case "EHOSTUNREACH":
    case "ENETUNREACH":
      return `${host} cannot be reached from this machine. Check your VPN or network.`;
    case "ECONNRESET":
      return `The server at ${host} closed the connection. If the address starts with `
        + `http://, try https:// (or the reverse).`;
  }
  if (/timed out/.test(msg)) {
    return `${host} did not answer in time. The server may still be starting, `
      + `or the network (VPN, firewall) blocks the way.`;
  }
  const status = /^HTTP (\d+)/.exec(msg)?.[1];
  if (status === "401" || status === "403") {
    return keySent
      ? `The server at ${host} refused this API key (HTTP ${status}).`
      : `The server at ${host} needs an API key (HTTP ${status}).`;
  }
  if (status === "404") {
    return `A server answers at ${host}, but it has no model list at this address. `
      + `Check the path (for example, with or without /v1).`;
  }
  if (status) {
    return `The server at ${host} answered with an error (HTTP ${status}). `
      + `It may still be starting.`;
  }
  if (/unreadable response/.test(msg)) {
    return `Something answers at ${host}, but it is not a model server. `
      + `Check the port and the backend type.`;
  }
  return `Could not get the model list from ${host} (${msg}).`;
}
