import { describe, expect, it } from "vitest";
import { at, ev, mockStory, NOW, withFacts } from "./fixtures";
import {
  ageLabel, buildTimeline, chapterOf, eventLine, factsOf, isOpen, keepKeys, mergePages, toggleGroup,
} from "./timeline";

const iso = (date: Date) => date.toISOString();

describe("chapterOf", () => {
  it("puts the last 60 minutes in Now", () => {
    expect(chapterOf(iso(at(12, 1)), NOW).kind).toBe("now");
    expect(chapterOf(iso(at(13, 0)), NOW).kind).toBe("now");
    expect(chapterOf(iso(at(12, 0)), NOW).kind).toBe("today");
  });

  it("treats a timestamp from the future as Now", () => {
    expect(chapterOf(iso(at(13, 5)), NOW).kind).toBe("now");
  });

  it("names Earlier today, Yesterday and then the date", () => {
    expect(chapterOf(iso(at(0, 1)), NOW)).toMatchObject({ kind: "today", label: "Earlier today" });
    expect(chapterOf(iso(at(23, 59, 12)), NOW)).toMatchObject({ kind: "yesterday", label: "Yesterday" });
    expect(chapterOf(iso(at(0, 0, 12)), NOW)).toMatchObject({ kind: "yesterday" });
    expect(chapterOf(iso(at(23, 59, 11)), NOW)).toMatchObject({ kind: "date", label: "Friday 11 December" });
  });

  it("adds the year only for another year", () => {
    expect(chapterOf(iso(new Date(2025, 11, 31, 9, 0)), NOW).label).toBe("Wednesday 31 December 2025");
  });

  it("keeps Now across midnight, then falls back to Yesterday", () => {
    const justAfterMidnight = at(0, 20).getTime();
    expect(chapterOf(iso(at(23, 50, 12)), justAfterMidnight).kind).toBe("now");
    expect(chapterOf(iso(at(23, 10, 12)), justAfterMidnight).kind).toBe("yesterday");
  });

  it("gives each chapter a stable key", () => {
    expect(chapterOf(iso(at(9, 0)), NOW).key).toBe("today");
    expect(chapterOf(iso(at(9, 0, 10)), NOW).key).toBe("2026-12-10");
  });
});

describe("buildTimeline", () => {
  it("builds the mock's chapters in order", () => {
    const chapters = buildTimeline(mockStory(), NOW);
    expect(chapters.map((chapter) => chapter.label)).toEqual(["Now", "Earlier today", "Yesterday", "Thursday 10 December"]);
  });

  it("shows a time range for Now and Earlier today, and the date for Yesterday", () => {
    const [now, today, yesterday, older] = buildTimeline(mockStory(), NOW);
    expect(now?.detail).toBe("12:40 to 12:58");
    expect(today?.detail).toBe("09:40 to 11:52");
    expect(yesterday?.detail).toBe("Saturday 12 December");
    expect(older?.detail).toBeNull();
  });

  it("shows one time when a chapter has a single moment", () => {
    const [chapter] = buildTimeline([ev("post", "T1", at(12, 30), { text: "x" })], NOW);
    expect(chapter?.detail).toBe("12:30");
  });

  it("groups consecutive events of one task under one header", () => {
    const [now] = buildTimeline(mockStory(), NOW);
    expect(now?.groups.map((group) => [group.taskId, group.events.length])).toEqual([
      ["T256", 1], ["T251", 3], ["T254", 1], ["T232", 3],
    ]);
  });

  it("starts a new group when another task comes between", () => {
    const events = [
      ev("post", "T1", at(12, 50), { text: "a" }),
      ev("post", "T2", at(12, 40), { text: "b" }),
      ev("post", "T1", at(12, 30), { text: "c" }),
    ];
    const [chapter] = buildTimeline(events, NOW);
    expect(chapter?.groups.map((group) => group.taskId)).toEqual(["T1", "T2", "T1"]);
  });

  it("keeps room events (no task) together under the board", () => {
    const events = [
      ev("post", null, at(12, 50), { text: "a" }),
      ev("post", null, at(12, 40), { text: "b" }),
      ev("post", "T1", at(12, 30), { text: "c" }),
    ];
    const [chapter] = buildTimeline(events, NOW);
    expect(chapter?.groups.map((group) => [group.taskId, group.events.length])).toEqual([[null, 2], ["T1", 1]]);
  });

  it("splits one task's run where the chapter changes", () => {
    const events = [ev("post", "T1", at(12, 30), { text: "a" }), ev("post", "T1", at(11, 30), { text: "b" })];
    const chapters = buildTimeline(events, NOW);
    expect(chapters.map((chapter) => chapter.groups.length)).toEqual([1, 1]);
  });

  it("keeps the newest event first inside a group", () => {
    const [now] = buildTimeline(mockStory(), NOW);
    const t251 = now?.groups[1];
    expect(t251?.events.map((event) => event.type)).toEqual(["verdict", "review.request", "post"]);
  });

  it("gives chapters unique keys even when the feed's times step backwards", () => {
    const events = [ev("post", "T1", at(12, 50), { text: "a" }), ev("post", "T2", at(11, 0), { text: "b" }), ev("post", "T3", at(12, 55), { text: "c" })];
    const keys = buildTimeline(events, NOW).map((chapter) => chapter.key);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("returns no chapters for no events", () => {
    expect(buildTimeline([], NOW)).toEqual([]);
  });
});

describe("grouping across a page boundary", () => {
  const page1 = [ev("post", "T9", at(12, 50), { text: "a" }), ev("post", "T7", at(12, 45), { text: "b" })];
  const page2 = [ev("post", "T7", at(12, 40), { text: "c" }), ev("post", "T7", at(12, 35), { text: "d" })];

  it("joins the run when the next page continues the same task and chapter", () => {
    const [chapter] = buildTimeline(mergePages([page1, page2]), NOW);
    expect(chapter?.groups.map((group) => [group.taskId, group.events.length])).toEqual([["T9", 1], ["T7", 3]]);
  });

  it("does not join across a chapter change at the boundary", () => {
    const older = [ev("post", "T7", at(11, 40), { text: "c" })];
    const chapters = buildTimeline(mergePages([page1, older]), NOW);
    expect(chapters.map((chapter) => chapter.groups.at(-1)?.events.length)).toEqual([1, 1]);
  });

  it("keeps a group's key when newer events arrive on top", () => {
    const before = buildTimeline(mergePages([page1, page2]), NOW)[0]?.groups[1]?.key;
    const fresh = [ev("post", "T9", at(12, 55), { text: "new" })];
    const after = buildTimeline(mergePages([fresh, page1, page2]), NOW)[0]?.groups[1]?.key;
    expect(before).toBeDefined();
    expect(after).toBe(before);
  });
});

describe("keepKeys", () => {
  const page1 = [ev("post", "T9", at(12, 50), { text: "a" }), ev("post", "T7", at(12, 45), { text: "b" })];
  const page2 = [ev("post", "T7", at(12, 40), { text: "c" }), ev("post", "T7", at(12, 35), { text: "d" })];
  const keysOf = (chapters: ReturnType<typeof buildTimeline>) => chapters.flatMap((chapter) => chapter.groups.map((group) => group.key));

  it("keeps the key of a group that grows on top", () => {
    const first = keepKeys(buildTimeline(page1, NOW), new Map());
    const fresh = [ev("post", "T9", at(12, 55), { text: "new" })];
    const next = keepKeys(buildTimeline(mergePages([fresh, page1]), NOW), first.memory);
    expect(next.chapters[0]?.groups[0]?.events).toHaveLength(2);
    expect(keysOf(next.chapters)).toEqual(keysOf(first.chapters));
  });

  it("keeps the key of a group that grows from an older page", () => {
    const first = keepKeys(buildTimeline(page1, NOW), new Map());
    const next = keepKeys(buildTimeline(mergePages([page1, page2]), NOW), first.memory);
    expect(next.chapters[0]?.groups[1]?.events).toHaveLength(3);
    expect(keysOf(next.chapters)).toEqual(keysOf(first.chapters));
  });

  it("gives a fresh key to the second half of a run that split", () => {
    const run = [ev("post", "T7", at(12, 20), { text: "a" }), ev("post", "T7", at(11, 50), { text: "b" })];
    const first = keepKeys(buildTimeline(run, at(12, 30).getTime()), new Map());
    expect(keysOf(first.chapters)).toHaveLength(1);
    const later = keepKeys(buildTimeline(run, NOW), first.memory);
    const keys = keysOf(later.chapters);
    expect(keys).toHaveLength(2);
    expect(new Set(keys).size).toBe(2);
    expect(keys).toContain(keysOf(first.chapters)[0]);
  });

  it("remembers only the events it was given", () => {
    const first = keepKeys(buildTimeline(mergePages([page1, page2]), NOW), new Map());
    const next = keepKeys(buildTimeline(page1, NOW), first.memory);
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
    const [group] = buildTimeline(events, NOW)[0]?.groups ?? [];
    if (group === undefined) throw new Error("no group");
    const opened = toggleGroup(group, new Set());
    expect(isOpen(group, opened)).toBe(true);
    const grown = buildTimeline([ev("post", "T1", at(12, 55), { text: "new" }), ...events, ev("post", "T1", at(12, 30), { text: "old" })], NOW)[0]?.groups[0];
    if (grown === undefined) throw new Error("no group");
    expect(isOpen(grown, opened)).toBe(true);
    expect(isOpen(grown, toggleGroup(grown, opened))).toBe(false);
  });
});

describe("ageLabel", () => {
  it("is relative today and a clock time before today", () => {
    expect(ageLabel(iso(at(12, 59, 13)), NOW)).toBe("1m");
    expect(ageLabel(iso(new Date(NOW - 20_000)), NOW)).toBe("now");
    expect(ageLabel(iso(at(12, 58)), NOW)).toBe("2m");
    expect(ageLabel(iso(at(11, 52)), NOW)).toBe("1h");
    expect(ageLabel(iso(at(9, 58)), NOW)).toBe("3h");
    expect(ageLabel(iso(at(18, 40, 12)), NOW)).toBe("18:40");
    expect(ageLabel(iso(at(13, 5)), NOW)).toBe("now");
  });
});

describe("eventLine", () => {
  const line = (type: Parameters<typeof ev>[0], payload: Record<string, unknown> = {}, task: string | null = "T1") =>
    eventLine(ev(type, task, at(12, 0), payload));

  it("says what happened, with the SHA for commits", () => {
    expect(line("claim")).toEqual({ verb: "claimed it", sha: null, text: null });
    expect(line("task.done", { merged_commit: "5d0e3b8f11" })).toEqual({ verb: "merged", sha: "5d0e3b8", text: null });
    expect(line("task.done", { merged_commit: null })).toEqual({ verb: "closed it without a merge", sha: null, text: null });
    expect(line("verdict", { result: "pass", commit: "a1c94e7d0b", text: "ok" })).toEqual({ verb: "passed review on", sha: "a1c94e7", text: "ok" });
    expect(line("verdict", { result: "findings", commit: "a1c94e7d0b", text: "two" })).toMatchObject({ verb: "sent findings on", sha: "a1c94e7" });
    expect(line("review.request", { commit: "9b1e44c2aa" })).toMatchObject({ verb: "asked for review on", sha: "9b1e44c" });
    expect(line("pr.opened", { head: "77aa00bb11", url: "https://example.test/pr/1" })).toMatchObject({ verb: "opened a PR on", sha: "77aa00b" });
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
    expect(line("unknown").verb).toBe("updated it");
    expect(eventLine({ ...ev("post", "T1", at(12, 0)), type: "something.new" } as never).verb).toBe("updated it");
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
