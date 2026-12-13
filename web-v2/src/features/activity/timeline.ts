import type { PublicEvent, TaskState } from "../../data";

/** What Activity needs to know about a task to title and mark its group. */
export interface ActivityTask {
  id: string;
  title: string;
  state: TaskState;
  task_group?: string | null;
  /** An open owner decision waits on this task: the only source of the owner mark. */
  owner_next: boolean;
}

export type ChapterKind = "now" | "today" | "yesterday" | "date";

/** Consecutive events of one task (or of the board's rooms when `taskId` is null), newest first. */
export interface ActivityGroup {
  /** The oldest event's id: stays the same while newer events join the group on top. */
  key: string;
  taskId: string | null;
  events: PublicEvent[];
}

export interface ActivityChapter {
  key: string;
  kind: ChapterKind;
  label: string;
  /** A time range for Now and Earlier today, the date for Yesterday, nothing for older dates. */
  detail: string | null;
  groups: ActivityGroup[];
}

/** One event as words: `<author> <verb> <sha>`, and the message text a snippet shows. */
export interface EventLine {
  verb: string;
  sha: string | null;
  text: string | null;
}

const HOUR = 60 * 60 * 1000;
const MINUTE = 60 * 1000;

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
const dayParts = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });

function startOfDay(time: number): number {
  const date = new Date(time);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

function dayKey(time: number): string {
  const date = new Date(time);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** "Friday 11 December", with the year only when it is not the current one. */
function dayName(time: number, now: number): string {
  const parts = Object.fromEntries(dayParts.formatToParts(new Date(time)).map((part) => [part.type, part.value]));
  const name = `${parts.weekday} ${parts.day} ${parts.month}`;
  return new Date(time).getFullYear() === new Date(now).getFullYear() ? name : `${name} ${parts.year}`;
}

function timeOf(iso: string): number {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? 0 : time;
}

/** The time chapter an event belongs to, in the viewer's local day. */
export function chapterOf(iso: string, now: number): { key: string; kind: ChapterKind; label: string } {
  const time = timeOf(iso);
  if (now - time < HOUR) return { key: "now", kind: "now", label: "Now" };
  const today = startOfDay(now);
  if (time >= today) return { key: "today", kind: "today", label: "Earlier today" };
  const yesterday = startOfDay(today - 1);
  if (time >= yesterday) return { key: "yesterday", kind: "yesterday", label: "Yesterday" };
  return { key: dayKey(time), kind: "date", label: dayName(time, now) };
}

function detailOf(kind: ChapterKind, events: readonly PublicEvent[], now: number): string | null {
  if (kind === "date") return null;
  const first = events.at(-1);
  const last = events[0];
  if (first === undefined || last === undefined) return null;
  if (kind === "yesterday") return dayName(timeOf(last.created_at), now);
  const from = clock.format(new Date(timeOf(first.created_at)));
  const to = clock.format(new Date(timeOf(last.created_at)));
  return from === to ? to : `${from} to ${to}`;
}

/**
 * Fold a newest-first event list into time chapters of task groups. A run of one task's events stays one group
 * until another task (or the board) comes between or the chapter changes. Pass every loaded page merged into one
 * list (see `mergePages`), so a run that continues on the next page stays one group.
 */
export function buildTimeline(events: readonly PublicEvent[], now: number): ActivityChapter[] {
  const chapters: (ActivityChapter & { events: PublicEvent[]; base: string })[] = [];
  const used = new Map<string, number>();
  for (const event of events) {
    const where = chapterOf(event.created_at, now);
    let chapter = chapters.at(-1);
    if (chapter === undefined || chapter.base !== where.key) {
      // A feed whose times step backwards can revisit a chapter; its second run needs its own key.
      const seen = used.get(where.key) ?? 0;
      used.set(where.key, seen + 1);
      const key = seen === 0 ? where.key : `${where.key}-${seen}`;
      chapter = { ...where, key, base: where.key, detail: null, groups: [], events: [] };
      chapters.push(chapter);
    }
    chapter.events.push(event);
    const group = chapter.groups.at(-1);
    if (group !== undefined && group.taskId === event.task_id) {
      group.events.push(event);
      group.key = event.id;
    } else {
      chapter.groups.push({ key: event.id, taskId: event.task_id, events: [event] });
    }
  }
  return chapters.map(({ events: inChapter, base: _base, ...chapter }) => ({ ...chapter, detail: detailOf(chapter.kind, inChapter, now) }));
}

/**
 * Task facts from the events themselves: the activity read joins each task's current title, state, group and
 * owner-next onto its events. The newest event with facts speaks for its task, so a refreshed head page wins over an
 * older page read earlier. Room events and events without facts add nothing.
 */
export function factsOf(events: readonly PublicEvent[]): Map<string, ActivityTask> {
  const facts = new Map<string, ActivityTask>();
  for (const event of events) {
    const id = event.task_id;
    if (id === null || facts.has(id) || event.task_state === null || event.task_state === undefined) continue;
    facts.set(id, {
      id,
      title: event.task_title ?? "",
      state: event.task_state,
      task_group: event.task_group ?? null,
      owner_next: event.owner_next === true,
    });
  }
  return facts;
}

/** Join loaded pages (newest page first) into one list. An event repeated by an overlapping page appears once. */
export function mergePages(pages: readonly (readonly PublicEvent[])[]): PublicEvent[] {
  const seen = new Set<string>();
  const out: PublicEvent[] = [];
  for (const page of pages) {
    for (const event of page) {
      if (seen.has(event.id)) continue;
      seen.add(event.id);
      out.push(event);
    }
  }
  return out;
}

/** Expanded state is a set of event ids, so a group stays open when it grows on top or from an older page. */
export function isOpen(group: ActivityGroup, expanded: ReadonlySet<string>): boolean {
  return group.events.some((event) => expanded.has(event.id));
}

export function toggleGroup(group: ActivityGroup, expanded: ReadonlySet<string>): Set<string> {
  const next = new Set(expanded);
  if (isOpen(group, expanded)) for (const event of group.events) next.delete(event.id);
  else for (const event of group.events) next.add(event.id);
  return next;
}

/** "now", "2m", "3h" for today; a clock time for anything before today. */
export function ageLabel(iso: string, now: number): string {
  const time = timeOf(iso);
  if (time < startOfDay(now)) return clock.format(new Date(time));
  const age = now - time;
  if (age < MINUTE) return "now";
  if (age < HOUR) return `${Math.floor(age / MINUTE)}m`;
  return `${Math.floor(age / HOUR)}h`;
}

function field(payload: unknown, name: string): string | null {
  if (typeof payload !== "object" || payload === null) return null;
  const value = (payload as Record<string, unknown>)[name];
  return typeof value === "string" && value.length > 0 ? value : null;
}

const short = (sha: string | null): string | null => (sha === null ? null : sha.slice(0, 7));

const SYSTEM_VERBS: Readonly<Record<string, string>> = {
  claim: "claimed it",
  "claim.lost": "lost the claim",
  "claim.reclaimed": "reclaimed it",
  pickup: "picked it up",
  "pickup.nudge": "was nudged to pick it up",
  "state.stale": "claim expired",
  takeover: "took it over",
  "coordinator.replaced": "replaced the coordinator",
  "lead.replaced": "replaced the lead",
  "team.replaced": "replaced the team",
  "task.assign": "assigned the task",
  "task.grant": "granted a file",
  "team.member": "changed the team",
  "review.pool": "set the review pool",
  "review.accept": "accepted the review",
};

const MESSAGE_VERBS: Readonly<Record<string, readonly [verb: string, field: string]>> = {
  "task.create": ["opened the task", "text"],
  post: ["posted", "text"],
  "question.ask": ["asked a question", "question"],
  "question.answer": ["answered", "answer"],
  "decision.ask": ["asked you", "question"],
  "decision.answer": ["answered the decision", "answer"],
  "task.cancel": ["cancelled it", "reason"],
};

/** A verb ending in "on" drops it when the commit is missing: "passed review", not "passed review on". */
function shaLine(verb: string, sha: string | null, text: string | null = null): EventLine {
  return { verb: sha === null ? verb.replace(/ on$/, "") : verb, sha, text };
}

const DISCUSSION_VERBS: Readonly<Record<string, string>> = { post: "replied", "task.create": "opened the discussion" };

/**
 * Words for one event. Unknown types and malformed payloads read as a quiet "updated it", never an error. In a
 * discussion task, posts are replies.
 */
export function eventLine(event: PublicEvent, { discussion = false }: { discussion?: boolean } = {}): EventLine {
  const type: string = event.type;
  const payload: unknown = event.payload;
  const message = MESSAGE_VERBS[type];
  if (message !== undefined) {
    const verb = (discussion ? DISCUSSION_VERBS[type] : undefined) ?? message[0];
    return { verb, sha: null, text: field(payload, message[1]) };
  }
  switch (type) {
    case "task.done": {
      const sha = short(field(payload, "merged_commit"));
      return sha === null ? { verb: "closed it without a merge", sha: null, text: null } : { verb: "merged", sha, text: null };
    }
    case "verdict": {
      const verb = field(payload, "result") === "pass" ? "passed review on" : "sent findings on";
      return shaLine(verb, short(field(payload, "commit")), field(payload, "text"));
    }
    case "review.request":
      return shaLine("asked for review on", short(field(payload, "commit")));
    case "pr.opened":
      return shaLine("opened a PR on", short(field(payload, "head")));
    default:
      return { verb: SYSTEM_VERBS[type] ?? "updated it", sha: null, text: null };
  }
}

/**
 * Carry each group's key over from the last render, so a run keeps its identity (and the focus inside it) while it
 * grows at either end. `memory` maps event id to the key its group had. A group takes the first remembered key among
 * its events that no earlier group has taken; a run that split keeps the key in one half and the other half gets its
 * own. The returned memory holds only the events given, so it stays as large as the loaded feed.
 */
export function keepKeys(
  chapters: readonly ActivityChapter[],
  memory: ReadonlyMap<string, string>,
): { chapters: ActivityChapter[]; memory: Map<string, string> } {
  const taken = new Set<string>();
  const next = new Map<string, string>();
  const out = chapters.map((chapter) => ({
    ...chapter,
    groups: chapter.groups.map((group) => {
      let key = group.key;
      for (const event of group.events) {
        const old = memory.get(event.id);
        if (old !== undefined && !taken.has(old)) {
          key = old;
          break;
        }
      }
      if (taken.has(key)) key = `${group.key}+${taken.size}`;
      taken.add(key);
      for (const event of group.events) next.set(event.id, key);
      return key === group.key ? group : { ...group, key };
    }),
  }));
  return { chapters: out, memory: next };
}
