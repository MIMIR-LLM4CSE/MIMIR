/** `mimir.stopServer`: asked through this window's socket when it reaches the server, signalled otherwise. */
import { afterAll, beforeEach, describe, expect, it, vi } from "vitest";

const modal = vi.hoisted(() => ({ answer: undefined as string | undefined, shown: [] as string[] }));

vi.mock("vscode", () => ({
  workspace: {},
  window: {
    showWarningMessage: async (message: string) => {
      modal.shown.push(message);
      return modal.answer;
    },
  },
}));
vi.mock("./notifications", () => ({ showToast: async () => undefined }));
vi.mock("./workspace", () => ({ workspaceRoot: () => "/ws" }));
vi.mock("./serverEnv", async (actual) => ({
  ...(await actual<typeof import("./serverEnv")>()),
  configuredServerEnv: () => ({}),
}));
vi.mock("./serverRegistry", async (actual) => ({
  ...(await actual<typeof import("./serverRegistry")>()),
  findLiveServer: async () => ({
    protocol: 1, pid: 4242, url: "ws://127.0.0.1:9000", host: "127.0.0.1", port: 9000,
  }),
}));

import { LocalServer } from "./localServer";

type Reply = Record<string, unknown> | undefined;

/** A socket reaching the server, answering each `shutdown` with the next of *replies*. */
function aLine(replies: Reply[], reaches = true) {
  const asked: Record<string, unknown>[] = [];
  return {
    asked,
    dials: () => reaches,
    ask: async (message: Record<string, unknown>) => {
      asked.push(message);
      return replies.shift();
    },
  };
}

const kill = vi.spyOn(process, "kill").mockImplementation(() => true);

beforeEach(() => {
  modal.answer = undefined;
  modal.shown.length = 0;
  kill.mockClear();
});

afterAll(() => kill.mockRestore());

describe("stopping the workspace's server", () => {
  it("asks it, and an idle server stops with nothing more to confirm", async () => {
    const line = aLine([{ type: "shutting_down", forced: false, reasons: [] }]);
    await new LocalServer("/ext").stopFromCommand(line);
    expect(line.asked).toEqual([{ type: "shutdown" }]);
    expect(modal.shown).toEqual([]);
    expect(kill).not.toHaveBeenCalled();
  });

  it("names what still runs, and stops it only when told to", async () => {
    const line = aLine([{ type: "shutdown_refused", reasons: ["session s1 has a turn in flight"] }]);
    await new LocalServer("/ext").stopFromCommand(line);
    expect(modal.shown[0]).toContain("session s1 has a turn in flight");
    expect(line.asked).toEqual([{ type: "shutdown" }]);
    expect(kill).not.toHaveBeenCalled();
  });

  it("forces it when the user says stop anyway", async () => {
    modal.answer = "Stop anyway";
    const line = aLine([
      { type: "shutdown_refused", reasons: ["a run"] },
      { type: "shutting_down", forced: true, reasons: ["a run"] },
    ]);
    await new LocalServer("/ext").stopFromCommand(line);
    expect(line.asked).toEqual([{ type: "shutdown" }, { type: "shutdown", force: true }]);
    expect(kill).not.toHaveBeenCalled();
  });

  it("signals it, once confirmed, when no socket of this window reaches it", async () => {
    modal.answer = "Stop server";
    const line = aLine([], false);
    await new LocalServer("/ext").stopFromCommand(line);
    expect(line.asked).toEqual([]);
    expect(kill).toHaveBeenCalledWith(4242, "SIGTERM");
  });

  it("signals it, once confirmed, when the server does not answer", async () => {
    modal.answer = "Stop server";
    const line = aLine([undefined]);
    await new LocalServer("/ext").stopFromCommand(line);
    expect(kill).toHaveBeenCalledWith(4242, "SIGTERM");
  });
});
