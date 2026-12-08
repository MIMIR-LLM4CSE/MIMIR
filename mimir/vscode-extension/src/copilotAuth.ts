/**
 * Signing the Copilot backend in. The Copilot runtime takes a GitHub user token from the
 * server's environment; without one it falls back to `copilot login`, then `gh auth`.
 */
import * as vscode from "vscode";

/** The variables the Copilot runtime reads a token from, strongest first. */
export const COPILOT_TOKEN_VARS = ["COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"] as const;

/** Whether *env* already names a token the runtime will use. */
export function hasCopilotTokenEnv(env: NodeJS.ProcessEnv): boolean {
  return COPILOT_TOKEN_VARS.some((name) => (env[name] ?? "").trim() !== "");
}

/**
 * The environment that signs a Copilot server in: the VS Code GitHub account's token,
 * unless the user exported one or turned the setting off. VS Code asks for consent the
 * first time; a refusal leaves the runtime to its own sign-in.
 */
export async function copilotAuthEnv(env: NodeJS.ProcessEnv = process.env): Promise<Record<string, string>> {
  const useAccount = vscode.workspace.getConfiguration("mimir").get<boolean>("copilot.useVSCodeAccount", true);
  if (!useAccount || hasCopilotTokenEnv(env)) return {};
  try {
    const session = await vscode.authentication.getSession("github", ["user:email"], { createIfNone: true });
    return session ? { COPILOT_GITHUB_TOKEN: session.accessToken } : {};
  } catch {
    return {};
  }
}
