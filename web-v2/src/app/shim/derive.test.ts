import { expect, it } from "vitest";
import type { PublicEvent, TaskCounts } from "../../data";
import { allSpace, burstsFrom } from "./derive";

const done = (merged_commit: string | null): PublicEvent =>
  ({ id: "e-1", type: "task.done", task_id: "T1", author: "lead", board: "web", cause_id: null, created_at: "2026-12-06T08:00:00Z", payload: { merged_commit } }) as unknown as PublicEvent;

it("shows a close without merge in the activity feed without throwing", () => {
  const [burst] = burstsFrom([done(null)], new Map([["T1", "Title"]]), "web");
  expect(burst.text).toBe("Closed without merge");
  expect(burst.milestone).toBe("Closed without merge");
  expect(burst.kind).toBe("merge");
});

it("keeps a merged close as before", () => {
  const [burst] = burstsFrom([done("abcdef1234")], new Map(), "web");
  expect(burst.text).toBe("Merged abcdef1");
  expect(burst.milestone).toBe("Merged");
});

it("excludes parked and closed work from the All spaces count and its cap", () => {
  const empty = { count: 0, capped: false };
  const counts: TaskCounts = {
    ready: { count: 5, capped: false }, backlog: { count: 900, capped: true },
    building: { count: 2, capped: false }, blocked_owner: empty, in_review: empty,
    fixing: empty, stale: empty, passed_review: empty, done: { count: 40, capped: true },
    cancelled: { count: 3, capped: false },
  };
  expect(allSpace(counts)).toMatchObject({ open: 7, capped: false });
});
