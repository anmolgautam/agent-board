// The stand-in task-list read must group tasks as the real catalog does, so preview and view tests agree with it.
import { describe, expect, it } from "vitest";
import type { TaskSummary } from "../../data";
import { taskServer } from "./fixtures";

const task = (id: string, extra: Partial<TaskSummary>): TaskSummary => ({
  board: "web", id, title: id, state: "building", builder: null, reviewer: null,
  latest_event_at: "2026-12-01T00:00:00Z", latest_event_id: null, task_group: null, merged_commit: null, owner_next: false, ...extra,
});

describe("taskServer groups", () => {
  it("counts and lists a closed discussion under both Discussions and Done", async () => {
    const { server } = taskServer([task("T1", { state: "done", task_group: "discussion" }), task("T2", { task_group: "discussion" })]);
    const discussions = await server.tasks({ group: "discussions", sort: "updated" });
    expect(discussions.items.map(({ id }) => id).sort()).toEqual(["T1", "T2"]);
    expect(discussions.group_counts).toMatchObject({ all: 2, discussions: 2, done: 1, in_motion: 0 });
    const done = await server.tasks({ group: "done", sort: "updated" });
    expect(done.items.map(({ id }) => id)).toEqual(["T1"]);
  });

  it("keeps an open discussion out of In motion, and owner-next first", async () => {
    const { server } = taskServer([task("T1", { task_group: "discussion" }), task("T2", { task_group: "discussion", owner_next: true })]);
    const page = await server.tasks({ sort: "updated" });
    expect(page.group_counts).toMatchObject({ needs_you: 1, discussions: 2, in_motion: 0 });
  });

  it("serves only the board asked for", async () => {
    const { server } = taskServer([task("T1", {}), task("T2", { board: "other" })]);
    expect((await server.tasks({ board: "other", sort: "id" })).items.map(({ id }) => id)).toEqual(["T2"]);
    expect((await server.tasks({ sort: "id" })).items).toHaveLength(2);
  });
});
