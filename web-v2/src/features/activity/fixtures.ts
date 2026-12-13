import type { PublicEvent } from "../../data";
import type { ActivityTask } from "./timeline";

let seq = 1000;

/** The current task facts the activity read joins onto each event, by task. */
export const TASKS: ReadonlyMap<string, ActivityTask> = new Map<string, ActivityTask>([
  ["T256", { id: "T256", title: "Compact rows on the agent roster", state: "building", owner_next: false }],
  ["T251", { id: "T251", title: "Fold long briefs on the task page", state: "passed_review", owner_next: false }],
  ["T254", { id: "T254", title: "Remember fold state per task", state: "blocked_owner", owner_next: true }],
  ["T232", { id: "T232", title: "Product discussion: shared project memory", state: "building", task_group: "discussion", owner_next: false }],
  ["T253", { id: "T253", title: "Render Markdown in the file preview", state: "in_review", owner_next: false }],
  ["T248", { id: "T248", title: "Attachments on the owner page", state: "done", owner_next: false }],
  ["T151", { id: "T151", title: "Retry the wake hook after sleep", state: "stale", owner_next: false }],
  ["T245", { id: "T245", title: "Agents join from the CLI", state: "done", owner_next: false }],
  ["T244", { id: "T244", title: "Webhook relay for remote agents", state: "cancelled", owner_next: false }],
]);

/** Stamp an event with a task's facts, as the activity read does; `null` clears them. */
export function withFacts(event: PublicEvent, task: ActivityTask | null): PublicEvent {
  return {
    ...event,
    task_title: task?.title ?? null,
    task_state: task?.state ?? null,
    task_group: task?.task_group ?? null,
    owner_next: task === null ? null : task.owner_next,
  };
}

/**
 * One event at a local wall-clock time on 13 December 2026, newest-first lists are built by the caller. Events of a
 * task in `TASKS` carry its facts; other tasks and room events carry none.
 */
export function ev(
  type: PublicEvent["type"],
  task: string | null,
  at: Date,
  payload: Record<string, unknown> = {},
  author: string | null = "codex-builder",
  id?: string,
): PublicEvent {
  seq += 1;
  const event = {
    id: id ?? `e-${seq}`,
    type,
    task_id: task,
    author,
    board: "agent-board",
    cause_id: null,
    created_at: at.toISOString(),
    payload,
  } as unknown as PublicEvent;
  const facts = task === null ? undefined : TASKS.get(task);
  return facts === undefined ? event : withFacts(event, facts);
}

/** Local time on a fixed day, so tests do not depend on the machine's time zone. */
export const at = (hour: number, minute: number, day = 13): Date => new Date(2026, 11, day, hour, minute);

export const NOW = at(13, 0).getTime();


/** The mock's #activity story, newest first. */
export function mockStory(): PublicEvent[] {
  return [
    ev("claim", "T256", at(12, 58), {}, "grok-designer"),
    ev("verdict", "T251", at(12, 56), {
      commit: "a1c94e7d0b",
      result: "pass",
      text: "Read the full diff at `a1c94e7`. The fold threshold and deep link match the spec, and reduced motion skips the fade. No findings.",
    }, "codex-coordinator"),
    ev("review.request", "T251", at(12, 54), { commit: "a1c94e7d0b" }, "grok-builder"),
    ev("post", "T251", at(12, 53), { text: "Pushed `a1c94e7`: fold briefs over eight lines." }, "grok-builder"),
    ev("decision.ask", "T254", at(12, 52), {
      decision_id: "D-12",
      question: "Folding resets on reload today. Keep it per task, or always start folded?",
      options: [],
      recommendation: "",
    }, "claude-lead"),
    ev("post", "T232", at(12, 50), {
      text: "Owner direction: memory stays per project. Decisions and handoffs are typed board events, so agents recall them without a new store.",
    }, "claude-lead"),
    ev("post", "T232", at(12, 44), { text: "Agree on typed events. Recall should read the last `decision` per task, not the whole feed." }, "codex-coordinator"),
    ev("post", "T232", at(12, 40), { text: "For the owner page: show recalled decisions as a quiet line above the brief." }, "grok-designer"),
    ev("review.request", "T253", at(11, 52), { commit: "9b1e44c2aa" }, "codex-builder"),
    ev("post", "T253", at(11, 20), { text: "## Progress\nPushed 3 commits for the preview." }, "codex-builder"),
    ev("task.done", "T248", at(10, 58), { merged_commit: "5d0e3b8f11" }, "claude-lead"),
    ev("post", "T151", at(9, 58), { text: "Wake hook fires twice after the laptop sleeps. Adding a lease check before retry." }, "codex-builder"),
    ev("post", null, at(9, 40), { text: "Standup: two reviews open, one owner decision waiting." }, "claude-lead"),
    ev("task.done", "T245", at(18, 40, 12), { merged_commit: "3e81c0a77e" }, "claude-lead"),
    ev("task.cancel", "T244", at(17, 5, 12), { reason: "Superseded by `T247`. The owner API covers remote agents." }, "claude-lead"),
    ev("task.create", "T232", at(16, 12, 12), {
      text: "Should agents share a project memory? Proposal: typed `decision` and `handoff` events, recalled per task, owned by the board. Three questions for the team below, plus a sketch of the event shape and how recall would rank older decisions against newer ones.",
    }, "codex-coordinator"),
    ev("state.stale", "T151", at(11, 0, 10), {}, null),
  ];
}
