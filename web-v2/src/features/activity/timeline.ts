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

/** Consecutive events of one task (or of the board's rooms when `taskId` is null), newest first. */
export interface ActivityGroup {
  /** The oldest event's id: stays the same while newer events join the group on top. */
  key: string;
  taskId: string | null;
  events: PublicEvent[];
}

/** One event as words: `<agent> <verb> <sha> <after>`, and the message text a snippet shows. */
export interface EventLine {
  /** The agent an event without an author is about, such as the one who was reminded. */
  about?: string;
  verb: string;
  sha: string | null;
  /** The rest of a sentence that goes on after its commit. */
  after?: string;
  text: string | null;
}

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const fullDateTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  hourCycle: "h23", timeZoneName: "short",
});

function startOfDay(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/** Show the viewer's local time, with just enough of the date to distinguish updates on other days. */
export function activityTimestamp(iso: string, now: number): { label: string; title: string } | null {
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return null;
  const today = new Date(now);
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  const day = startOfDay(date);
  const time = clock.format(date);
  const full = fullDateTime.format(date);
  if (day === startOfDay(today)) return { label: time, title: full };
  if (day === yesterday.getTime()) return { label: `Yesterday ${time}`, title: full };
  const month = months[date.getMonth()];
  const year = date.getFullYear() === today.getFullYear() ? "" : ` ${date.getFullYear()}`;
  return { label: `${date.getDate()} ${month}${year} ${time}`, title: full };
}

/** Keep consecutive events of one task together, in the order the feed supplies, even across a date or page boundary. */
export function buildTimeline(events: readonly PublicEvent[]): ActivityGroup[] {
  const groups: ActivityGroup[] = [];
  for (const event of events) {
    const group = groups.at(-1);
    if (group !== undefined && group.taskId === event.task_id) {
      group.events.push(event);
      group.key = event.id;
    } else {
      groups.push({ key: event.id, taskId: event.task_id, events: [event] });
    }
  }
  return groups;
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

function field(payload: unknown, name: string): string | null {
  if (typeof payload !== "object" || payload === null) return null;
  const value = (payload as Record<string, unknown>)[name];
  return typeof value === "string" && value.length > 0 ? value : null;
}

const SYSTEM_VERBS: Readonly<Record<string, string>> = {
  claim: "claimed it",
  "claim.reclaimed": "reclaimed it",
  pickup: "picked it up",
  takeover: "took it over",
  "coordinator.replaced": "replaced the coordinator",
  "lead.replaced": "replaced the lead",
  "team.replaced": "replaced the team",
  "task.assign": "assigned the task",
  "task.parked": "moved it to Backlog",
  "task.promoted": "moved it to Ready",
  "task.grant": "granted a file",
  "team.member": "changed the team",
  "review.pool": "set the review pool",
  "review.accept": "accepted the review",
  "claim.released": "gave the claim back",
  "task.own": "added a file to the task",
  "doc.create": "wrote a document",
  "doc.update": "changed a document",
  "doc.restore": "brought back an older version of a document",
  "doc.comment": "commented on a document",
  "doc.resolve": "settled a comment on a document",
  "doc.review.verdict": "reviewed a document",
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

/** A line for an event the board wrote itself: it names the agent when the event holds one. */
function about(name: string | null, verb: string, unnamed: string): EventLine {
  return name === null ? { verb: unnamed, sha: null, text: null } : { about: name, verb, sha: null, text: null };
}

const DISCUSSION_VERBS: Readonly<Record<string, string>> = { post: "replied", "task.create": "opened the discussion" };

/**
 * Words for one event. A kind this page does not know stays visible and says what it can: the task or the board was
 * updated. In a discussion task, posts are replies.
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
      const sha = field(payload, "merged_commit");
      return sha === null ? { verb: "closed it without a merge", sha: null, text: null } : { verb: "merged", sha, text: null };
    }
    case "verdict": {
      const verb = field(payload, "result") === "pass" ? "passed review on" : "sent findings on";
      return shaLine(verb, field(payload, "commit"), field(payload, "text"));
    }
    case "review.request":
      return shaLine("asked for review on", field(payload, "commit"));
    case "review.withdraw": {
      const [sha, text] = [field(payload, "commit"), field(payload, "reason")];
      return sha === null ? { verb: "took the review back", sha, text } : { verb: "took the review of", sha, after: "back", text };
    }
    case "pr.opened":
      return shaLine("opened a PR on", field(payload, "head"));
    case "pickup.nudge":
      return about(field(payload, "target"), "was reminded to pick it up", "still waits for someone to pick it up");
    case "state.stale":
      return about(field(payload, "agent"), "'s claim expired", "claim expired");
    case "claim.lost": {
      const next = field(payload, "replacement_agent");
      return next === null ? about(field(payload, "agent"), "lost the claim", "the claim was lost") : about(next, "took over the claim", "");
    }
    case "task.move": {
      const builder = field(payload, "builder");
      return { verb: builder === null ? "handed the task over" : `handed the task over to ${builder}`, sha: null, text: null };
    }
    case "doc.review.request": {
      const reviewer = field(payload, "reviewer");
      return { verb: `asked ${reviewer === null ? "" : `${reviewer} `}for a review of a document`, sha: null, text: null };
    }
    default:
      return { verb: SYSTEM_VERBS[type] ?? (event.task_id === null ? "updated the board" : "updated the task"), sha: null, text: null };
  }
}

/**
 * Carry each group's key over from the last render, so a run keeps its identity (and the focus inside it) while it
 * grows at either end. `memory` maps event id to the key its group had. A group takes the first remembered key among
 * its events that no earlier group has taken; a run that split keeps the key in one half and the other half gets its
 * own. The returned memory holds only the events given, so it stays as large as the loaded feed.
 */
export function keepKeys(
  groups: readonly ActivityGroup[],
  memory: ReadonlyMap<string, string>,
): { groups: ActivityGroup[]; memory: Map<string, string> } {
  const taken = new Set<string>();
  const next = new Map<string, string>();
  const out = groups.map((group) => {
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
  });
  return { groups: out, memory: next };
}
