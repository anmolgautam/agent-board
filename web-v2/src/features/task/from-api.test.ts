import { describe, expect, it } from "vitest";
import type { PublicEvent, TaskDetail } from "./api-types";
import { eventsFromApi, reviewTrailFromApi, summaryFromDetail } from "./from-api";
import { buildStory } from "./story-model";

const at = (n: number) => `2026-12-04T00:0${n}:00Z`;
const base = { board: "web", task_id: "T71" };
const items: PublicEvent[] = [
  { ...base, id: "e-1", type: "task.create", author: "observer", cause_id: null, created_at: at(0), payload: { text: "Brief." } },
  { ...base, id: "e-2", type: "claim", author: "codex-a", cause_id: null, created_at: at(1), payload: {} },
  { ...base, id: "e-3", type: "question.ask", author: "codex-a", cause_id: null, created_at: at(2), payload: { question: "Why?", question_id: "Q-1" } },
  { ...base, id: "e-4", type: "question.answer", author: "observer", cause_id: null, created_at: at(2), payload: { answer: "Because.", question_id: "Q-1" } },
  { ...base, id: "e-5", type: "review.request", author: "codex-a", cause_id: null, created_at: at(3), payload: { commit: "aaa1111" } },
  { ...base, id: "e-6", type: "verdict", author: "rev", cause_id: "e-5", created_at: at(4), payload: { commit: "aaa1111", result: "findings", text: "P1 bug." } },
  { ...base, id: "e-7", type: "review.request", author: "codex-a", cause_id: "e-6", created_at: at(5), payload: { commit: "bbb2222" } },
  { ...base, id: "e-8", type: "verdict", author: "rev", cause_id: "e-7", created_at: at(6), payload: { commit: "bbb2222", result: "pass", text: "Fine." } },
  { ...base, id: "e-9", type: "pickup", author: null, cause_id: null, created_at: at(6), payload: {} },
  { ...base, id: "e-10", type: "decision.ask", author: "observer", cause_id: null, created_at: at(7), payload: { decision_id: "D-1", options: ["a"], question: "Merge?", recommendation: "yes" } },
];

it("maps the public events so the story links findings, fix and verdict", () => {
  const story = buildStory(eventsFromApi(items));
  expect(story.groups.map((g) => g.stage)).toEqual(["brief", "claim", "qa", "review", "findings", "fix", "verdict", "qa"]);
  const finding = story.groups[4].entries[0];
  expect(finding.type === "finding" && finding.fix).toEqual({ anchor: "m-fix", round: 1, sha: "bbb2222" });
  expect(finding.type === "finding" && finding.verdict?.event.id).toBe("e-8");
  const qa = story.groups[2].entries[0];
  expect(qa.type === "question" && qa.answer?.id).toBe("e-4");
});

it("treats a decision ask as the owner's and a system event as folded chatter", () => {
  const events = eventsFromApi(items);
  expect(events.find((e) => e.id === "e-10")).toMatchObject({ type: "ask", toOwner: true, ref: "D-1" });
  expect(events.find((e) => e.id === "e-9")).toMatchObject({ type: "status", label: "pickup" });
});

it("reads a pickup reminder as the Activity sentence, naming the agent who was reminded", () => {
  const named: PublicEvent = {
    ...base, id: "e-21", type: "pickup.nudge", author: null, cause_id: null, created_at: at(8),
    payload: { target: "codex-builder" },
  };
  const unnamed: PublicEvent = {
    ...base, id: "e-22", type: "pickup.nudge", author: null, cause_id: null, created_at: at(8),
    payload: { target: null },
  };
  expect(eventsFromApi([named])[0]).toMatchObject({
    type: "status", author: "codex-builder", label: "was reminded to pick it up",
  });
  expect(eventsFromApi([unnamed])[0]).toMatchObject({
    type: "status", label: "still waits for someone to pick it up",
  });
});

it("shows a pull request milestone at the reviewed head", () => {
  const url = "https://github.com/example/project/pull/3";
  const pr = {
    ...base, id: "e-11", type: "pr.opened", author: "builder", cause_id: "e-8", created_at: at(8),
    payload: { url, head: "bbb2222" },
  } satisfies PublicEvent;

  const events = eventsFromApi([pr]);
  expect(events[0]).toMatchObject({ type: "pr", sha: "bbb2222", cause: "e-8", text: url });
  expect(buildStory(events).groups.map((group) => group.stage)).toEqual(["pr"]);
});

it("folds reviewer pools, accepts, grants and team moves into labelled status lines", () => {
  const typed: PublicEvent[] = [
    { ...base, id: "e-12", type: "review.pool", author: "lead", cause_id: null, created_at: at(8), payload: { reviewer: "rev", members: ["rev", "desk"] } },
    { ...base, id: "e-13", type: "review.accept", author: "lead", cause_id: "e-7", created_at: at(8), payload: { commit: "bbb2222", reason: "Reviewed in a post", result: "pass", review_post: "e-11", reviewer: "desk" } },
    { ...base, id: "e-14", type: "task.grant", author: "lead", cause_id: "e-1", created_at: at(8), payload: { path: "docs/extra.md" } },
    { ...base, id: "e-15", type: "team.member", author: "lead", cause_id: null, created_at: at(8), payload: { agent: "desk", action: "moved", team: "claude", role: "reviewer", from_team: "cursor", released: null } },
  ];
  expect(eventsFromApi(typed).map((e) => e.type === "status" && e.label)).toEqual([
    "reviewer pool", "review accepted", "path granted", "team change",
  ]);
});

it("keeps a review that was taken back as its own line in the review it belongs to", () => {
  const withdrawn = {
    ...base, id: "e-6", type: "review.withdraw", author: "codex-a", cause_id: "e-5", created_at: at(4),
    payload: { request: "e-5", commit: "aaa1111", reason: "One more fix first.", parked: false },
  } satisfies PublicEvent;
  const events = eventsFromApi([...items.slice(0, 5), withdrawn]);
  expect(events.at(-1)).toMatchObject({ type: "withdraw", sha: "aaa1111", reason: "One more fix first.", author: "codex-a" });
  const last = buildStory(events).groups.at(-1);
  expect(last?.stage).toBe("review");
  expect(last?.entries.map((entry) => entry.type)).toEqual(["message", "message"]);
});

it("labels Backlog history without adding claim or review milestones", () => {
  const typed: PublicEvent[] = [
    { ...base, id: "e-16", type: "task.parked", author: "lead", cause_id: "e-1", created_at: at(1), payload: {} },
    { ...base, id: "e-17", type: "task.promoted", author: "lead", cause_id: "e-16", created_at: at(2), payload: {} },
  ];
  const storyEvents = eventsFromApi(typed);
  expect(storyEvents.map((event) => event.type === "status" && event.label)).toEqual([
    "moved to Backlog", "moved to Ready",
  ]);
  expect(buildStory([eventsFromApi(items)[0], ...storyEvents]).groups.map((group) => group.stage)).toEqual(["brief"]);
});

it("builds the header summary from task detail", () => {
  const detail = { id: "T71", title: "t", builder: "a", reviewer: null, coordinator: null, state: "in_review", board: "web", brief: "", latest_event_at: null, latest_event_id: null, next_to_act: null, current_verdict: null, open_decisions: [], open_findings: [], review_request_id: null } satisfies TaskDetail;
  expect(summaryFromDetail(detail)).toEqual({ id: "T71", title: "t" });
});

const done = (payload: { merged_commit: string | null; reason?: string }): PublicEvent => ({
  ...base, id: "e-20", type: "task.done", author: "lead", cause_id: null, created_at: at(8), payload,
});

it("renders a merged close with its SHA", () => {
  const [event] = eventsFromApi([done({ merged_commit: "abc1234" })]);
  expect(event).toMatchObject({ type: "merge", sha: "abc1234", text: "Merged." });
});

it("renders a close without merge, with the reason when present", () => {
  const [bare] = eventsFromApi([done({ merged_commit: null })]);
  expect(bare).toMatchObject({ type: "merge", text: "Closed without merge", reason: "" });
  expect(bare.type === "merge" && bare.sha).toBeFalsy();
  const [why] = eventsFromApi([done({ merged_commit: null, reason: "Already resolved" })]);
  expect(why.text).toBe("Closed without merge: Already resolved");
  expect(why.reason).toBe("Already resolved");
});

const FULL_A = "a".repeat(40);
const FULL_B = "b".repeat(40);
const trailRound = {
  request_event_id: "e-5", requested_commit: FULL_A, reviewer: "rev", outcome: "findings", outcome_event_id: "e-6",
  findings_excerpt: "P1 bug.", fix_request_event_id: "e-7", fix_commit: FULL_B,
};
const trailLanding = { status: "exact", pass_event_id: "e-8", close_event_id: "e-20", reviewed_commit: FULL_B, merged_commit: "c".repeat(40) };

describe("reviewTrailFromApi", () => {
  it("keeps a well-formed trail as served", () => {
    const raw = { rounds: [trailRound], truncated: true, landing: trailLanding };
    expect(reviewTrailFromApi(raw)).toEqual(raw);
  });

  it("reads a missing or malformed trail as no trail", () => {
    for (const raw of [undefined, null, "trail", 3, [], {}, { rounds: "x", truncated: false, landing: trailLanding }]) {
      expect(reviewTrailFromApi(raw)).toBeNull();
    }
  });

  it("reads an unknown outcome as pending and an unknown landing status as unknown", () => {
    const trail = reviewTrailFromApi({ rounds: [{ ...trailRound, outcome: "rejected" }], truncated: false, landing: { ...trailLanding, status: "maybe" } });
    expect(trail?.rounds[0].outcome).toBe("pending");
    expect(trail?.landing.status).toBe("unknown");
  });

  it("drops rounds it cannot link and nulls fields of the wrong type", () => {
    const trail = reviewTrailFromApi({
      rounds: [null, { ...trailRound, request_event_id: 4 }, { ...trailRound, reviewer: 7, outcome_event_id: {}, findings_excerpt: ["x"], fix_commit: "" }],
      truncated: "yes",
    });
    expect(trail?.rounds).toEqual([{ ...trailRound, reviewer: null, outcome_event_id: null, findings_excerpt: null, fix_commit: null }]);
    expect(trail?.truncated).toBe(false);
    expect(trail?.landing).toEqual({ status: "unknown", pass_event_id: null, close_event_id: null, reviewed_commit: null, merged_commit: null });
  });

  it("caps the excerpt at 240 characters and keeps only the newest 12 rounds, marking the rest as older", () => {
    const rounds = Array.from({ length: 14 }, (_, n) => ({ ...trailRound, request_event_id: `e-${n}`, findings_excerpt: "x".repeat(300) }));
    const trail = reviewTrailFromApi({ rounds, truncated: false, landing: trailLanding });
    expect(trail?.rounds.map((round) => round.request_event_id)).toEqual(rounds.slice(2).map((round) => round.request_event_id));
    expect(trail?.rounds[0].findings_excerpt?.length).toBe(240);
    expect(trail?.truncated).toBe(true);
  });

  it("caps the excerpt at 240 code points without splitting an emoji", () => {
    const excerpt = `${"x".repeat(239)}😀 and more`;
    const trail = reviewTrailFromApi({ rounds: [{ ...trailRound, findings_excerpt: excerpt }], truncated: false, landing: trailLanding });
    const kept = trail?.rounds[0].findings_excerpt ?? "";
    expect([...kept].length).toBe(240);
    expect(kept.endsWith("😀")).toBe(true);
  });
});
