import React, { useState, useEffect, useRef } from "react";
import { Picker } from "./Picker";
import type { RememberedEndpoint } from "../types";
import { API_KEY_ENV, type KeyState } from "../../../src/shared/apiKey";
import { DEFAULT_BACKEND, DEFAULT_OLLAMA_URL, DEFAULT_OPENAI_URL } from "../../../src/shared/defaults";

interface Props {
  /** Backend selected in settings — the value the form starts on. */
  backend?: string;
  /** Default addresses from settings; the user can edit them here. */
  vllmBaseUrl?: string;
  rayBaseUrl?: string;
  ollamaBaseUrl?: string;
  /** Claude model ids (static — the hosted API is not queried without a key). */
  anthropicModels?: string[];
  /** GitHub Copilot model ids from settings (the plan's own are listed once connected). */
  copilotModels?: string[];
  /** Models the endpoint reports it serves, fetched by the extension host. */
  models?: string[];
  modelsError?: string | null;
  /** Whether the endpoint has answered the model-list question yet. */
  modelsProbed?: boolean;
  /** What the endpoint said of an API key: the key field opens once it says anything. */
  keyState?: KeyState | null;
  /** Endpoint the host remembers — seeds the address, model and the checkbox. */
  remembered?: RememberedEndpoint | null;
  /** The backend *models* was read from. */
  modelsBackend?: string;
  onFetchModels: (backend: string, baseUrl: string, apiKey?: string) => void;
  onConnect: (
    model: string,
    backend: string,
    baseUrl: string,
    apiKey?: string,
    remember?: boolean,
  ) => void;
}

/** Address the form starts on for a given backend. */
function defaultUrl(backend: string, vllm: string, ray: string, ollama: string): string {
  if (backend === "ollama") return ollama;
  if (backend === "ray") return ray;
  return vllm;
}

/** The line under the key field of an addressed endpoint, when there is something to add. */
function keyHint(state: KeyState | null, typed: boolean, envName: string): React.ReactNode {
  if (typed || !state) return null;
  const refused = state.status === "refused";
  if (state.from === "saved") {
    return refused
      ? "The key kept for this address is no longer accepted: type the new one."
      : "Using the key kept for this address. Type another to replace it.";
  }
  if (state.from === "env") {
    return refused
      ? <><code>${envName}</code> is not accepted here: type this address's key.</>
      : <>Using <code>${envName}</code>. Type a key to use another.</>;
  }
  if (state.status === "unclear") {
    return <>If this address needs a key, type it here. Left blank, connecting uses <code>${envName}</code> when it is set.</>;
  }
  return null;
}

export const ConnectForm: React.FC<Props> = ({
  backend: initBackend = DEFAULT_BACKEND,
  vllmBaseUrl = DEFAULT_OPENAI_URL,
  rayBaseUrl = DEFAULT_OPENAI_URL,
  ollamaBaseUrl = DEFAULT_OLLAMA_URL,
  anthropicModels = [],
  copilotModels = [],
  models = [],
  modelsBackend = "",
  modelsError = null,
  modelsProbed = false,
  keyState = null,
  remembered = null,
  onFetchModels,
  onConnect,
}) => {
  const [backend, setBackend] = useState(initBackend);
  const [url, setUrl] = useState(defaultUrl(initBackend, vllmBaseUrl, rayBaseUrl, ollamaBaseUrl));
  // The key typed for this backend and address, kept in webview state only. Blank means
  // the one the host has: remembered for the address, or exported in its environment.
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState("");
  // Ticked means: store this address so the next VS Code window reconnects to it
  // by itself. Starts ticked when we are already showing a remembered endpoint,
  // so unticking and connecting is how the user forgets it.
  const [remember, setRemember] = useState(remembered !== null);

  const anthropic = backend === "anthropic";
  const copilot = backend === "copilot";
  // A hosted backend has no address to type, to probe or to remember.
  const hosted = anthropic || copilot;
  // Claude's list is read from the API when a key is at hand, else the configured one;
  // Copilot's is the configured one until a connected server lists the plan's.
  const options = anthropic
    ? (modelsBackend === "anthropic" && models.length > 0 ? models : anthropicModels)
    : copilot
      ? (modelsBackend === "copilot" && models.length > 0 ? models : copilotModels)
      : models;

  const handleBackendChange = (next: string) => {
    setBackend(next);
    setModel("");
    setApiKey("");
    if (next !== "anthropic" && next !== "copilot") {
      setUrl(defaultUrl(next, vllmBaseUrl, rayBaseUrl, ollamaBaseUrl));
    }
  };

  // A key belongs to the address it was typed for: it is not sent to the next one.
  const handleUrlChange = (next: string) => {
    setUrl(next);
    setApiKey("");
  };
  const keyField = !hosted && (keyState !== null || apiKey !== "");
  const hint = keyHint(keyState, apiKey !== "", API_KEY_ENV[backend]);
  const keyKept = keyField && (apiKey !== "" || keyState?.from === "saved");

  // Ask the endpoint what it serves, debounced so typing an address doesn't fire
  // a request per keystroke. The ⟳ button below bypasses the wait.
  const urlRef = useRef(url);
  urlRef.current = url;
  useEffect(() => {
    const t = setTimeout(
      () => onFetchModels(backend, hosted ? "" : urlRef.current, copilot ? undefined : apiKey || undefined),
      600,
    );
    return () => clearTimeout(t);
  }, [backend, url, anthropic, hosted, apiKey, onFetchModels]);

  // A probe waits up to 30 s on the endpoint, because a reachable one behind a VPN
  // or still loading weights often takes several seconds to answer. Past a few of
  // them, an unchanging "Asking…" reads as a hang, and the user retypes an address
  // that was working: say that the wait is expected rather than leaving them to
  // guess. Reset whenever a new probe starts, so the line tracks this attempt.
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    setSlow(false);
    if (hosted || modelsProbed || modelsError) return;
    const t = setTimeout(() => setSlow(true), 4000);
    return () => clearTimeout(t);
  }, [backend, url, hosted, modelsProbed, modelsError]);

  // The model is picked from what the endpoint serves. The remembered model wins
  // over the first entry, so a reconnect lands on the same model as last time —
  // and the control below shows that choice rather than making it silently.
  useEffect(() => {
    if (options.length > 0 && !options.includes(model)) {
      const preferred =
        remembered && remembered.backend === backend && options.includes(remembered.model)
          ? remembered.model
          : options[0];
      setModel(preferred);
    }
    if (options.length === 0 && model) setModel("");
  }, [options]);

  return (
    <div className="connect-form">
      <div className="connect-field">
        <label className="connect-label">Backend</label>
        <Picker
          className="connect-picker"
          value={backend}
          options={[
            { value: "vllm", label: "vLLM" },
            { value: "ray", label: "Ray Serve" },
            { value: "ollama", label: "Ollama" },
            { value: "anthropic", label: "Anthropic (Claude)" },
            { value: "copilot", label: "GitHub Copilot" },
          ]}
          onChange={handleBackendChange}
          ariaLabel="Backend"
        />
      </div>

      {copilot ? (
        <div className="connect-field">
          <div className="connect-field-hint">
            Signs in with your VS Code GitHub account (setting <code>mimir.copilot.useVSCodeAccount</code>),
            else <code>$COPILOT_GITHUB_TOKEN</code> or <code>copilot login</code>. Your Copilot plan's
            models are listed once connected.
          </div>
        </div>
      ) : anthropic ? (
        <div className="connect-field">
          <label className="connect-label">API key</label>
          <input
            className="connect-input"
            type="password"
            autoComplete="off"
            placeholder="sk-ant-…"
            value={apiKey}
            onChange={e => setApiKey(e.target.value)}
          />
          <div className="connect-field-hint">Leave blank to use <code>$ANTHROPIC_API_KEY</code></div>
        </div>
      ) : (
        <div className="connect-field">
          <label className="connect-label">Address</label>
          <div className="connect-row">
            <input
              className="connect-input"
              type="text"
              spellCheck={false}
              placeholder={defaultUrl(backend, vllmBaseUrl, rayBaseUrl, ollamaBaseUrl)}
              value={url}
              onChange={e => handleUrlChange(e.target.value)}
            />
            <button
              className="connect-refresh"
              title="Reload the model list from this address"
              onClick={() => onFetchModels(backend, url, apiKey || undefined)}
            >
              ⟳
            </button>
          </div>
          {modelsError && (
            <div className="connect-field-hint connect-field-error">
              {modelsError}
            </div>
          )}
        </div>
      )}

      {keyField && (
        <div className="connect-field">
          <label className="connect-label">API key</label>
          <input
            className="connect-input"
            type="password"
            autoComplete="off"
            value={apiKey}
            onChange={e => setApiKey(e.target.value)}
          />
          {hint && <div className="connect-field-hint">{hint}</div>}
        </div>
      )}

      {options.length > 1 ? (
        <div className="connect-field">
          <label className="connect-label">Model</label>
          <Picker
            className="connect-picker"
            value={model}
            options={options.map(name => ({ value: name, label: name }))}
            onChange={setModel}
            ariaLabel="Model"
          />
        </div>
      ) : options.length === 1 ? (
        // One served model is not a choice; naming it still tells the user what
        // they are about to connect to.
        <div className="connect-field">
          <label className="connect-label">Model</label>
          <div className="connect-field-hint">{options[0]}</div>
        </div>
      ) : !hosted && !modelsError ? (
        // Nothing to pick from. "Asking", "answered with nothing" and "answered
        // with a list" must not all look like an empty space: the user is left
        // reading silence and concluding the feature is missing. An endpoint that
        // answers but names no model is the server's own distinction, kept here.
        <div className="connect-field">
          <label className="connect-label">Model</label>
          <div className="connect-field-hint">
            {modelsProbed
              ? "This address answered but named no model."
              : slow
                ? "Still asking this address what it serves — a slow network or a server "
                  + "that is still starting can take up to 30 seconds."
                : "Asking this address what it serves…"}
          </div>
        </div>
      ) : null}

      {!hosted && (
        <label className="connect-remember">
          <input
            type="checkbox"
            checked={remember}
            onChange={e => setRemember(e.target.checked)}
          />
          <span>
            {keyKept
              ? "Remember this address and its key, and reconnect on startup"
              : "Remember this address and reconnect on startup"}
          </span>
        </label>
      )}

      <button
        className="connect-btn connect-btn-primary"
        onClick={() =>
          onConnect(model, backend, url, copilot ? undefined : apiKey || undefined, !hosted && remember)
        }
      >
        Connect
      </button>
    </div>
  );
};
