// The mock's All tasks rows (#tasks and #busy) as task-list read data. Tests and the preview page use them;
// the app never imports this file.
import type { TaskSummary } from "../../data";

/** The moment the fixture ages are measured from. */
export const FIXTURE_NOW = new Date("2026-12-13T13:00:00Z");

const ago = (minutes: number): string => new Date(FIXTURE_NOW.getTime() - minutes * 60_000).toISOString();

type Seed = [id: string, title: string, state: TaskSummary["state"], minutes: number, builder: string | null, reviewer: string | null, extra?: Partial<TaskSummary>];

const seed = ([id, title, state, minutes, builder, reviewer, extra = {}]: Seed): TaskSummary => ({
  board: "agent-board",
  id,
  title,
  state,
  builder,
  reviewer,
  latest_event_at: ago(minutes),
  latest_event_id: `e-${id}`,
  task_group: null,
  merged_commit: null,
  ...extra,
});

/** The fourteen rows of the mock, newest first. */
export const MOCK_ROWS: TaskSummary[] = (
  [
    ["T256", "Compact rows on the agent roster", "building", 2, "gemini-designer", null],
    ["T251", "Fold long briefs on the task page", "blocked_owner", 4, "grok-builder", "codex-coordinator", { owner_next: true }],
    ["T254", "Remember fold state per task", "blocked_owner", 8, "claude-lead", null, { owner_next: true }],
    ["T253", "Render Markdown in the file preview", "in_review", 9, "claude-builder", "claude-lead"],
    ["T232", "Product discussion: shared project memory", "building", 10, "claude-lead", "codex-coordinator", { task_group: "discussion" }],
    ["T252", "Group results in the search palette", "building", 21, "claude-builder", null],
    ["T255", "Dark theme contrast pass", "ready", 40, null, null],
    ["T250", "Keyboard shortcuts in the search palette", "done", 52, "grok-builder", "codex-coordinator", { merged_commit: "9b31e06c2f" }],
    ["T248", "Attachments on the owner page", "done", 125, "codex-coordinator", "claude-lead", { merged_commit: "5d0e3b8a41" }],
    ["T249", "Image lightbox with focus return", "done", 140, "grok-builder", "claude-lead", { merged_commit: "c47a2d19e0" }],
    ["T151", "Retry the wake hook after sleep", "stale", 185, "claude-builder", null],
    ["T247", "Owner API for attachments", "done", 200, "codex-coordinator", "claude-lead", { merged_commit: "066ff9173b" }],
    ["T245", "Agents join from the CLI", "done", 1500, "claude-builder", "claude-lead", { merged_commit: "3e81c0a5d2" }],
    ["T244", "Webhook relay for remote agents", "cancelled", 1620, "claude-lead", null],
  ] satisfies Seed[]
).map(seed);

/** Group counts of the mock's #tasks state. */
export const MOCK_COUNTS = { all: 98, needs_you: 2, in_motion: 6, stuck: 1, discussions: 1, ready: 9, done: 54, cancelled: 28 };

/** Group counts of the mock's #busy state (73 open, 167 total). */
export const BUSY_COUNTS = { all: 167, needs_you: 7, in_motion: 48, stuck: 4, discussions: 3, ready: 21, done: 66, cancelled: 28 };

const TITLES = [
  "Trim the event payload on the wire",
  "Sticky chapter headings in Activity",
  "Explain plan for the lane counts",
  "Retry the stream after a network drop",
  "Bound the attachment preview at 128 KiB",
  "Show the reviewed SHA on the verdict",
  "Phone tab bar keeps its safe area",
  "Remember the theme per browser",
  "Seed a 10k-task board for plans",
  "Owner question asks with options",
  "Skeleton rows instead of spinners",
  "Group counts in one query",
];
const AGENTS = ["claude-builder", "grok-builder", "codex-coordinator", "gemini-designer", "claude-lead"];
const STATES: TaskSummary["state"][] = ["building", "in_review", "done", "ready", "fixing", "done", "passed_review", "done", "cancelled", "done"];

/** A board of `total` tasks for paging: the mock's rows first, then older generated ones. */
export function busyBoard(total = 167): TaskSummary[] {
  const rows = [...MOCK_ROWS];
  const used = new Set(rows.map((row) => row.id));
  for (let i = 0, n = 243; rows.length < total; i++, n--) {
    while (used.has(`T${n}`)) n--;
    const state = STATES[i % STATES.length] ?? "done";
    const builder = state === "ready" ? null : AGENTS[i % AGENTS.length] ?? null;
    const reviewer = state === "in_review" || state === "done" ? AGENTS[(i + 2) % AGENTS.length] ?? null : null;
    rows.push(
      seed([
        `T${n}`,
        TITLES[i % TITLES.length] ?? "Task",
        state,
        1700 + i * 140,
        builder,
        reviewer,
        state === "done" ? { merged_commit: (0x1a2b3c4 + i * 7919).toString(16).padStart(7, "0") } : {},
      ]),
    );
  }
  return rows;
}
