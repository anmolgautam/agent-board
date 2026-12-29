// Lane fixtures for the lane tests and the preview page. Never imported by production code.
import { ALL_WORKS, type NeedsYou, type TaskSummary } from "../../data";
import type { LiveActivity } from "../../components/live-pill";
import type { LaneGroup } from "./model";

/** 13 Dec 2026, 13:00 local: every fixture age is measured from here. */
export const NOW = new Date(2026, 11, 13, 13, 0, 0);

const minutesAgo = (minutes: number): string => new Date(NOW.getTime() - minutes * 60_000).toISOString();

export function task(id: string, title: string, state: TaskSummary["state"], ago: number, extra: Partial<TaskSummary> = {}): TaskSummary {
  return { board: "agent-board", id, title, state, builder: null, reviewer: null, latest_event_at: minutesAgo(ago), latest_event_id: `e-${id}`, ...extra };
}

const secondsAgo = (seconds: number): string => new Date(Date.now() - seconds * 1000).toISOString();

/** A task as the API will serve it once it carries an activity list. */
const withLive = (row: TaskSummary, activity: LiveActivity[]): TaskSummary => ({ ...row, activity });

/** Live activity for the In motion fixtures, timed against the real clock because the preview shows it live. */
const live = (agent: string, phrase: string, source: LiveActivity["source"], freshness: LiveActivity["freshness"], ago: number | null): LiveActivity[] =>
  [{ agent, phrase, source, freshness, since: ago === null ? null : secondsAgo(ago) }];

/** The mock's default lane: two owner decisions, one stuck claim, three in motion, one discussion. */
export const LANE: LaneGroup[] = [
  {
    key: "needs_you",
    count: 2,
    preview: [
      task("T254", "Keep folded briefs open after reload?", "building", 8, { builder: "grok-builder", owner_next: true }),
      task("T251", "Fold long briefs on the task page", "passed_review", 4, { builder: "grok-builder", reviewer: "codex-coordinator", owner_next: true }),
    ],
  },
  { key: "stuck", count: 1, preview: [task("T151", "Retry the wake hook after sleep", "stale", 180, { builder: "codex-builder" })] },
  {
    key: "in_motion",
    count: 3,
    preview: [
      withLive(task("T253", "Render Markdown in the file preview", "in_review", 9, { builder: "codex-builder", reviewer: "claude-lead", review_picked_up_at: minutesAgo(3) }), live("claude-lead", "reviewing 4e1c2a9", "review", "active", 190)),
      withLive(task("T252", "Group results in the search palette", "building", 21, { builder: "codex-builder" }), live("codex-builder", "waiting for suite", "slot", "waiting", null)),
      withLive(task("T256", "Compact rows on the agent roster", "building", 2, { builder: "grok-designer" }), live("grok-designer", "running the suite", "slot", "active", 125)),
    ],
  },
  { key: "discussions", count: 1, preview: [task("T232", "Shared project memory", "building", 10)] },
  {
    key: "ready",
    count: 9,
    preview: [
      task("T255", "Dark theme contrast pass", "ready", 40),
      task("T257", "Empty state for a new board", "ready", 60),
      task("T258", "Copy a SHA from the activity feed", "ready", 120),
    ],
  },
  {
    key: "merged_today",
    count: 4,
    preview: [
      task("T250", "Keyboard shortcuts in the search palette", "done", 52, { merged_commit: "9b31e06d4c2a17f0b8e3a5c6d7e8f9a0b1c2d3e4" }),
      task("T248", "Attachments on the owner page", "done", 98, { merged_commit: "5d0e3b8" }),
      task("T249", "Image lightbox with focus return", "done", 149, { merged_commit: "c47a2d1" }),
      task("T247", "Owner API for attachments", "done", 193, { merged_commit: "066ff91" }),
    ],
  },
];

const many = (prefix: number, count: number, state: TaskSummary["state"], title: string, extra: Partial<TaskSummary> = {}): TaskSummary[] =>
  Array.from({ length: count }, (_, index) => task(`T${prefix + index}`, `${title} ${index + 1}`, state, 5 + index * 7, extra));

/** The `#busy` acceptance load: 73 open, 167 in total. The server sends more rows than the lane may show. */
export const BUSY: LaneGroup[] = [
  { key: "needs_you", count: 7, preview: [...LANE[0]!.preview, task("T263", "Pick a default idle timeout for agents", "building", 1, { owner_next: true }), ...many(300, 6, "building", "Owner question", { owner_next: true })] },
  {
    key: "stuck",
    count: 4,
    preview: [
      LANE[1]!.preview[0]!,
      task("T260", "Reconnect the event stream after a 502", "stale", 120, { builder: "grok-builder" }),
      task("T261", "Trim attachment previews to 128 KiB", "stale", 72, { builder: "codex-builder" }),
      task("T262", "Retry the review pool after a timeout", "stale", 50, { builder: "grok-builder" }),
    ],
  },
  { key: "in_motion", count: 38, preview: [...LANE[2]!.preview, ...many(400, 9, "building", "Busy build", { builder: "codex-builder" })] },
  { key: "discussions", count: 3, preview: [LANE[3]!.preview[0]!, task("T233", "Release cadence for 0.9", "building", 60), task("T234", "Naming the review desks", "building", 90), task("T235", "Fourth", "building", 99)] },
  { key: "ready", count: 21, preview: many(500, 8, "ready", "Ready task") },
  { key: "merged_today", count: 12, preview: many(600, 8, "done", "Merged task") },
];

/** All clear: nothing waits on the owner, and nothing is stuck. */
export const CLEAR: LaneGroup[] = [
  { key: "needs_you", count: 0, preview: [] },
  { key: "stuck", count: 0, preview: [] },
  LANE[2]!,
  LANE[3]!,
  LANE[4]!,
  { ...LANE[5]!, count: 5 },
];

/** The server's one Needs you list for `groups`: their rows, plus a wake request from each named agent. */
export function needsOf(groups: readonly LaneGroup[], agents: readonly string[] = [], askedAt: string | null = null): NeedsYou {
  const group = groups.find(({ key }) => key === "needs_you");
  const rows = group?.preview ?? [];
  const asked_at = askedAt ?? minutesAgo(4);
  const decisions = rows.filter((row) => row.owner_next).map((row) => ({ decision_id: `D-${row.id.slice(1)}`, question: row.title, asked_at, task: row }));
  const merges = rows.filter((row) => !row.owner_next);
  return {
    count: group?.count ?? 0, capped: false,
    decisions: { count: decisions.length, items: decisions }, merges: { count: merges.length, items: merges },
    wake_requests: { count: agents.length, items: agents.map((agent) => ({ agent, asked_at, command: `board wake approve ${agent}`, fix: { say: "Run this in your own terminal:", text: `board wake approve ${agent}`, kind: "run", then: "Then type its name." } })) },
    ...ALL_WORKS,
  };
}
