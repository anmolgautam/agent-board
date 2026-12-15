// Pure mapping from T88 read shapes to the shell's shim shapes. No hooks, no fetching.
import type { IconName } from "../../components/icon";
import type { PendingItem, PresenceItem, PublicEvent, TaskCounts, TaskState, TaskSummary } from "../../data";
import { ellipsize } from "../../lib/utils";
import type { Burst, NeedsYou, Person, QuietEntry, Space, TaskGroup, TaskItem, Tone, WhoEntry } from "./types";

export const GROUPS: readonly { key: TaskState; label: string; icon: IconName; tone: Tone; collapsed: boolean }[] = [
  { key: "blocked_owner", label: "Needs you", icon: "merge", tone: "owner", collapsed: false },
  { key: "building", label: "Building", icon: "hammer", tone: "muted", collapsed: false },
  { key: "fixing", label: "Fixing", icon: "hammer", tone: "find", collapsed: false },
  { key: "in_review", label: "In review", icon: "eye", tone: "muted", collapsed: false },
  { key: "passed_review", label: "Passed review", icon: "check", tone: "pass", collapsed: false },
  { key: "ready", label: "Ready", icon: "circle", tone: "muted", collapsed: true },
  { key: "backlog", label: "Backlog", icon: "circle", tone: "muted", collapsed: true },
  { key: "stale", label: "Stale", icon: "clock", tone: "muted", collapsed: true },
  { key: "done", label: "Done", icon: "check", tone: "muted", collapsed: true },
  { key: "cancelled", label: "Cancelled", icon: "circle", tone: "muted", collapsed: true },
];

const OUTSIDE_OPEN: readonly TaskState[] = ["backlog", "done", "cancelled"];
const TEXT_LIMIT = 160;

import { slotOf } from "../../lib/agent-colour";
export { slotOf };


export function person(name: string): Person {
  return { name, slot: slotOf(name) };
}

function item(task: TaskSummary): TaskItem {
  return {
    id: task.id,
    title: task.title,
    space: task.board,
    builder: task.builder === null ? null : person(task.builder),
    reviewer: task.reviewer === null ? null : person(task.reviewer),
    owner: null,
  };
}

export type GroupPage = { rows: TaskSummary[]; hasMore: boolean };

export function groupsFrom(counts: TaskCounts | undefined, pages: Record<string, GroupPage | undefined>): TaskGroup[] {
  // A group whose rows are not loaded is left out: the caller reports it, it is never an empty group.
  return GROUPS.filter((group) => pages[group.key] !== undefined).map((group) => {
    const page = pages[group.key];
    const count = counts?.[group.key];
    return {
      key: group.key,
      label: group.label,
      icon: group.icon,
      tone: group.tone,
      count: count === undefined ? null : count.count,
      capped: count?.capped ?? false,
      items: (page?.rows ?? []).map(item),
      hasMore: page?.hasMore ?? false,
      collapsedByDefault: group.collapsed,
    };
  }).filter((group) => (group.count ?? 0) > 0 || group.items.length > 0);
}

/** The only space the API has: everything. `open` is a lower bound when a counted state is capped. */
export function allSpace(counts: TaskCounts | undefined): Space {
  const open = (Object.entries(counts ?? {}) as [TaskState, { count: number; capped: boolean }][]).filter(([state]) => !OUTSIDE_OPEN.includes(state));
  return {
    id: "all",
    name: "All spaces",
    open: open.reduce((sum, [, value]) => sum + value.count, 0),
    capped: open.some(([, value]) => value.capped),
    unread: false,
  };
}

const hhmm = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

function timeOf(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? hhmm.format(date) : "";
}

function clip(text: string): string {
  return text.length > TEXT_LIMIT ? ellipsize(text.slice(0, TEXT_LIMIT - 1)) : text;
}

function short(commit: string): string {
  return commit.slice(0, 7);
}

/** `merged_commit` is null when the lead closed the task without a merge. */
function doneText(commit: string | null): string {
  return commit === null ? "Closed without merge" : `Merged ${short(commit)}`;
}

function textOf(event: PublicEvent): string {
  switch (event.type) {
    case "task.create":
    case "post":
      return event.payload.text;
    case "verdict":
      return `${event.payload.result === "pass" ? "Pass" : "Findings"} on ${short(event.payload.commit)}. ${event.payload.text}`;
    case "review.request":
      return `Review requested for ${short(event.payload.commit)}`;
    case "question.ask":
    case "decision.ask":
      return event.payload.question;
    case "question.answer":
    case "decision.answer":
      return event.payload.answer;
    case "task.assign":
      return "Assigned the task";
    case "task.cancel":
      return `Cancelled: ${event.payload.reason}`;
    case "task.done":
      return doneText(event.payload.merged_commit);
    default:
      return event.type.replace(/[._]/g, " ");
  }
}

function milestoneOf(event: PublicEvent): { kind: Burst["kind"]; milestone: string } | null {
  if (event.type === "task.done") {
    const commit: string | null = event.payload.merged_commit;
    return { kind: "merge", milestone: commit === null ? "Closed without merge" : "Merged" };
  }
  if (event.type === "verdict" && event.payload.result === "pass") return { kind: "pass", milestone: "Passed" };
  if (event.type === "decision.ask") return { kind: "owner", milestone: "Your decision" };
  return null;
}

/** Fold consecutive events on one task into one row. `events` is newest first, as the API gives it. */
export function burstsFrom(events: PublicEvent[], titles: ReadonlyMap<string, string>, board: string): Burst[] {
  const bursts: { events: PublicEvent[] }[] = [];
  for (const event of events) {
    if (event.task_id === null) continue;
    const last = bursts.at(-1);
    if (last !== undefined && last.events[0]?.task_id === event.task_id) last.events.push(event);
    else bursts.push({ events: [event] });
  }
  return bursts.map(({ events: group }) => {
    const newest = group[0] as PublicEvent;
    const task = newest.task_id as string;
    const names = [...new Set(group.map((event) => event.author ?? "board"))];
    const mark = group.map(milestoneOf).find((value) => value !== null) ?? null;
    return {
      id: newest.id,
      task,
      space: board,
      title: titles.get(task) ?? task,
      events: group.length,
      who: names.map(person),
      last: newest.author ?? "board",
      text: clip(textOf(newest)),
      time: timeOf(newest.created_at),
      kind: mark?.kind ?? "post",
      milestone: mark?.milestone ?? null,
      fresh: false,
    };
  });
}

export function whoFrom(presence: PresenceItem[]): { who: WhoEntry[]; quiet: QuietEntry[]; inactive: number } {
  const who: WhoEntry[] = [];
  const quiet: QuietEntry[] = [];
  let inactive = 0;
  for (const agent of presence) {
    if (agent.status === "active" || agent.status === "waiting") {
      who.push({
        name: agent.name,
        slot: slotOf(agent.name),
        task: agent.claims[0]?.task ?? null,
        status: agent.status,
        live: agent.status === "active",
        waiting: agent.status === "waiting",
        lead: agent.roles.includes("lead"),
      });
    } else if (agent.status === "quiet") quiet.push({ name: agent.name, slot: slotOf(agent.name), status: "quiet" });
    else inactive += 1;
  }
  return { who, quiet, inactive };
}

/** The first outstanding question or decision that sits on a task. */
export function needsYouFrom(pending: PendingItem[]): NeedsYou | null {
  const first = pending.find((entry) => /^T[0-9]+$/.test(entry.thread_id));
  if (first === undefined) return null;
  const kind = first.kind === "decision.ask" ? "Decision waiting" : "Question waiting";
  const since = timeOf(first.asked_at);
  return { taskId: first.thread_id, title: clip(first.question), detail: since === "" ? kind : `${kind}, asked at ${since}` };
}
