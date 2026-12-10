import { expect, it } from "vitest";
import type { PublicEvent } from "../../data";
import { burstsFrom } from "./derive";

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
