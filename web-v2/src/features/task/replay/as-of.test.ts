import { expect, it } from "vitest";
import type { TaskDetail } from "../api-types";
import { eventsFromApi } from "../from-api";
import { detailAsOf, prAsOf } from "./as-of";
import type { ReviewTrail } from "../api-types";
import type { BoardEvent } from "../types";
import { at, story } from "./fixture";

const detail = { id: "T1", board: "b", builder: "codex-builder", reviewer: "claude-reviewer", coordinator: "lead", review_request_id: "e-8", current_verdict: null } as unknown as TaskDetail;

it("shows no builder, reviewer, request or verdict before they exist in the shown events", () => {
  const early = detailAsOf(detail, story().slice(0, 1));
  expect(early).toMatchObject({ builder: null, reviewer: null, review_request_id: null, current_verdict: null });
});

it("takes the verdict and request from the shown events, not from the final detail", () => {
  const mid = detailAsOf(detail, story().slice(0, 5));
  expect(mid.builder).toBe("codex-builder");
  expect(mid.review_request_id).toBe("e-4");
  expect(mid.current_verdict?.payload).toMatchObject({ commit: "3f9a0c1aaaa", result: "findings" });
});

it("keeps a verdict only for the latest visible request: a new request shows as requested", () => {
  const afterRequest = detailAsOf(detail, story().slice(0, 6));
  expect(afterRequest.review_request_id).toBe("e-6");
  expect(afterRequest.current_verdict).toBeNull();
  expect(detailAsOf(detail, story().slice(0, 7)).current_verdict?.payload).toMatchObject({ commit: "8be21d4bbbb", result: "findings" });
});

it("shows no requested review once its request was taken back", () => {
  const events = story().slice(0, 4);
  events.push({ id: "e-5", type: "withdraw", at: at(30), author: "codex-a", sha: "3f9a0c1aaaa", cause: "e-4", reason: "One more fix.", text: "" });
  expect(detailAsOf(detail, events.slice(0, 4)).review_request_id).toBe("e-4");
  expect(detailAsOf(detail, events)).toMatchObject({ review_request_id: null, current_verdict: null });
});

it("names the people from the visible assignments, claims and rounds, never the final ones", () => {
  const events: BoardEvent[] = [
    { id: "e-1", type: "created", at: at(0), author: "lead", text: "x" },
    { id: "e-2", type: "claim", at: at(1), author: "board", namedAgents: ["builder-a", "reviewer-a"], text: "Assigned" },
    { id: "e-3", type: "review_request", at: at(2), author: "builder-a", sha: "aaaaaaa1", text: "r" },
    { id: "e-4", type: "claim", at: at(3), author: "board", namedAgents: ["builder-b", "reviewer-b"], text: "Assigned" },
    { id: "e-5", type: "review_request", at: at(4), author: "builder-b", sha: "bbbbbbb1", text: "r" },
  ];
  const final = { ...detail, builder: "builder-b", reviewer: "reviewer-b" } as TaskDetail;
  expect(detailAsOf(final, events.slice(0, 1))).toMatchObject({ builder: null, reviewer: null });
  expect(detailAsOf(final, events.slice(0, 3))).toMatchObject({ builder: "builder-a", reviewer: "reviewer-a" });
  expect(detailAsOf(final, events)).toMatchObject({ builder: "builder-b", reviewer: "reviewer-b" });
});

it("takes the builder from the claim and the reviewer from the round when no assignment is visible", () => {
  const events: BoardEvent[] = [
    { id: "e-1", type: "created", at: at(0), author: "lead", text: "x" },
    { id: "e-2", type: "claim", at: at(1), author: "builder-a", text: "Claimed the task." },
    { id: "e-3", type: "review_request", at: at(2), author: "builder-a", sha: "aaaaaaa1", text: "r" },
  ];
  const trail = { truncated: false, landing: { status: "unknown", pass_event_id: null, close_event_id: null, reviewed_commit: null, merged_commit: null }, rounds: [{ request_event_id: "e-3", requested_commit: "aaaaaaa1", reviewer: "reviewer-a", outcome: "pending", outcome_event_id: null, findings_excerpt: null, fix_request_event_id: null, fix_commit: null }] } as ReviewTrail;
  const final = { ...detail, builder: "builder-z", reviewer: "reviewer-z" } as TaskDetail;
  expect(detailAsOf(final, events.slice(0, 2), trail)).toMatchObject({ builder: "builder-a", reviewer: null });
  expect(detailAsOf(final, events, trail)).toMatchObject({ builder: "builder-a", reviewer: "reviewer-a" });
  expect(detailAsOf(final, events)).toMatchObject({ builder: "builder-a", reviewer: null });
});

it("clears the old builder when a team reassignment leaves the builder open", () => {
  const base = { board: "b", task_id: "T1", cause_id: null, created_at: at(0), author: "lead" };
  const events = eventsFromApi([
    { ...base, id: "e-1", type: "task.assign", payload: { builder: "builder-a", reviewer: "reviewer-a" } },
    { ...base, id: "e-2", type: "claim", author: "builder-a", payload: {} },
    { ...base, id: "e-3", type: "task.assign", payload: { builder: null, reviewer: "reviewer-b" } },
    { ...base, id: "e-4", type: "post", payload: { text: "The new team will pick a builder." } },
    { ...base, id: "e-5", type: "claim", author: "builder-b", payload: {} },
  ]);
  expect(detailAsOf(detail, events.slice(0, 2)).builder).toBe("builder-a");
  expect(detailAsOf(detail, events.slice(0, 4))).toMatchObject({ builder: null, reviewer: "reviewer-b" });
  expect(detailAsOf(detail, events).builder).toBe("builder-b");
});

it("clears the previous reviewer when the visible assignment has none", () => {
  const base = { board: "b", task_id: "T1", cause_id: null, created_at: at(0), author: "lead" };
  const events = eventsFromApi([
    { ...base, id: "e-1", type: "task.assign", payload: { builder: "builder-a", reviewer: "reviewer-a" } },
    { ...base, id: "e-2", type: "task.assign", payload: { builder: "builder-b", reviewer: null } },
  ]);
  expect(detailAsOf(detail, events.slice(0, 1)).reviewer).toBe("reviewer-a");
  expect(detailAsOf(detail, events)).toMatchObject({ builder: "builder-b", reviewer: null });
});

it("has no pull request until one is shown", () => {
  expect(prAsOf(story())).toBeUndefined();
});
