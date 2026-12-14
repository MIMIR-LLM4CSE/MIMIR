/**
 * The drawer beside the chat: which tab it shows, whether it sits beside the chat or over
 * it, and the session list as the History tab lays it out. Kept out of the components so
 * it can be read and tested without a browser.
 */
import type { SessionMeta } from "../types";

export type DrawerTab = "sessions" | "subagents" | "science";

/**
 * The width the chat keeps whatever the drawer does. Below it a reply wraps every few
 * words, which is what made the reader drag the drawer narrower before reading.
 */
export const CHAT_MIN_WIDTH = 420;

/**
 * Whether the drawer sits beside the chat (true) or over it (false): beside only when the
 * chat keeps `chatMin` next to it, so opening the drawer never squeezes the conversation.
 */
export function drawerDocks(viewportWidth: number, drawerWidth: number,
                            chatMin = CHAT_MIN_WIDTH): boolean {
  return viewportWidth - drawerWidth >= chatMin;
}

/** What the History tab shows for a session: the generated description, unless the user
 *  renamed it by hand — then their title wins. Falls back to the first query while the
 *  description is still being generated. */
export function sessionLabel(session: SessionMeta): string {
  if (!session.title_custom && session.summary) return session.summary;
  return session.title || session.summary || "New session";
}

export type SessionDay = "Today" | "Yesterday" | "Earlier";

export interface SessionGroup {
  day: SessionDay;
  sessions: SessionMeta[];
}

const DAYS: SessionDay[] = ["Today", "Yesterday", "Earlier"];

function dayOf(iso: string, now: Date): SessionDay {
  const then = iso ? new Date(iso) : null;
  if (!then || Number.isNaN(then.getTime())) return "Earlier";
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (then.getTime() >= startOfToday) return "Today";
  if (then.getTime() >= startOfToday - 86_400_000) return "Yesterday";
  return "Earlier";
}

/**
 * The sessions matching *query* (case-insensitive, on what the row shows and on the
 * title), by the day they were last touched, in the order they came within a day. A day
 * with none is left out, so an empty search shows nothing rather than three headings.
 */
export function groupSessions(sessions: SessionMeta[], query: string,
                              now = new Date()): SessionGroup[] {
  const needle = query.trim().toLowerCase();
  const byDay = new Map<SessionDay, SessionMeta[]>(DAYS.map((d) => [d, []]));
  for (const session of sessions) {
    if (needle && !`${sessionLabel(session)}\n${session.title}`.toLowerCase().includes(needle)) {
      continue;
    }
    byDay.get(dayOf(session.updated_at, now))!.push(session);
  }
  return DAYS.map((day) => ({ day, sessions: byDay.get(day)! }))
    .filter((group) => group.sessions.length > 0);
}
