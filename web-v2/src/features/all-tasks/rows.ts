// What one All tasks row says: the state word, people, merge commit and age. Pure, so it is tested alone.
import type { TaskSummary } from "../../data";

/** A task summary with the two fields the task-list read adds for this view (optional until every board serves them). */
export type TaskRow = TaskSummary & { task_group?: string | null; merged_commit?: string | null };

/** `owner` and `stuck` are the only coloured words; `muted` is for finished rows. */
export type Tone = "plain" | "owner" | "stuck" | "muted";

const WORDS: Record<TaskSummary["state"], string> = {
  ready: "Ready",
  building: "Build",
  fixing: "Fixing",
  in_review: "Review",
  passed_review: "Ready to merge",
  blocked_owner: "Asks you",
  stale: "Stuck",
  done: "Closed",
  cancelled: "Cancelled",
};

export const isDiscussion = (task: TaskRow): boolean => task.task_group === "discussion";

/** One word for where the task is. Owner-next and Stuck win over Discussion; a finished task says how it ended. */
export function stateWord(task: TaskRow): { word: string; tone: Tone } {
  switch (task.state) {
    case "blocked_owner":
      return { word: WORDS.blocked_owner, tone: "owner" };
    case "stale":
      return { word: WORDS.stale, tone: "stuck" };
    case "done":
      return { word: task.merged_commit ? "Merged" : WORDS.done, tone: "muted" };
    case "cancelled":
      return { word: WORDS.cancelled, tone: "muted" };
    default:
      return { word: isDiscussion(task) ? "Discussion" : WORDS[task.state], tone: "plain" };
  }
}

export type RowKind = "open" | "done" | "cancelled";

export function rowKind(task: TaskRow): RowKind {
  return task.state === "done" || task.state === "cancelled" ? task.state : "open";
}

/** Builder, then reviewer, each once. */
export function people(task: TaskRow): string[] {
  const names: string[] = [];
  for (const name of [task.builder, task.reviewer]) if (name !== null && !names.includes(name)) names.push(name);
  return names;
}

export function shortSha(sha: string | null | undefined): string {
  return sha ? sha.slice(0, 7) : "";
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** "now", "2m", "4h", "6d", then "3 Nov" this year and the year before that. */
export function ageLabel(iso: string | null, now: Date): string {
  if (iso === null) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const ago = now.getTime() - at.getTime();
  if (ago < MINUTE) return "now";
  if (ago < HOUR) return `${Math.floor(ago / MINUTE)}m`;
  if (ago < DAY) return `${Math.floor(ago / HOUR)}h`;
  if (ago < 7 * DAY) return `${Math.floor(ago / DAY)}d`;
  if (at.getFullYear() !== now.getFullYear()) return String(at.getFullYear());
  return at.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}
