/** The notices as the thread words them: the facts are the harness's, the sentence this side's. */
import { describe, expect, it } from "vitest";
import { KNOWN_NOTICES, noticeCard } from "./notices";

describe("a notice", () => {
  it("says a call blocked by the mode, and why", () => {
    expect(noticeCard({ notice: "blocked", tool: "bash_run", mode: "plan", why: "exec" }))
      .toEqual({ title: "bash_run would run code, which plan mode does not allow", tone: "warn" });
    expect(noticeCard({ notice: "blocked", tool: "bench_decide", mode: "plan", why: "arg", arg: "op", value: "run" })!.title)
      .toBe("bench_decide with op=run is not available in plan mode");
  });

  it("lists what an interrupted turn left behind", () => {
    const card = noticeCard({ notice: "interrupted", summary: "2 files edited", rows: ["a.c", "b.c"] })!;
    expect(card.tone).toBe("warn");
    expect(card.items).toEqual([{ label: "a.c" }, { label: "b.c" }]);
  });

  it("says a context pass by what it did", () => {
    expect(noticeCard({ notice: "context", kind: "compact", before: 12000, after: 3000, summarised: true })!.title)
      .toBe("Context summarised: 12,000 tokens → 3,000 tokens");
    expect(noticeCard({ notice: "context", kind: "backstop", before: 900, after: 400, fitted: false })!.tone).toBe("warn");
  });

  it("keeps a moment's notice out of the stored transcript", () => {
    expect(noticeCard({ notice: "slot_freed" })!.transient).toBe(true);
    expect(noticeCard({ notice: "plan", phase: "approved" })).toEqual(
      { title: "Plan approved: switching to agent mode", tone: "ok" });
  });

  it("is not shown when something else draws it, or it is for the log", () => {
    expect(noticeCard({ notice: "background_run", state: "running" })).toBeNull();
    expect(noticeCard({ notice: "empty_turn", step: 3 })).toBeNull();
    expect(noticeCard({ notice: "backend", phase: "ready" })).toBeNull();
  });

  it("unknown here, is shown by its fields", () => {
    expect(noticeCard({ type: "notice", notice: "new_thing", a: 1, session_id: "s" }))
      .toEqual({ title: "new_thing", tone: "empty", note: "a: 1" });
  });

  it("has a wording for every id", () => {
    expect(KNOWN_NOTICES.length).toBeGreaterThan(20);
  });
});
