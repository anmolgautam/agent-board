// What one All tasks row says: the state word, people, merge commit and age. Pure, so it is tested alone.
import type { TaskSummary } from "../../data";

/**
 * A task summary with the fields the task-list read adds for this view (optional until every board serves them).
 * `owner_next` is the read's Needs you predicate (an open owner decision); it is the only source of "Asks you".
 */
export type TaskRow = TaskSummary & { task_group?: string | null; merged_commit?: string | null; owner_next?: boolean };

/** `owner` and `stuck` are the only coloured words; `muted` is for finished rows. */
export type Tone = "plain" | "owner" | "stuck" | "muted";

const WORDS: Record<TaskSummary["state"], string> = {
  ready: "Ready",
  building: "Build",
  fixing: "Fixing",
  in_review: "Review",
  passed_review: "Ready to merge",
  blocked_owner: "Blocked",
  stale: "Claim expired",
  done: "Closed",
  cancelled: "Cancelled",
};

export const isDiscussion = (task: TaskRow): boolean => task.task_group === "discussion";

/**
 * One word for where the task is. "Asks you" and the owner colour come only from `owner_next`, never from the
 * state: a blocked task may be waiting on an agent. Owner-next and a stale claim win over Discussion; a finished
 * task says how it ended.
 */
export function stateWord(task: TaskRow): { word: string; tone: Tone } {
  if (task.owner_next === true && task.state !== "done" && task.state !== "cancelled") return { word: "Asks you", tone: "owner" };
  switch (task.state) {
    case "stale":
      return { word: WORDS.stale, tone: "stuck" };
    case "done":
      return { word: task.merged_commit ? "Merged" : WORDS.done, tone: "muted" };
    case "cancelled":
      return { word: WORDS.cancelled, tone: "muted" };
    case "blocked_owner":
      return { word: WORDS.blocked_owner, tone: "plain" };
    default:
      return { word: isDiscussion(task) ? "Discussion" : WORDS[task.state], tone: "plain" };
  }
}

export type RowKind = "open" | "done" | "cancelled";

/** The title, or the task ID when the title is blank (the phone row hides the T-number). */
export function rowTitle(task: TaskRow): string {
  return task.title.trim() === "" ? task.id : task.title;
}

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
