import { describe, expect, it } from "vitest";
import { BUSY, LANE, NOW, task } from "./fixtures";
import { age, filterFrom, laneSections, rowFacts, type LaneGroup } from "./model";

const ctx = { now: NOW };

describe("laneSections", () => {
  it("puts the groups in lane order whatever order the read gives", () => {
    const keys = laneSections([...LANE].reverse()).map((section) => section.key);
    expect(keys).toEqual(["needs_you", "stuck", "in_motion", "discussions", "ready", "merged_today"]);
  });

  it("bounds every preview: 5, 3, 5, 3, 5, 5, even when the read sends more", () => {
    const shown = Object.fromEntries(laneSections(BUSY).map((section) => [section.key, section.rows.length]));
    expect(shown).toEqual({ needs_you: 5, stuck: 3, in_motion: 5, discussions: 3, ready: 5, merged_today: 5 });
  });

  it("keeps the exact count from the read, never the number of rows", () => {
    const motion = laneSections(BUSY).find((section) => section.key === "in_motion");
    expect(motion?.count).toBe(38);
    expect(motion?.rows).toHaveLength(5);
  });

  it("hides Stuck and Discussions at zero, keeps the others, and treats a missing group as zero", () => {
    const groups: LaneGroup[] = [{ key: "needs_you", count: 0, preview: [] }, { key: "stuck", count: 0, preview: [] }];
    const keys = laneSections(groups).map((section) => section.key);
    expect(keys).toEqual(["needs_you", "in_motion", "ready", "merged_today"]);
    expect(laneSections(groups).every((section) => section.count === 0)).toBe(true);
  });

  it("folds Ready to claim and Merged today by default and links each group to its All tasks filter", () => {
    const sections = laneSections(LANE);
    expect(sections.filter((section) => section.folded).map((section) => section.key)).toEqual(["ready", "merged_today"]);
    expect(Object.fromEntries(sections.map((section) => [section.key, section.filter]))).toEqual({
      needs_you: "needs_you", stuck: "stuck", in_motion: "in_motion", discussions: "discussions", ready: "ready", merged_today: "done",
    });
    expect(sections.map((section) => section.label)).toEqual(["Needs you", "Stuck", "In motion", "Discussions", "Ready to claim", "Merged today"]);
  });

  it("ignores a group key the lane does not know", () => {
    const odd = [...LANE, { key: "archived", count: 4, preview: [] }] as unknown as LaneGroup[];
    expect(laneSections(odd)).toHaveLength(6);
  });
});

describe("rowFacts", () => {
  it("an owner decision row asks you and shows its task number", () => {
    expect(rowFacts("needs_you", LANE[0]!.preview[0]!, ctx)).toEqual({ kind: "ask", meta: "Asks you", id: "T254", age: "8m" });
  });

  it("only owner_next makes a row ask you: a Needs you row without it reads as work in motion", () => {
    const asked = task("T7", "x", "building", 1, { builder: "codex-builder", owner_next: true });
    expect(rowFacts("in_motion", asked, ctx)).toMatchObject({ kind: "ask", meta: "Asks you", id: "T7" });
    const notAsked = task("T8", "x", "building", 1, { builder: "codex-builder", owner_next: false });
    expect(rowFacts("needs_you", notAsked, ctx)).toMatchObject({ kind: "glyph", meta: "codex-builder building", id: null });
  });

  it("a task that passed review waits for the owner to merge, and names itself", () => {
    const merge = task("T7", "x", "passed_review", 4, { reviewer: "codex-coordinator", owner_next: false });
    expect(rowFacts("needs_you", merge, ctx)).toEqual({ kind: "glyph", meta: "Ready to merge", id: "T7", age: "4m" });
  });

  it("a stuck row names the expired claim, never a silent-since time it cannot know", () => {
    expect(rowFacts("stuck", LANE[1]!.preview[0]!, ctx)).toMatchObject({ kind: "stuck", meta: "codex-builder's claim expired", id: null, age: "3h" });
    expect(rowFacts("stuck", task("T9", "x", "stale", 1), ctx).meta).toBe("Claim expired");
  });

  it("an in-motion row says who acts and how", () => {
    const at = (state: Parameters<typeof task>[2], extra = {}) => rowFacts("in_motion", task("T1", "x", state, 1, extra), ctx).meta;
    expect(at("building", { builder: "codex-builder" })).toBe("codex-builder building");
    expect(at("fixing", { builder: "codex-builder" })).toBe("codex-builder fixing");
    expect(at("in_review", { reviewer: "claude-lead", review_picked_up_at: "2026-12-13T12:50:00Z" })).toBe("claude-lead reviewing");
    expect(at("building")).toBe("Building");
    expect(at("in_review")).toBe("In review");
    expect(rowFacts("in_motion", task("T1", "x", "building", 1), ctx)).toMatchObject({ kind: "glyph", id: null });
  });

  it("says \"reviewing\" only once the reviewer has picked the request up, whatever else the reviewer does", () => {
    const at = (extra = {}) => rowFacts("in_motion", task("T1", "x", "in_review", 1, { reviewer: "claude-lead", ...extra }), ctx).meta;
    const slot = { agent: "claude-lead", phrase: "running the suite", source: "slot", freshness: "active", since: null } as const;
    expect(at({ review_picked_up_at: null })).toBe("Review requested · waiting for claude-lead");
    expect(at({ review_picked_up_at: null, activity: [slot] })).toBe("Review requested · waiting for claude-lead");
    expect(at({ review_picked_up_at: "2026-12-13T12:50:00Z", activity: [] })).toBe("claude-lead reviewing");
    // A board that does not say it has not said that the review began.
    expect(at()).toBe("Review requested · waiting for claude-lead");
  });

  it("discussion, ready and merged rows show the task number", () => {
    expect(rowFacts("discussions", LANE[3]!.preview[0]!, ctx)).toMatchObject({ kind: "talk", meta: "", id: "T232" });
    expect(rowFacts("ready", LANE[4]!.preview[0]!, ctx)).toMatchObject({ kind: "glyph", meta: "", id: "T255", age: "40m" });
    expect(rowFacts("merged_today", task("T250", "x", "done", 52), ctx)).toMatchObject({ kind: "merged", meta: "", id: "T250", age: "52m" });
  });

  it("a merged row names its merged commit instead of its number, when the board recorded one", () => {
    expect(rowFacts("merged_today", LANE[5]!.preview[0]!, ctx)).toMatchObject({ kind: "merged", meta: "", id: null, age: "52m", commit: "9b31e06d4c2a17f0b8e3a5c6d7e8f9a0b1c2d3e4" });
  });
});

describe("age", () => {
  it("is short: now, minutes, hours, days", () => {
    const back = (ms: number) => new Date(NOW.getTime() - ms).toISOString();
    expect(age(back(20_000), NOW)).toBe("now");
    expect(age(back(4 * 60_000), NOW)).toBe("4m");
    expect(age(back(59 * 60_000), NOW)).toBe("59m");
    expect(age(back(3 * 3_600_000), NOW)).toBe("3h");
    expect(age(back(50 * 3_600_000), NOW)).toBe("2d");
  });

  it("is empty for a missing or unreadable time, and never negative", () => {
    expect(age(null, NOW)).toBe("");
    expect(age("not a date", NOW)).toBe("");
    expect(age(new Date(NOW.getTime() + 60_000).toISOString(), NOW)).toBe("now");
  });
});

describe("filterFrom", () => {
  it("reads only a known All tasks group from the view query", () => {
    expect(filterFrom("group=stuck&q=x")).toBe("stuck");
    expect(filterFrom("q=x&group=needs_you")).toBe("needs_you");
    expect(filterFrom("group=merged_today")).toBeNull();
    expect(filterFrom("group=")).toBeNull();
    expect(filterFrom(null)).toBeNull();
  });
});
