import { describe, expect, it } from "vitest";
import type { PresenceItem } from "../../data";
import { doingOf, reachOf } from "./reach";

const NOW = new Date(2027, 0, 1, 12, 0, 0);
const at = (ms: number) => new Date(NOW.getTime() + ms).toISOString();
const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

function agent(extra: Partial<PresenceItem> = {}): PresenceItem {
  return {
    name: "codex-builder", kind: "codex", team: "codex", roles: [], status: "quiet", status_since: null,
    last_seen_at: at(-30 * MINUTE), claims: [], claims_more: false, reviews_owed: [], reviews_more: false,
    unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, wake: null, ...extra,
  };
}
const claim = (task: string, state: PresenceItem["claims"][number]["state"]) => ({ task, title: "x", state });
const review = (task: string) => ({ task, request_event: "e-1" });
const verified = { state: "verified", expires_at: at(3 * DAY) } as const;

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

  it("a working agent without a wait or a wake is Busy, with the time it was seen", () => {
    expect(reachOf(agent({ status: "active", last_seen_at: at(-MINUTE) }), NOW)).toEqual({ key: "busy", label: "Busy, seen 1 min ago" });
    expect(reachOf(agent({ status: "active", last_seen_at: at(-5_000) }), NOW).label).toBe("Busy, seen just now");
    expect(reachOf(agent({ status: "active", last_seen_at: at(30_000) }), NOW).label).toBe("Busy, seen just now");
    expect(reachOf(agent({ status: "active", last_seen_at: null }), NOW).label).toBe("Busy");
  });

  it.each([
    [{ state: "pending" }, "needs your approval", "board wake approve codex-builder"],
    [{ state: "approved" }, "approved, not tested yet", "chat"],
    [{ state: "expired" }, "wake ran out", "turn wake on again"],
    [{ state: "stale" }, "wake no longer works", "turn wake on again"],
    [{ state: "failed" }, "wake setup failed", "turn wake on again"],
    [{ state: "off" }, "wake is off", "turn wake on"],
    [null, "wake is off", "turn wake on"],
    [{ state: "verified", expires_at: null }, "wake no longer works", "turn wake on again"],
    [{ state: "unavailable", unavailable_reason: "terminal_channel_required" }, "wake is not set up", "board channel"],
    [{ state: "unavailable", unavailable_reason: "channel_disconnected" }, "disconnected", "/mcp"],
    [{ state: "unavailable", unavailable_reason: "unsupported_tool" }, "this tool cannot be woken", "listen"],
    [{ state: "unavailable", unavailable_reason: "codex_unavailable" }, "Codex wake is off on this machine", "board wake show"],
  ] as const)("says why an agent cannot be reached: %j", (wake, reason, help) => {
    const reach = reachOf(agent({ wake }), NOW);
    expect(reach).toMatchObject({ key: "unreachable", label: "Not reachable", reason });
    expect(reach.help).toContain(help);
  });

  it("an ended or never seen chat is not reachable, even with a wake that worked", () => {
    expect(reachOf(agent({ status: "ended", wake: verified }), NOW)).toMatchObject({ label: "Not reachable", reason: "chat ended" });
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

describe("what an agent is doing: the first match wins", () => {
  const all = [claim("T5", "in_review"), claim("T6", "building"), claim("T8", "stale"), claim("T4", "blocked_owner"), claim("T7", "passed_review")];
  it.each([
    [{ claims: all, reviews_owed: [review("T9")] }, "Waiting for your decision on", "T4", "+5 more"],
    [{ claims: all.filter(({ task }) => task !== "T4"), reviews_owed: [review("T9")] }, "Building", "T6", "+4 more"],
    [{ claims: [claim("T6", "fixing")] }, "Fixing", "T6", ""],
    [{ claims: [claim("T5", "in_review"), claim("T8", "stale")], reviews_owed: [review("T9")] }, "Owes review of", "T9", "+2 more"],
    [{ claims: [claim("T5", "in_review"), claim("T8", "stale")] }, "Claim expired on", "T8", "+1 more"],
    [{ claims: [claim("T7", "passed_review"), claim("T5", "in_review")] }, "Waiting for review of", "T5", "+1 more"],
    [{ claims: [claim("T7", "passed_review")] }, "Waiting for you to merge", "T7", ""],
  ] as const)("%#: %s", (work, text, task, more) => {
    const row = agent({ ...work, claims: [...work.claims], reviews_owed: "reviews_owed" in work ? [...work.reviews_owed] : [] });
    expect(doingOf(row)).toEqual({ text, task, more });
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
