import { describe, expect, it } from "vitest";
import type { OpenDecision, TaskDetail, TaskState, VerdictEvent } from "./api-types";
import { currentStage, deriveNext, historyFacts, type HistoryFacts, type Next } from "./next";
import type { BoardEvent, Stage } from "./types";

const verdict = (result: "findings" | "pass", text: string, commit = "d8646bc"): VerdictEvent => ({
  author: "rev-a",
  board: "web",
  cause_id: "e-30",
  created_at: "2026-12-06T00:31:00Z",
  id: "e-31",
  task_id: "T91",
  type: "verdict",
  payload: { commit, result, text },
});

const decision: OpenDecision = { decision_id: "D-4", event_id: "e-40", options: ["a", "b"], question: "Ship the banner copy?", recommendation: "a" };

const detail = (patch: Partial<TaskDetail>): TaskDetail => ({
  board: "web",
  brief: "brief.md",
  builder: "builder-a",
  coordinator: "lead-a",
  current_verdict: null,
  id: "T91",
  latest_event_at: null,
  latest_event_id: null,
  next_to_act: null,
  open_decisions: [],
  open_findings: [],
  review_request_id: null,
  reviewer: "rev-a",
  state: "ready",
  title: "Task story",
  ...patch,
});

interface Case {
  name: string;
  detail: TaskDetail;
  facts?: HistoryFacts;
  want: Partial<Next>;
}

const findings = verdict("findings", "P1 the banner is wrong.");
const pass = verdict("pass", "All checks pass.");
const longPass = verdict("pass", "All checks pass.", "410715b2aa734cd969e7ea14106160952bc4446d");

const cases: Case[] = [
  { name: "ready, no builder", detail: detail({ builder: null }), want: { lead: "Next: a builder is assigned.", needsOwner: false } },
  { name: "ready, builder assigned", detail: detail({ next_to_act: "builder-a" }), want: { lead: "Next: builder-a claims it and starts building.", needsOwner: false } },
  { name: "building", detail: detail({ state: "building", next_to_act: "builder-a" }), want: { lead: "Next: builder-a builds it and sends it to review.", needsOwner: false } },
  {
    name: "blocked_owner with an open decision",
    detail: detail({ state: "blocked_owner", next_to_act: "lead-a", open_decisions: [decision] }),
    want: { lead: "Next: your answer to D-4.", detail: "Ship the banner copy? Recommended: a", needsOwner: true },
  },
  {
    name: "blocked_owner with several open decisions",
    detail: detail({ state: "blocked_owner", open_decisions: [decision, { ...decision, decision_id: "D-5" }, { ...decision, decision_id: "D-6" }] }),
    want: { lead: "Next: your answer to D-4 and 2 more.", needsOwner: true },
  },
  {
    name: "blocked_owner with no decision loaded does not claim the owner acts",
    detail: detail({ state: "blocked_owner", next_to_act: "lead-a" }),
    want: { lead: "Next: an owner decision, relayed by lead-a.", needsOwner: false },
  },
  {
    name: "an open decision outranks the workflow step, in any live state",
    detail: detail({ state: "in_review", next_to_act: "rev-a", review_request_id: "e-30", open_decisions: [decision] }),
    facts: { commit: "d8646bc" },
    want: { lead: "Next: your answer to D-4.", needsOwner: true },
  },
  {
    name: "in_review names the reviewer and the requested commit",
    detail: detail({ state: "in_review", next_to_act: "rev-a", review_request_id: "e-30" }),
    facts: { commit: "d8646bc" },
    want: { lead: "Next: rev-a reviews d8646bc.", needsOwner: false },
  },
  {
    name: "in_review after a reviewer reassignment names the replacement",
    detail: detail({ state: "in_review", reviewer: "rev-b", next_to_act: "rev-b", review_request_id: "e-30" }),
    facts: { commit: "d8646bc" },
    want: { lead: "Next: rev-b reviews d8646bc.", needsOwner: false },
  },
  {
    name: "in_review whose request is outside the loaded history",
    detail: detail({ state: "in_review", next_to_act: "rev-a", review_request_id: "e-30" }),
    want: { lead: "Next: rev-a reviews the requested commit.", needsOwner: false },
  },
  {
    name: "fixing names the builder and the commit with findings",
    detail: detail({ state: "fixing", next_to_act: "builder-a", review_request_id: "e-30", current_verdict: findings, open_findings: [findings] }),
    want: { lead: "Next: builder-a fixes the findings on d8646bc.", detail: "P1 the banner is wrong.", needsOwner: false },
  },
  {
    name: "stale asks for a replacement builder through the coordinator",
    detail: detail({ state: "stale" }),
    want: { lead: "Next: a replacement builder takes over; lead-a can arrange it.", needsOwner: false },
  },
  {
    name: "passed_review with the lead next: the result and the handoff, no owner ask",
    detail: detail({ state: "passed_review", next_to_act: "lead-a", review_request_id: "e-30", current_verdict: longPass }),
    want: { lead: "Review passed at 410715b. Ready to merge · lead-a", detail: "All checks pass.", needsOwner: false },
  },
  {
    name: "passed_review with the owner named next still hands off to the lead: a pass alone never asks the owner",
    detail: detail({ state: "passed_review", next_to_act: "owner", review_request_id: "e-30", current_verdict: pass }),
    want: { lead: "Review passed at d8646bc. Ready to merge · lead-a", needsOwner: false },
  },
  {
    name: "passed_review with no verdict or request loaded",
    detail: detail({ state: "passed_review", next_to_act: "lead-a" }),
    want: { lead: "Review passed. Ready to merge · lead-a", needsOwner: false },
  },
  {
    name: "the owner named next without an open decision is not owner next",
    detail: detail({ state: "building", next_to_act: "owner" }),
    want: { needsOwner: false },
  },
  {
    name: "done, closed without a merge",
    detail: detail({ state: "done" }),
    facts: { closedWithoutMerge: "Already resolved" },
    want: { lead: "Closed without merge.", detail: "Already resolved", needsOwner: false },
  },
  { name: "done, close event not loaded yet", detail: detail({ state: "done", current_verdict: pass }), want: { lead: "Done.", detail: "", needsOwner: false } },
  { name: "done, merge event loaded", detail: detail({ state: "done", current_verdict: pass }), facts: { merged: true }, want: { lead: "Done: merged.", detail: "", needsOwner: false } },
  {
    name: "cancelled, even with a decision still listed",
    detail: detail({ state: "cancelled", open_decisions: [decision], next_to_act: "owner" }),
    want: { lead: "Cancelled: nothing left to do.", detail: "", needsOwner: false },
  },
  {
    name: "cancelled shows the loaded reason",
    detail: detail({ state: "cancelled" }),
    facts: { cancelReason: "Superseded by T95." },
    want: { lead: "Cancelled: nothing left to do.", detail: "Superseded by T95.", needsOwner: false },
  },
];

describe("deriveNext from the task detail", () => {
  it.each(cases)("$name", ({ detail: input, facts, want }) => {
    expect(deriveNext(input, facts)).toMatchObject(want);
  });

  it("covers all nine contract states", () => {
    const states = new Set(cases.map((item) => item.detail.state));
    expect([...states].sort()).toEqual(["blocked_owner", "building", "cancelled", "done", "fixing", "in_review", "passed_review", "ready", "stale"]);
  });

  it("clamps long detail text", () => {
    const long = verdict("findings", "x".repeat(400));
    const next = deriveNext(detail({ state: "fixing", current_verdict: long }));
    expect(next.detail.length).toBe(260);
    expect(next.detail.endsWith("…")).toBe(true);
  });

  it("drops a period at the cut before the ellipsis, so a clamp never reads as four dots", () => {
    const sentence = `${"a".repeat(257)}. ${"b".repeat(100)}`;
    const next = deriveNext(detail({ state: "fixing", current_verdict: verdict("findings", sentence) }));
    expect(next.detail).toBe(`${"a".repeat(257)}…`);
  });
});

describe("currentStage from the task state", () => {
  const table: [TaskState, Stage | null][] = [
    ["ready", "claim"],
    ["stale", "claim"],
    ["building", "review"],
    ["blocked_owner", "qa"],
    ["in_review", "verdict"],
    ["fixing", "fix"],
    ["passed_review", "pr"],
    ["done", null],
    ["cancelled", null],
  ];
  it.each(table)("%s → %s", (state, stage) => {
    expect(currentStage(detail({ state }))).toBe(stage);
  });
});

describe("historyFacts", () => {
  const events: BoardEvent[] = [
    { id: "e-30", type: "review_request", at: "2026-12-06T00:30:00Z", author: "builder-a", sha: "d8646bc", text: "Sent." },
    { id: "e-32", type: "claim", at: "2026-12-06T00:32:00Z", author: "lead-a", sha: "0000000", text: "Assigned." },
    { id: "e-33", type: "cancel", at: "2026-12-06T00:33:00Z", author: "lead-a", reason: "Not needed.", text: "Cancelled: Not needed." },
  ];

  it("looks up the commit by the current review request id only", () => {
    expect(historyFacts(detail({ review_request_id: "e-30" }), events).commit).toBe("d8646bc");
    expect(historyFacts(detail({ review_request_id: "e-99" }), events).commit).toBeUndefined();
    expect(historyFacts(detail({ review_request_id: null }), events).commit).toBeUndefined();
  });

  it("reads the cancellation reason only for a cancelled task", () => {
    expect(historyFacts(detail({ state: "cancelled" }), events).cancelReason).toBe("Not needed.");
    expect(historyFacts(detail({ state: "building" }), events).cancelReason).toBeUndefined();
    expect(historyFacts(detail({ state: "cancelled" }), []).cancelReason).toBeUndefined();
  });
});

describe("historyFacts for a close without merge", () => {
  const closed: BoardEvent = { id: "e-90", type: "merge", at: "2026-12-06T01:00:00Z", author: "lead-a", text: "Closed without merge", reason: "Already resolved" };
  const merged: BoardEvent = { id: "e-91", type: "merge", at: "2026-12-06T01:00:00Z", author: "lead-a", text: "Merged.", sha: "abc1234" };

  it("reads the close reason from a merge entry that has no sha", () => {
    expect(historyFacts(detail({ state: "done" }), [closed]).closedWithoutMerge).toBe("Already resolved");
  });

  it("leaves a merged close alone", () => {
    expect(historyFacts(detail({ state: "done" }), [merged]).closedWithoutMerge).toBeUndefined();
    expect(historyFacts(detail({ state: "done" }), [merged]).merged).toBe(true);
    expect(historyFacts(detail({ state: "done" }), [closed]).merged).toBe(false);
  });
});
