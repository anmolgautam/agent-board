// Which live activity a row or a person shows. Pure: the API serves `activity` (at most one entry for the
// builder and one for the reviewer) on a task summary and on task detail.
import type { LiveActivity } from "../../data/types";

/** The `activity` field of a task summary or detail, as the API will serve it. Absent while the board has none. */
export type WithActivity = { activity?: readonly LiveActivity[] };

/**
 * The activity that speaks for a lane row: the reviewer's while the task is in review, otherwise the builder's.
 * Before the reviewer has picked the request up, nothing says that they review it.
 */
export function rowActivity(task: WithActivity & { state: string; builder: string | null; reviewer: string | null; review_picked_up_at?: string | null }): LiveActivity | null {
  const list = task.activity ?? [];
  if (task.state !== "in_review") return list.find((entry) => entry.agent === task.builder) ?? null;
  return list.find((entry) => entry.agent === task.reviewer && (entry.source !== "review" || Boolean(task.review_picked_up_at))) ?? null;
}

/** The activity for one named person, or null. */
export function personActivity(list: readonly LiveActivity[] | undefined, name: string): LiveActivity | null {
  return list?.find((entry) => entry.agent === name) ?? null;
}
