// The API key of an endpoint, as the extension host and the webview both speak of it.

/** The variable each backend's server reads its key from. Ollama has none. */
export const API_KEY_ENV: Readonly<Record<string, string>> = {
  vllm: "VLLM_API_KEY",
  ray: "RAY_API_KEY",
  anthropic: "ANTHROPIC_API_KEY",
};

/**
 * What an endpoint said about a key: it wants one, refused the one sent, or took it; or
 * "unclear", when it answered without a model list and without naming a key, as some
 * gateways do for a request they turn away.
 * `from` says which was sent: typed in the form, already given for this address (in this
 * window, or remembered), or read from the environment. The key itself is never in it.
 */
export interface KeyState {
  status: "required" | "refused" | "accepted" | "unclear";
  from?: "typed" | "saved" | "env";
}
