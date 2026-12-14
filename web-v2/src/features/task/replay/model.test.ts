import { describe, expect, it } from "vitest";
import type { ReviewTrail } from "../api-types";
import type { BoardEvent } from "../types";
import { buildReplay } from "./model";

const T0 = Date.parse("2026-12-13T09:02:00Z");
const at = (minutes: number) => new Date(T0 + minutes * 60_000).toISOString();

/** The sample story: brief, claim, note, review, findings, fix, review, findings, fix, review, pass, owner ask, approved, merge. */
function story(): BoardEvent[] {
  return [
    { id: "e-1", type: "created", at: at(0), author: "claude-lead", text: "Brief." },
    { id: "e-2", type: "claim", at: at(9), author: "codex-builder", text: "Claimed the task." },
    { id: "e-3", type: "post", at: at(46), author: "codex-builder", text: "Backoff is in." },
    { id: "e-4", type: "review_request", at: at(78), author: "codex-builder", sha: "3f9a0c1aaaa", text: "Sent for review." },
    { id: "e-5", type: "review_verdict", at: at(99), author: "claude-reviewer", cause: "e-4", verdict: "findings", sha: "3f9a0c1aaaa", text: "Two issues." },
    { id: "e-6", type: "review_request", at: at(143), author: "codex-builder", cause: "e-5", sha: "8be21d4bbbb", text: "Sent for review." },
    { id: "e-7", type: "review_verdict", at: at(160), author: "claude-reviewer", cause: "e-6", verdict: "findings", sha: "8be21d4bbbb", text: "One issue." },
    { id: "e-8", type: "review_request", at: at(208), author: "codex-builder", cause: "e-7", sha: "5c77e02cccc", text: "Sent for review." },
    { id: "e-9", type: "review_verdict", at: at(230), author: "claude-reviewer", cause: "e-8", verdict: "pass", sha: "5c77e02cccc", text: "Passed." },
    { id: "e-10", type: "ask", at: at(233), author: "claude-lead", ref: "D-1", toOwner: true, text: "Approve the merge?" },
    { id: "e-11", type: "answer", at: at(258), author: "claude-lead", cause: "e-10", ref: "D-1", text: "Approved." },
    { id: "e-12", type: "merge", at: at(262), author: "claude-lead", sha: "9d1e6a0dddd", text: "Merged." },
  ];
}

describe("buildReplay", () => {
  it("makes one step per story event, in order, and leaves status chatter out", () => {
    const events = story();
    events.splice(2, 0, { id: "e-2b", type: "status", at: at(20), author: "board", label: "pickup", text: "pickup" });
    const replay = buildReplay(events, null);
    expect(replay.steps.map((step) => step.eventId)).toEqual(["e-1", "e-2", "e-3", "e-4", "e-5", "e-6", "e-7", "e-8", "e-9", "e-10", "e-11", "e-12"]);
    expect(replay.steps.map((step) => step.eventIndex)).toEqual([0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
    expect(replay.omitted).toBe(0);
    expect(replay.startAt).toBe(at(0));
  });

  it("colours a step for status only: findings, pass, owner and the merge", () => {
    const tones = buildReplay(story(), null).steps.map((step) => step.tone);
    expect(tones).toEqual(["n", "n", "n", "n", "find", "n", "find", "n", "pass", "you", "you", "done"]);
  });

  it("words the state at each step and counts the review round", () => {
    const words = buildReplay(story(), null).steps.map((step) => step.word);
    expect(words).toEqual([
      "Ready", "Building", "Building", "In review, round 1", "Fixing", "In review, round 2", "Fixing",
      "In review, round 3", "Passed review", "Waiting on you", "Answered", "Merged",
    ]);
  });

  it("rebuilds the rail counters as of each step, with no commit counts", () => {
    const steps = buildReplay(story(), null).steps;
    expect(steps[2]).toMatchObject({ head: null, round: 0, found: 0, fixed: 0, main: null });
    expect(steps[3]).toMatchObject({ head: "3f9a0c1", round: 1 });
    expect(steps[4]).toMatchObject({ found: 1, fixed: 0, outcomes: ["find"] });
    expect(steps[5]).toMatchObject({ head: "8be21d4", round: 2, found: 1, fixed: 1 });
    expect(steps[8]).toMatchObject({ round: 3, found: 2, fixed: 2, outcomes: ["find", "find", "pass"] });
    expect(steps[11]).toMatchObject({ main: "9d1e6a0", head: "5c77e02" });
    expect("commits" in steps[0]).toBe(false);
  });

  it("says in one line what happened, with commits kept apart as mono segments", () => {
    const steps = buildReplay(story(), null).steps;
    expect(steps[0].line).toEqual([{ text: "claude-lead opened the task" }]);
    expect(steps[3].line).toEqual([{ text: "Review requested on " }, { text: "3f9a0c1", mono: true }]);
    expect(steps[8].line).toEqual([{ text: "claude-reviewer passed " }, { text: "5c77e02", mono: true }]);
    expect(steps[11].line).toEqual([{ text: "claude-lead merged it as " }, { text: "9d1e6a0", mono: true }]);
  });

  it("adds the reviewer and the findings excerpt from the review trail", () => {
    const trail: ReviewTrail = {
      truncated: false,
      landing: { status: "exact", pass_event_id: "e-9", close_event_id: "e-12", reviewed_commit: "5c77e02cccc", merged_commit: "9d1e6a0dddd" },
      rounds: [
        { request_event_id: "e-4", requested_commit: "3f9a0c1aaaa", reviewer: "claude-reviewer", outcome: "findings", outcome_event_id: "e-5", findings_excerpt: "Backoff never resets after a good message.", fix_request_event_id: "e-6", fix_commit: "8be21d4bbbb" },
      ],
    };
    const steps = buildReplay(story(), trail).steps;
    expect(steps[3].line.map((part) => part.text).join("")).toBe("Review requested on 3f9a0c1 from claude-reviewer");
    expect(steps[4].line.map((part) => part.text).join("")).toBe("claude-reviewer found issues on 3f9a0c1: Backoff never resets after a good message.");
  });

  it("marks one band per review round, from its request to the step before the next round", () => {
    const { bands } = buildReplay(story(), null);
    expect(bands).toEqual([
      { round: 1, from: 3, to: 4 },
      { round: 2, from: 5, to: 6 },
      { round: 3, from: 7, to: 8 },
    ]);
  });

  it("keeps the last steps past the cap and says how many it left out", () => {
    const events: BoardEvent[] = [{ id: "e-1", type: "created", at: at(0), author: "a", text: "x" }];
    for (let index = 2; index <= 520; index++) events.push({ id: `e-${index}`, type: "post", at: at(index), author: "a", text: "x" });
    const replay = buildReplay(events, null);
    expect(replay.steps).toHaveLength(500);
    expect(replay.omitted).toBe(20);
    expect(replay.steps[0].eventId).toBe("e-21");
    expect(replay.steps.at(-1)?.eventId).toBe("e-520");
    expect(replay.startAt).toBe(at(0));
  });

  it("reads a close without merge and a cancel as the end of the story", () => {
    const base: BoardEvent[] = [{ id: "e-1", type: "created", at: at(0), author: "a", text: "x" }];
    const closed = buildReplay([...base, { id: "e-2", type: "merge", at: at(5), author: "lead", reason: "superseded", text: "Closed without merge: superseded" }], null).steps.at(-1);
    expect(closed).toMatchObject({ word: "Closed", tone: "done" });
    expect(closed?.main).toBeNull();
    const cancelled = buildReplay([...base, { id: "e-2", type: "cancel", at: at(5), author: "lead", reason: "no", text: "Cancelled: no" }], null).steps.at(-1);
    expect(cancelled).toMatchObject({ word: "Cancelled", tone: "done" });
  });

  it("names a beat label where each of the five beats is first reached", () => {
    const steps = buildReplay(story(), null).steps;
    const beats = steps.map((step, index) => [index, step.beat]).filter(([, beat]) => beat !== undefined);
    expect(beats).toEqual([[0, "brief"], [1, "claim"], [2, "build"], [3, "review"], [9, "merge"]]);
  });

  it("is empty for a history with no story events", () => {
    expect(buildReplay([], null).steps).toEqual([]);
  });
});
