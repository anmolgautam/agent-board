import { describe, expect, it } from "vitest";
import type { TaskSummary } from "../../data";
import { ageLabel, people, rowKind, rowTitle, shortSha, stateWord } from "./rows";

const base: TaskSummary = {
  board: "web", builder: null, id: "T1", latest_event_at: null, latest_event_id: null, reviewer: null, state: "ready", title: "x",
};
const t = (extra: Partial<TaskSummary>): TaskSummary => ({ ...base, ...extra });

describe("stateWord", () => {
  it.each([
    ["ready", "Ready", "plain"],
    ["building", "Build", "plain"],
    ["fixing", "Fixing", "plain"],
    ["in_review", "Review", "plain"],
    ["passed_review", "Ready to merge", "plain"],
    ["blocked_owner", "Blocked", "plain"],
    ["stale", "Claim expired", "stuck"],
    ["cancelled", "Cancelled", "muted"],
  ] as const)("%s reads %s", (state, word, tone) => {
    expect(stateWord(t({ state }))).toEqual({ word, tone });
  });

  it("says Merged for a done task with a merge commit and Closed without one", () => {
    expect(stateWord(t({ state: "done", merged_commit: "9b31e06aa" }))).toEqual({ word: "Merged", tone: "muted" });
    expect(stateWord(t({ state: "done", merged_commit: null }))).toEqual({ word: "Closed", tone: "muted" });
    expect(stateWord(t({ state: "done" }))).toEqual({ word: "Closed", tone: "muted" });
  });

  it("says Asks you in the owner colour only when the read says the owner is next", () => {
    expect(stateWord(t({ state: "blocked_owner", owner_next: true }))).toEqual({ word: "Asks you", tone: "owner" });
    expect(stateWord(t({ state: "blocked_owner", owner_next: false }))).toEqual({ word: "Blocked", tone: "plain" });
    expect(stateWord(t({ state: "blocked_owner" }))).toEqual({ word: "Blocked", tone: "plain" });
    expect(stateWord(t({ state: "in_review", owner_next: true }))).toEqual({ word: "Asks you", tone: "owner" });
  });

  it("says Discussion for an open discussion, but owner and stuck states still win", () => {
    expect(stateWord(t({ state: "building", task_group: "discussion" }))).toEqual({ word: "Discussion", tone: "plain" });
    expect(stateWord(t({ state: "building", task_group: "discussion", owner_next: true })).tone).toBe("owner");
    expect(stateWord(t({ state: "blocked_owner", task_group: "discussion" })).word).toBe("Blocked");
    expect(stateWord(t({ state: "stale", task_group: "discussion" })).word).toBe("Claim expired");
    expect(stateWord(t({ state: "done", task_group: "discussion" })).word).toBe("Closed");
  });
});

describe("rowKind", () => {
  it("marks done and cancelled rows", () => {
    expect(rowKind(t({ state: "done" }))).toBe("done");
    expect(rowKind(t({ state: "cancelled" }))).toBe("cancelled");
    expect(rowKind(t({ state: "stale" }))).toBe("open");
  });
});

describe("rowTitle", () => {
  it("falls back to the task ID when the title is blank", () => {
    expect(rowTitle(t({ title: "Fold briefs" }))).toBe("Fold briefs");
    expect(rowTitle(t({ id: "T7", title: "   " }))).toBe("T7");
    expect(rowTitle(t({ id: "T7", title: "" }))).toBe("T7");
  });
});

describe("people", () => {
  it("lists builder then reviewer once each", () => {
    expect(people(t({ builder: "grok-builder", reviewer: "codex-coordinator" }))).toEqual(["grok-builder", "codex-coordinator"]);
    expect(people(t({ builder: "a", reviewer: "a" }))).toEqual(["a"]);
    expect(people(t({}))).toEqual([]);
  });
});

describe("shortSha", () => {
  it("shows seven characters", () => {
    expect(shortSha("9b31e06aa8c1")).toBe("9b31e06");
    expect(shortSha(null)).toBe("");
    expect(shortSha(undefined)).toBe("");
  });
});

describe("ageLabel", () => {
  const now = new Date("2026-12-13T13:00:00Z");
  it.each([
    ["2026-12-13T12:59:40Z", "now"],
    ["2026-12-13T12:58:00Z", "2m"],
    ["2026-12-13T09:00:00Z", "4h"],
    ["2026-12-12T12:00:00Z", "1d"],
    ["2026-12-07T13:00:00Z", "6d"],
    ["2026-11-03T10:00:00Z", "3 Nov"],
    ["2025-11-03T10:00:00Z", "2025"],
    ["2026-12-13T13:05:00Z", "now"],
  ])("%s is %s", (iso, label) => {
    expect(ageLabel(iso, now)).toBe(label);
  });

  it("is empty with no time or a broken one", () => {
    expect(ageLabel(null, now)).toBe("");
    expect(ageLabel("not a date", now)).toBe("");
  });
});
