// The lane's display model: which groups show, in what order, how many rows, and what each row says.
// Pure: no React, no reads. The lane read (`useLane`) supplies the groups.
import type { LaneKey, LaneView, TaskGroup, TaskSummary } from "../../data";

export type LaneGroupKey = LaneKey;

/** One lane group as the lane read serves it: an exact count and a bounded preview. */
export type LaneGroup = LaneView["groups"][number];

/** The `group` filter of the All tasks view (`/all?group=`), as the task list read takes it. */
export type TaskFilter = TaskGroup;

type Spec = { label: string; bound: number; folded: boolean; hideWhenEmpty: boolean; filter: TaskFilter };

const SPEC: Record<LaneGroupKey, Spec> = {
  needs_you: { label: "Needs you", bound: 5, folded: false, hideWhenEmpty: false, filter: "needs_you" },
  stuck: { label: "Stuck", bound: 3, folded: false, hideWhenEmpty: true, filter: "stuck" },
  in_motion: { label: "In motion", bound: 5, folded: false, hideWhenEmpty: false, filter: "in_motion" },
  discussions: { label: "Discussions", bound: 3, folded: false, hideWhenEmpty: true, filter: "discussions" },
  ready: { label: "Ready to claim", bound: 5, folded: true, hideWhenEmpty: false, filter: "ready" },
  merged_today: { label: "Merged today", bound: 5, folded: true, hideWhenEmpty: false, filter: "done" },
};

export const LANE_ORDER: readonly LaneGroupKey[] = ["needs_you", "stuck", "in_motion", "discussions", "ready", "merged_today"];

export type LaneSection = {
  key: LaneGroupKey;
  label: string;
  /** Exact, from the read. Never the number of rows. */
  count: number;
  /** The preview, cut to the group's bound. */
  rows: TaskSummary[];
  /** Starts folded (Ready to claim, Merged today). A choice the owner made wins. */
  folded: boolean;
  /** The All tasks filter that "View all" opens. */
  filter: TaskFilter;
};

/** The groups to draw, in lane order. A group the read leaves out counts as zero; an unknown key is dropped. */
export function laneSections(groups: readonly LaneGroup[]): LaneSection[] {
  const byKey = new Map(groups.map((group) => [group.key, group]));
  return LANE_ORDER.flatMap((key) => {
    const spec = SPEC[key];
    const group = byKey.get(key);
    const count = group?.count ?? 0;
    if (spec.hideWhenEmpty && count === 0) return [];
    return [{ key, label: spec.label, count, rows: (group?.preview ?? []).slice(0, spec.bound), folded: spec.folded, filter: spec.filter }];
  });
}

/** What leads a row: an owner question, a stuck clock, the story glyph, a speech mark, or a complete glyph. */
export type RowKind = "ask" | "stuck" | "glyph" | "talk" | "merged";

/** A row's muted line: who acts and how, its task number where nothing else names it, and its age. */
export type RowFacts = { kind: RowKind; meta: string; id: string | null; age: string; commit?: string };

function motion(task: TaskSummary): string {
  switch (task.state) {
    case "building":
      return task.builder ? `${task.builder} building` : "Building";
    case "fixing":
      return task.builder ? `${task.builder} fixing` : "Fixing";
    case "in_review":
      if (!task.reviewer) return "In review";
      return task.review_picked_up_at ? `${task.reviewer} reviewing` : `Review requested · waiting for ${task.reviewer}`;
    default:
      return "";
  }
}

/**
 * `owner_next` is the only source for "Asks you" and the owner colour, in any group: a row the read files under
 * Needs you without it reads as the work in motion it is.
 */
export function rowFacts(key: LaneGroupKey, task: TaskSummary, ctx: { now: Date }): RowFacts {
  const when = age(task.latest_event_at, ctx.now);
  if (task.owner_next === true) return { kind: "ask", meta: "Asks you", id: task.id, age: when };
  switch (key) {
    case "stuck":
      // The board serves no per-task stale time, so the row never claims one.
      return { kind: "stuck", meta: task.builder ? `${task.builder}'s claim expired` : "Claim expired", id: null, age: when };
    case "needs_you":
      if (task.state === "passed_review") return { kind: "glyph", meta: "Ready to merge", id: task.id, age: when };
      return { kind: "glyph", meta: motion(task), id: null, age: when };
    case "in_motion":
      return { kind: "glyph", meta: motion(task), id: null, age: when };
    case "discussions":
      return { kind: "talk", meta: "", id: task.id, age: when };
    case "ready":
      return { kind: "glyph", meta: "", id: task.id, age: when };
    case "merged_today":
      return { kind: "merged", meta: "", id: task.merged_commit ? null : task.id, age: when, commit: task.merged_commit ?? undefined };
  }
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** `now`, `4m`, `3h`, `2d`. Empty when the time is missing or unreadable; a time ahead of `now` reads `now`. */
export function age(at: string | null, now: Date): string {
  if (at === null) return "";
  const then = Date.parse(at);
  if (Number.isNaN(then)) return "";
  const gone = Math.max(0, now.getTime() - then);
  if (gone < MINUTE) return "now";
  if (gone < HOUR) return `${Math.floor(gone / MINUTE)}m`;
  if (gone < DAY) return `${Math.floor(gone / HOUR)}h`;
  return `${Math.floor(gone / DAY)}d`;
}

/** The rows of Needs you: every problem, so that their number can be counted here; then tasks, then the rest, within the group's bound. */
export function needsRows<Row extends { problem: boolean }>(tasks: readonly TaskSummary[], others: readonly Row[]): { problems: Row[]; tasks: TaskSummary[]; asks: Row[] } {
  const problems = others.filter(({ problem }) => problem);
  const room = Math.max(0, SPEC.needs_you.bound - problems.length);
  const shown = tasks.slice(0, room);
  return { problems, tasks: shown, asks: others.filter(({ problem }) => !problem).slice(0, room - shown.length) };
}

/** An exact count, or `100+` when the board stopped counting. It found none before it stopped: `?`, not zero. */
export function countLabel(count: number, capped: boolean | undefined): string {
  if (!capped) return String(count);
  return count === 0 ? "?" : `${count}+`;
}

const FILTERS: ReadonlySet<string> = new Set<TaskFilter>(["needs_you", "ready", "in_motion", "stuck", "discussions", "backlog", "done", "cancelled"]);

/** The All tasks `group` in a view query (`Route.viewQuery`), when it is one the view knows. */
export function filterFrom(viewQuery: string | null): TaskFilter | null {
  const group = new URLSearchParams(viewQuery ?? "").get("group");
  return group !== null && FILTERS.has(group) ? (group as TaskFilter) : null;
}
