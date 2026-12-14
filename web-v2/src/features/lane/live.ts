// Which live activity a row or a person shows. Pure: the API serves `activity` (at most one entry for the
// builder and one for the reviewer) on a task summary and on task detail.
import type { LiveActivity } from "../../components/live-pill";

/** The `activity` field of a task summary or detail, as the API will serve it. Absent while the board has none. */
export type WithActivity = { activity?: readonly LiveActivity[] };

/** The activity that speaks for a lane row: the reviewer's while the task is in review, otherwise the builder's. */
export function rowActivity(task: WithActivity & { state: string; builder: string | null; reviewer: string | null }): LiveActivity | null {
  const list = task.activity ?? [];
  const agent = task.state === "in_review" ? task.reviewer : task.builder;
  return list.find((entry) => entry.agent === agent) ?? null;
}

/** The activity for one named person, or null. */
export function personActivity(list: readonly LiveActivity[] | undefined, name: string): LiveActivity | null {
  return list?.find((entry) => entry.agent === name) ?? null;
}
