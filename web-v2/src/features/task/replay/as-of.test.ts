import { expect, it } from "vitest";
import type { TaskDetail } from "../api-types";
import { detailAsOf, prAsOf } from "./as-of";
import { story } from "./fixture";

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

it("has no pull request until one is shown", () => {
  expect(prAsOf(story())).toBeUndefined();
});
