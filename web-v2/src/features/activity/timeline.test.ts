import { describe, expect, it, vi } from "vitest";
import { at, ev, mockStory, NOW, withFacts } from "./fixtures";
import {
  activityTimestamp, buildTimeline, eventLine, factsOf, isOpen, keepKeys, mergePages, toggleGroup,
} from "./timeline";

const iso = (date: Date) => date.toISOString();

describe("activityTimestamp", () => {
  it("shows exact local time today, even at midnight", () => {
    expect(activityTimestamp(iso(at(12, 59)), NOW)?.label).toBe("12:59");
    expect(activityTimestamp(iso(at(0, 0)), NOW)?.label).toBe("00:00");
  });

  it("names yesterday across midnight and gives older updates a date", () => {
    expect(activityTimestamp(iso(at(23, 59, 12)), at(0, 20).getTime())?.label).toBe("Yesterday 23:59");
    expect(activityTimestamp(iso(at(23, 59, 11)), NOW)?.label).toBe("11 Dec 23:59");
  });

  it("includes the year when needed and the full date, seconds and zone in the title", () => {
    const stamp = activityTimestamp(iso(new Date(2025, 11, 31, 9, 0)), NOW);
    expect(stamp?.label).toBe("31 Dec 2025 09:00");
    expect(stamp?.title).toMatch(/^31 December 2025.*09:00:00 .+$/);
  });

  it("uses three-letter months for older dates, including September", () => {
    expect(activityTimestamp(iso(new Date(2026, 8, 5, 9, 0)), NOW)?.label).toBe("5 Sep 09:00");
  });

  it("keeps local dates and times across DST and distinguishes future dates", async () => {
    vi.stubEnv("TZ", "America/New_York");
    try {
      vi.resetModules();
      const { activityTimestamp: eastern } = await import("./timeline");
      const now = Date.parse("2026-03-09T04:05:00Z");
      expect(eastern("2026-03-08T06:55:00Z", now)?.label).toBe("Yesterday 01:55");
      expect(eastern("2026-03-08T07:05:00Z", now)?.label).toBe("Yesterday 03:05");
      expect(eastern("2026-03-09T13:25:00Z", now)?.label).toBe("09:25");
      expect(eastern("2026-03-10T13:25:00Z", now)?.label).toBe("10 Mar 09:25");
    } finally {
      vi.unstubAllEnvs();
      vi.resetModules();
    }
  });

  it("does not manufacture a time when the event date is invalid", () => {
    expect(activityTimestamp("invalid", NOW)).toBeNull();
  });
});

describe("buildTimeline", () => {
  it("preserves the feed order across all runs", () => {
    const events = mockStory();
    expect(buildTimeline(events).flatMap((group) => group.events)).toEqual(events);
    expect(buildTimeline(events).slice(0, 4).map((group) => [group.taskId, group.events.length])).toEqual([
      ["T256", 1], ["T251", 3], ["T254", 1], ["T232", 3],
    ]);
  });

  it("starts a new group when another task comes between", () => {
    const events = [
      ev("post", "T1", at(12, 50), { text: "a" }),
      ev("post", "T2", at(12, 40), { text: "b" }),
      ev("post", "T1", at(12, 30), { text: "c" }),
    ];
    expect(buildTimeline(events).map((group) => group.taskId)).toEqual(["T1", "T2", "T1"]);
  });

  it("keeps room events (no task) together under the board", () => {
    const events = [
      ev("post", null, at(12, 50), { text: "a" }),
      ev("post", null, at(12, 40), { text: "b" }),
      ev("post", "T1", at(12, 30), { text: "c" }),
    ];
    expect(buildTimeline(events).map((group) => [group.taskId, group.events.length])).toEqual([[null, 2], ["T1", 1]]);
  });

  it("keeps one task's consecutive updates together across days", () => {
    const events = [ev("post", "T1", at(12, 30), { text: "a" }), ev("post", "T1", at(11, 30, 12), { text: "b" })];
    expect(buildTimeline(events).map((group) => group.events)).toEqual([events]);
  });

  it("keeps the newest event first inside a group", () => {
    const t251 = buildTimeline(mockStory())[1];
    expect(t251?.events.map((event) => event.type)).toEqual(["verdict", "review.request", "post"]);
  });

  it("gives runs unique keys even when the feed's times step backwards", () => {
    const events = [ev("post", "T1", at(12, 50), { text: "a" }), ev("post", "T2", at(11, 0), { text: "b" }), ev("post", "T3", at(12, 55), { text: "c" })];
    const keys = buildTimeline(events).map((group) => group.key);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("returns no groups for no events", () => {
    expect(buildTimeline([])).toEqual([]);
  });
});

describe("grouping across a page boundary", () => {
  const page1 = [ev("post", "T9", at(12, 50), { text: "a" }), ev("post", "T7", at(12, 45), { text: "b" })];
  const page2 = [ev("post", "T7", at(12, 40), { text: "c" }), ev("post", "T7", at(12, 35), { text: "d" })];

  it("joins the run when the next page continues the same task", () => {
    expect(buildTimeline(mergePages([page1, page2])).map((group) => [group.taskId, group.events.length])).toEqual([["T9", 1], ["T7", 3]]);
  });

  it("joins the run across both a day and a page boundary", () => {
    const older = [ev("post", "T7", at(11, 40, 12), { text: "c" })];
    expect(buildTimeline(mergePages([page1, older])).map((group) => group.events.length)).toEqual([1, 2]);
  });

  it("keeps a group's key when newer events arrive on top", () => {
    const before = buildTimeline(mergePages([page1, page2]))[1]?.key;
    const fresh = [ev("post", "T9", at(12, 55), { text: "new" })];
    const after = buildTimeline(mergePages([fresh, page1, page2]))[1]?.key;
    expect(before).toBeDefined();
    expect(after).toBe(before);
  });
});

describe("keepKeys", () => {
  const page1 = [ev("post", "T9", at(12, 50), { text: "a" }), ev("post", "T7", at(12, 45), { text: "b" })];
  const page2 = [ev("post", "T7", at(12, 40), { text: "c" }), ev("post", "T7", at(12, 35), { text: "d" })];
  const keysOf = (groups: ReturnType<typeof buildTimeline>) => groups.map((group) => group.key);

  it("keeps the key of a group that grows on top", () => {
    const first = keepKeys(buildTimeline(page1), new Map());
    const fresh = [ev("post", "T9", at(12, 55), { text: "new" })];
    const next = keepKeys(buildTimeline(mergePages([fresh, page1])), first.memory);
    expect(next.groups[0]?.events).toHaveLength(2);
    expect(keysOf(next.groups)).toEqual(keysOf(first.groups));
  });

  it("keeps the key of a group that grows from an older page", () => {
    const first = keepKeys(buildTimeline(page1), new Map());
    const next = keepKeys(buildTimeline(mergePages([page1, page2])), first.memory);
    expect(next.groups[1]?.events).toHaveLength(3);
    expect(keysOf(next.groups)).toEqual(keysOf(first.groups));
  });

  it("gives a fresh key to the second half of a run that split", () => {
    const run = [ev("post", "T7", at(12, 20), { text: "a" }), ev("post", "T7", at(11, 50), { text: "b" })];
    const first = keepKeys(buildTimeline(run), new Map());
    expect(keysOf(first.groups)).toHaveLength(1);
    const between = ev("post", "T5", at(12, 10), { text: "another task" });
    const later = keepKeys(buildTimeline([run[0]!, between, run[1]!]), first.memory);
    const keys = keysOf(later.groups);
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(3);
    expect(keys).toContain(keysOf(first.groups)[0]);
  });

  it("remembers only the events it was given", () => {
    const first = keepKeys(buildTimeline(mergePages([page1, page2])), new Map());
    const next = keepKeys(buildTimeline(page1), first.memory);
    expect(next.memory.size).toBe(page1.length);
  });
});

describe("mergePages", () => {
  it("drops events repeated in an overlapping page and keeps order", () => {
    const a = ev("post", "T1", at(12, 50), { text: "a" });
    const b = ev("post", "T1", at(12, 40), { text: "b" });
    const c = ev("post", "T1", at(12, 30), { text: "c" });
    expect(mergePages([[a, b], [b, c]]).map((event) => event.id)).toEqual([a.id, b.id, c.id]);
  });
});

describe("isOpen and toggleGroup", () => {
  it("opens a group and keeps it open when it grows on either end", () => {
    const events = [ev("post", "T1", at(12, 50), { text: "a" }), ev("post", "T1", at(12, 40), { text: "b" })];
    const [group] = buildTimeline(events);
    if (group === undefined) throw new Error("no group");
    const opened = toggleGroup(group, new Set());
    expect(isOpen(group, opened)).toBe(true);
    const grown = buildTimeline([ev("post", "T1", at(12, 55), { text: "new" }), ...events, ev("post", "T1", at(12, 30), { text: "old" })])[0];
    if (grown === undefined) throw new Error("no group");
    expect(isOpen(grown, opened)).toBe(true);
    expect(isOpen(grown, toggleGroup(grown, opened))).toBe(false);
  });
});

describe("eventLine", () => {
  const line = (type: Parameters<typeof ev>[0], payload: Record<string, unknown> = {}, task: string | null = "T1") =>
    eventLine(ev(type, task, at(12, 0), payload));

  it("says what happened, with the SHA for commits", () => {
    expect(line("claim")).toEqual({ verb: "claimed it", sha: null, text: null });
    expect(line("task.done", { merged_commit: "5d0e3b8f11" })).toEqual({ verb: "merged", sha: "5d0e3b8f11", text: null });
    expect(line("task.done", { merged_commit: null })).toEqual({ verb: "closed it without a merge", sha: null, text: null });
    expect(line("verdict", { result: "pass", commit: "a1c94e7d0b", text: "ok" })).toEqual({ verb: "passed review on", sha: "a1c94e7d0b", text: "ok" });
    expect(line("verdict", { result: "findings", commit: "a1c94e7d0b", text: "two" })).toMatchObject({ verb: "sent findings on", sha: "a1c94e7d0b" });
    expect(line("review.request", { commit: "9b1e44c2aa" })).toMatchObject({ verb: "asked for review on", sha: "9b1e44c2aa" });
    expect(line("pr.opened", { head: "77aa00bb11", url: "https://example.test/pr/1" })).toMatchObject({ verb: "opened a PR on", sha: "77aa00bb11" });
  });

  it("says whose review was taken back, and why", () => {
    const payload = { request: "e-5", commit: "9b1e44c2aa", reason: "One more fix first.", parked: false };
    expect(line("review.withdraw", payload)).toEqual({ verb: "took the review of", sha: "9b1e44c2aa", after: "back", text: "One more fix first." });
    expect(line("review.withdraw", { ...payload, commit: "" })).toEqual({ verb: "took the review back", sha: null, text: "One more fix first." });
  });

  it("carries message text for the snippet", () => {
    expect(line("post", { text: "hello" })).toEqual({ verb: "posted", sha: null, text: "hello" });
    expect(line("decision.ask", { question: "Ship it?" })).toEqual({ verb: "asked you", sha: null, text: "Ship it?" });
    expect(line("question.ask", { question: "Which?" })).toMatchObject({ verb: "asked a question", text: "Which?" });
    expect(line("question.answer", { answer: "This" })).toMatchObject({ verb: "answered", text: "This" });
    expect(line("decision.answer", { answer: "Yes" })).toMatchObject({ verb: "answered the decision", text: "Yes" });
    expect(line("task.cancel", { reason: "Dup" })).toMatchObject({ verb: "cancelled it", text: "Dup" });
    expect(line("task.create", { text: "Brief" })).toMatchObject({ verb: "opened the task", text: "Brief" });
  });

  it("speaks of replies in a discussion", () => {
    const talk = (type: Parameters<typeof ev>[0]) => eventLine(ev(type, "T1", at(12, 0), { text: "x" }), { discussion: true }).verb;
    expect(talk("post")).toBe("replied");
    expect(talk("task.create")).toBe("opened the discussion");
    expect(talk("claim")).toBe("claimed it");
  });

  it("names system events plainly and never throws on unknown types", () => {
    expect(line("state.stale").verb).toBe("claim expired");
    expect(line("pickup").verb).toBe("picked it up");
    expect(line("takeover").verb).toBe("took it over");
    expect(line("unknown").verb).toBe("updated the task");
    expect(line("unknown", {}, null).verb).toBe("updated the board");
    expect(eventLine({ ...ev("post", "T1", at(12, 0)), type: "something.new" } as never).verb).toBe("updated the task");
  });

  it("says in plain words what every known kind did", () => {
    expect(line("claim.released").verb).toBe("gave the claim back");
    expect(line("task.move").verb).toBe("handed the task over");
    expect(line("task.own").verb).toBe("added a file to the task");
    const room = (type: Parameters<typeof ev>[0]) => line(type, {}, null).verb;
    expect(room("doc.create")).toBe("wrote a document");
    expect(room("doc.update")).toBe("changed a document");
    expect(room("doc.restore")).toBe("brought back an older version of a document");
    expect(room("doc.comment")).toBe("commented on a document");
    expect(room("doc.resolve")).toBe("settled a comment on a document");
    expect(room("doc.review.request")).toBe("asked for a review of a document");
    expect(room("doc.review.verdict")).toBe("reviewed a document");
  });

  it("names the agent an event without an author is about", () => {
    expect(line("pickup.nudge", { target: "claude-builder-30" })).toMatchObject({ about: "claude-builder-30", verb: "was reminded to pick it up" });
    expect(line("state.stale", { agent: "claude-docs" })).toMatchObject({ about: "claude-docs", verb: "'s claim expired" });
    expect(line("claim.lost", { agent: "claude-docs" })).toMatchObject({ about: "claude-docs", verb: "lost the claim" });
    expect(line("claim.lost", { replacement_agent: "codex-builder" })).toMatchObject({ about: "codex-builder", verb: "took over the claim" });
  });

  it("says who the task or the review goes to", () => {
    expect(line("task.move", { builder: "codex-builder" }).verb).toBe("handed the task over to codex-builder");
    expect(line("doc.review.request", { reviewer: "grok-4" }, null).verb).toBe("asked grok-4 for a review of a document");
  });

  it("still makes a sentence when the event holds no name", () => {
    for (const [type, verb] of [
      ["pickup.nudge", "still waits for someone to pick it up"], ["state.stale", "claim expired"], ["claim.lost", "the claim was lost"],
    ] as const) {
      const given = line(type, { target: null, agent: null });
      expect(given.verb).toBe(verb);
      expect(given.about ?? null).toBeNull();
    }
  });

  it("treats a malformed payload as empty rather than throwing", () => {
    expect(line("post", {})).toEqual({ verb: "posted", sha: null, text: null });
    expect(line("verdict", { result: "pass" })).toMatchObject({ verb: "passed review", sha: null });
  });
});

describe("factsOf", () => {
  it("reads each task's title, state, group and owner-next from the events the activity read returns", () => {
    const facts = factsOf(mockStory());
    expect(facts.get("T254")).toEqual({
      id: "T254", title: "Remember fold state per task", state: "blocked_owner", task_group: null, owner_next: true,
    });
    expect(facts.get("T232")).toMatchObject({ task_group: "discussion", owner_next: false });
    expect(facts.has("T999")).toBe(false);
  });

  it("takes the newest event's facts, so a refreshed head page wins over an older page", () => {
    const older = withFacts(ev("post", "T1", at(10, 0), { text: "a" }), { id: "T1", title: "Old", state: "blocked_owner", owner_next: true });
    const newer = withFacts(ev("post", "T1", at(12, 0), { text: "b" }), { id: "T1", title: "New", state: "building", owner_next: false });
    expect(factsOf([newer, older]).get("T1")).toMatchObject({ title: "New", state: "building", owner_next: false });
  });

  it("skips events without facts and room events", () => {
    const bare = withFacts(ev("post", "T1", at(12, 0), { text: "b" }), null);
    const known = withFacts(ev("post", "T1", at(10, 0), { text: "a" }), { id: "T1", title: "Known", state: "ready", owner_next: false });
    const facts = factsOf([ev("post", null, at(12, 30), { text: "room" }), bare, known]);
    expect([...facts.keys()]).toEqual(["T1"]);
    expect(facts.get("T1")?.title).toBe("Known");
  });

  it("reads a missing owner-next as false and a missing title as blank", () => {
    const event = { ...ev("claim", "T2", at(12, 0)), task_state: "building", task_title: null, owner_next: null } as never;
    expect(factsOf([event]).get("T2")).toEqual({ id: "T2", title: "", state: "building", task_group: null, owner_next: false });
  });
});
