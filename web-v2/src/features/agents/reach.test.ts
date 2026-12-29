import { describe, expect, it } from "vitest";
import type { PresenceItem } from "../../data";
import { doingOf, overdueOf, reachOf } from "./reach";

const NOW = new Date(2027, 0, 1, 12, 0, 0);
const at = (ms: number) => new Date(NOW.getTime() + ms).toISOString();
const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

function agent(extra: Partial<PresenceItem> = {}): PresenceItem {
  return {
    name: "codex-builder", kind: "codex", team: "codex", roles: [], status: "quiet", status_since: null,
    last_seen_at: at(-30 * MINUTE), claims: [], claims_more: false, reviews_owed: [], reviews_more: false,
    unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, wake: null, needs_you: false, fix: null, ...extra,
  };
}
const claim = (task: string, state: PresenceItem["claims"][number]["state"]) => ({ task, title: "x", state });
const review = (task: string) => ({ task, request_event: "e-1", picked_up_at: null });
const verified = { state: "verified", expires_at: at(3 * DAY) } as const;

const read = new Date(2027, 0, 1, 11, 14, 0);
const late = (extra: Partial<PresenceItem>, now = NOW, others: PresenceItem[] = []) => reachOf(agent(extra), read, others, { now, stale: true });

describe("a failed refresh: the rows say what was true, and when", () => {
  it.each([
    [{ status: "waiting" }, "Listening at 11:14"],
    [{ wake: verified }, "Could start when asked at 11:14"],
    [{ status: "active" }, "Busy at 11:14"],
    [{ helper_of: "lead", status: "active" }, "Run by lead at 11:14"],
    [{ wake: { state: "off" } }, "Not reachable at 11:14"],
  ] as const)("%j", (extra, label) => {
    expect(late(extra as Partial<PresenceItem>).label).toBe(label);
  });

  it("names the day when the rows are from an earlier one", () => {
    expect(late({ status: "waiting" }, new Date(2027, 0, 2, 9, 0, 0)).label).toBe("Listening at 1 Jan, 11:14");
  });

  it("a wake whose end passed during the outage is never shown as working", () => {
    const wake = { state: "verified", expires_at: at(-10 * MINUTE) } as const;
    expect(late({ wake }, new Date(2027, 0, 1, 11, 40, 0))).toMatchObject({ key: "starts" });
    expect(late({ wake })).toMatchObject({ key: "unreachable", label: "Not reachable", reason: "wake ran out" });
    expect(late({ wake, status: "active" }).label).toBe("Busy at 11:14");
    expect(doingOf(agent({ wake, status: "active" }), NOW).text).toBe("No open task");
  });
});

describe("work that waits for an agent", () => {
  const waiting = (extra: object) => ({ idle_seconds: 1800, oldest_event: "e-44", oldest_task: "T13", oldest_at: at(-DAY), reason: "action", ...extra }) as NonNullable<PresenceItem["not_listening"]>;

  it.each([
    [{}, { before: "Has not picked up ", task: "T13", after: " for 30 min" }],
    [{ idle_seconds: 7200 }, { before: "Has not picked up ", task: "T13", after: " for 2 hr" }],
    // The request came after the agent went idle: count from the request.
    [{ oldest_at: at(-12 * MINUTE) }, { before: "Has not picked up ", task: "T13", after: " for 12 min" }],
    [{ oldest_at: at(-20_000) }, { before: "Has not picked up ", task: "T13", after: " for less than 1 min" }],
    [{ oldest_task: null }, { before: "Has not picked up a message", task: null, after: " for 30 min" }],
    [{ oldest_task: null, reason: "inbox_backlog" }, { before: "Has not read its messages", task: null, after: " for 30 min" }],
    [{ reason: "inbox_backlog" }, { before: "Has not read its messages", task: null, after: " for 30 min" }],
  ])("%j", (extra, words) => {
    expect(overdueOf(waiting(extra), NOW)).toEqual(words);
  });

  it("speaks of the past after a failed refresh", () => {
    expect(overdueOf(waiting({}), NOW, { now: NOW, stale: true })).toEqual({ before: "Had not picked up ", task: "T13", after: " for 30 min at 12:00" });
  });
});

describe("reach: the first match wins", () => {
  it("an open wait is Listening, whatever the wake says", () => {
    expect(reachOf(agent({ status: "waiting", wake: verified }), NOW)).toEqual({ key: "listening", label: "Listening" });
    expect(reachOf(agent({ status: "waiting", wake: { state: "unavailable", unavailable_reason: "unsupported_tool" } }), NOW).label).toBe("Listening");
  });

  it("a wake that works names its last day, or its hour on that day", () => {
    expect(reachOf(agent({ wake: verified }), NOW)).toEqual({ key: "starts", label: "Starts when asked, until 4 Jan" });
    expect(reachOf(agent({ status: "active", wake: verified }), NOW).key).toBe("starts");
    expect(reachOf(agent({ wake: { state: "verified", expires_at: at(90 * MINUTE) } }), NOW).label).toBe("Starts when asked, until 13:30 today");
  });

  it("a wake that a limit holds back says which limit, when the next wake is possible, and what to do now", () => {
    const held = (limit: "day" | "hour", next = 90 * MINUTE, extra: Partial<PresenceItem> = {}) =>
      agent({ wake: verified, wake_limit: { limit, next_wake_at: at(next) }, ...extra });
    expect(reachOf(held("day"), NOW)).toEqual({
      key: "held", label: "Daily wake limit reached", reason: "next wake possible at 13:30", help: "To continue now, write in this agent's chat.",
    });
    expect(reachOf(held("hour"), NOW).label).toBe("Hourly wake limit reached");
    expect(reachOf(held("day", 90 * MINUTE, { status: "active" }), NOW).key).toBe("held");
    // The time has come, so the board sends.
    expect(reachOf(held("day", 0), NOW).key).toBe("starts");
    expect(reachOf(held("day", 90 * MINUTE, { status: "waiting" }), NOW).key).toBe("listening");
    expect(reachOf(held("day", 90 * MINUTE, { status: "ended" }), NOW).reason).toBe("no longer connected");
    expect(reachOf(held("day"), new Date(2027, 0, 1, 11, 14, 0), [], { now: NOW, stale: true })).toMatchObject({
      label: "Could not start at 11:14", reason: "daily wake limit reached, next wake possible at 13:30",
    });
    const helper = agent({ name: "helper", helper_of: "codex-builder" });
    expect(reachOf(helper, NOW, [helper, held("day")]).label).toBe("Run by codex-builder");
  });

  it("a working agent without a wait or a wake is Busy, with the time it was seen", () => {
    expect(reachOf(agent({ status: "active", last_seen_at: at(-MINUTE) }), NOW)).toEqual({ key: "busy", label: "Busy, seen 1 min ago" });
    expect(reachOf(agent({ status: "active", last_seen_at: at(-5_000) }), NOW).label).toBe("Busy, seen just now");
    expect(reachOf(agent({ status: "active", last_seen_at: at(30_000) }), NOW).label).toBe("Busy, seen just now");
    expect(reachOf(agent({ status: "active", last_seen_at: null }), NOW).label).toBe("Busy");
  });

  it.each([
    [{ state: "pending" }, "needs your approval"],
    [{ state: "approved" }, "approved, not tested yet"],
    [{ state: "expired" }, "wake ran out"],
    [{ state: "stale" }, "wake no longer works"],
    [{ state: "failed" }, "wake setup failed"],
    [{ state: "off" }, "wake is off"],
    [null, "wake is off"],
    [{ state: "verified", expires_at: null }, "wake no longer works"],
    [{ state: "unavailable", unavailable_reason: "terminal_channel_required" }, "wake is not set up"],
    [{ state: "unavailable", unavailable_reason: "channel_disconnected" }, "disconnected"],
    [{ state: "unavailable", unavailable_reason: "unsupported_tool" }, "this tool cannot be woken"],
    [{ state: "unavailable", unavailable_reason: "codex_unavailable" }, "Codex wake is off on this machine"],
    [{ state: "unavailable", unavailable_reason: "wake_on_hold" }, "wake is on hold"],
  ] as const)("says why an agent cannot be reached: %j", (wake, reason) => {
    // What to do about it is the board's own text (`fix`), never this page's.
    expect(reachOf(agent({ wake }), NOW)).toEqual({ key: "unreachable", label: "Not reachable", reason });
  });

  it("treats an OpenCode chat like any chat the board can wake", () => {
    const chat = (wake: PresenceItem["wake"]) => reachOf(agent({ name: "opencode-builder", kind: "opencode", wake }), NOW);
    expect(chat({ state: "off" })).toMatchObject({ reason: "wake is off" });
    expect(chat(verified)).toEqual({ key: "starts", label: "Starts when asked, until 4 Jan" });
  });

  it("one that signed off or was never seen is not reachable, even with a wake that worked", () => {
    expect(reachOf(agent({ status: "ended", wake: verified }), NOW)).toMatchObject({ label: "Not reachable", reason: "no longer connected" });
    expect(reachOf(agent({ status: "not seen" }), NOW)).toMatchObject({ label: "Not reachable", reason: "not seen yet" });
  });

  it("a helper is Listening only if it listens itself, else Run by its parent", () => {
    const helper = agent({ name: "h-1", helper_of: "codex-coordinator", wake: verified });
    expect(reachOf({ ...helper, status: "waiting" }, NOW)).toEqual({ key: "listening", label: "Listening" });
    expect(reachOf(helper, NOW)).toEqual({ key: "helper", label: "Run by codex-coordinator" });
    expect(reachOf({ ...helper, status: "active", last_seen_at: at(-2 * MINUTE) }, NOW).label).toBe("Run by codex-coordinator, seen 2 min ago");
  });

  it("says that a helper's parent is not reachable only when that is known", () => {
    const helper = agent({ name: "h-1", helper_of: "codex-coordinator" });
    const parent = agent({ name: "codex-coordinator", wake: { state: "off" } });
    expect(reachOf(helper, NOW, [helper, parent]).label).toBe("Run by codex-coordinator, not reachable");
    expect(reachOf(helper, NOW, [helper, { ...parent, status: "waiting" }]).label).toBe("Run by codex-coordinator");
    expect(reachOf(helper, NOW, [helper]).label).toBe("Run by codex-coordinator");
  });
});

describe("what the board does not know now", () => {
  it.each([
    [{ status: "waiting" }, "Listening"], [{ status: "active", last_seen_at: at(-MINUTE) }, "Busy, seen 1 min ago"],
    [{ status: "quiet", wake: verified }, "Quiet"], [{ status: "quiet", wake: { state: "off" } }, "Quiet"], [{ status: "not seen" }, "Not seen yet"],
  ] as const)("is shown as it is, neither reachable nor a problem: %j", (extra, label) => {
    expect(reachOf(agent({ ...extra as Partial<PresenceItem>, needs_you: null }), NOW)).toEqual({ key: "unknown", label });
  });

  it("speaks of the past after a failed refresh", () => {
    expect(late({ needs_you: null }).label).toBe("Quiet at 11:14");
  });
});

describe("what an agent is doing: the first match wins", () => {
  const all = [claim("T5", "in_review"), claim("T6", "building"), claim("T8", "stale"), claim("T4", "blocked_owner"), claim("T7", "passed_review")];
  it.each([
    [{ claims: all, reviews_owed: [review("T9")] }, "Waiting for your decision on", "T4", "+5 more"],
    [{ claims: all.filter(({ task }) => task !== "T4"), reviews_owed: [review("T9")] }, "Building", "T6", "+4 more"],
    [{ claims: [claim("T6", "fixing")] }, "Fixing", "T6", ""],
    [{ claims: [claim("T5", "in_review"), claim("T8", "stale")], reviews_owed: [review("T9")] }, "Owes review of", "T9", "+2 more", ", not picked up yet"],
    [{ claims: [claim("T5", "in_review"), claim("T8", "stale")] }, "Claim expired on", "T8", "+1 more"],
    [{ claims: [claim("T7", "passed_review"), claim("T5", "in_review")] }, "Waiting for review of", "T5", "+1 more"],
    [{ claims: [claim("T7", "passed_review")] }, "Waiting for you to merge", "T7", ""],
  ] as const)("%#: %s", (work, text, task, more, after?: string) => {
    const row = agent({ ...work, claims: [...work.claims], reviews_owed: "reviews_owed" in work ? [...work.reviews_owed] : [] });
    expect(doingOf(row)).toEqual({ text, task, more, ...(after && { after }) });
  });

  it("says that a cut list holds even more", () => {
    expect(doingOf(agent({ claims: [claim("T1", "building"), claim("T2", "building")], claims_more: true })).more).toBe("+1 or more");
    expect(doingOf(agent({ claims: [claim("T1", "building")], reviews_more: true })).more).toBe("and more");
  });

  it("an agent without work is Idle, but never Idle and Busy together", () => {
    expect(doingOf(agent())).toEqual({ text: "Idle", task: null, more: "" });
    expect(doingOf(agent({ status: "waiting" })).text).toBe("Idle");
    expect(doingOf(agent({ status: "active" })).text).toBe("No open task");
    expect(doingOf(agent({ status: "active", wake: verified })).text).toBe("Idle");
    expect(doingOf(agent({ status: "ended" })).text).toBe("No open task");
  });
});

describe("a review it owes", () => {
  const owed = (task: string, picked_up_at: string | null) => ({ task, request_event: `e-${task}`, picked_up_at });
  const said = (row: PresenceItem): string => { const { text, task, after, more } = doingOf(row, NOW); return `${text} ${task}${after ?? ""}${more && ` ${more}`}`; };

  it("is being reviewed only once it was picked up, and says since when", () => {
    expect(said(agent({ reviews_owed: [owed("T28", at(-46 * MINUTE))] }))).toMatch(/^Reviewing T28 since \d\d:\d\d$/);
    expect(said(agent({ reviews_owed: [owed("T28", null)] }))).toBe("Owes review of T28, not picked up yet");
  });

  it("names the one it works on before one that waits", () => {
    expect(said(agent({ reviews_owed: [owed("T28", null), owed("T30", at(-5 * MINUTE))] }))).toMatch(/^Reviewing T30 since \d\d:\d\d \+1 more$/);
  });
});
