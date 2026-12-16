import { describe, expect, it } from "vitest";
import { CHAT_MIN_WIDTH, drawerDocks, groupSessions } from "./drawerUtils";
import type { SessionMeta } from "../types";

const session = (id: string, updated_at: string, over: Partial<SessionMeta> = {}): SessionMeta => ({
  id, title: `title ${id}`, created_at: updated_at, updated_at, ...over,
});

describe("where the drawer goes", () => {
  it("sits beside the chat only while the chat keeps its minimum width", () => {
    expect(drawerDocks(300 + CHAT_MIN_WIDTH, 300)).toBe(true);
    expect(drawerDocks(300 + CHAT_MIN_WIDTH - 1, 300)).toBe(false);
    // A side-bar view: the drawer goes over the chat rather than squeezing it.
    expect(drawerDocks(380, 260)).toBe(false);
  });
});

describe("the History tab's list", () => {
  const now = new Date(2026, 11, 14, 13, 0);
  const sessions = [
    session("a", new Date(2026, 11, 14, 9, 0).toISOString(), { summary: "Optimise the stencil" }),
    session("b", new Date(2026, 11, 13, 23, 30).toISOString(), { summary: "Port the CFL check" }),
    session("c", new Date(2026, 11, 1).toISOString(), { title: "Profile I/O", title_custom: true,
                                                         summary: "ignored" }),
    session("d", "", { summary: "never dated" }),
  ];

  it("groups by the day each was last touched, in order, leaving empty days out", () => {
    const groups = groupSessions(sessions, "", now);
    expect(groups.map((g) => [g.day, g.sessions.map((s) => s.id)])).toEqual([
      ["Today", ["a"]], ["Yesterday", ["b"]], ["Earlier", ["c", "d"]],
    ]);
    expect(groupSessions([sessions[0]], "", now).map((g) => g.day)).toEqual(["Today"]);
  });

  it("finds a session by what its row shows or by its title, in any case", () => {
    expect(groupSessions(sessions, "STENCIL", now).flatMap((g) => g.sessions.map((s) => s.id)))
      .toEqual(["a"]);
    expect(groupSessions(sessions, "profile i/o", now).flatMap((g) => g.sessions.map((s) => s.id)))
      .toEqual(["c"]);
    expect(groupSessions(sessions, "title b", now).flatMap((g) => g.sessions.map((s) => s.id)))
      .toEqual(["b"]);
    expect(groupSessions(sessions, "nothing like it", now)).toEqual([]);
  });
});
