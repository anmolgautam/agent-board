// The mock's All tasks rows (#tasks and #busy) as task-list read data, and a stand-in task-list read over them.
// Tests and the preview page use them; the app never imports this file.
import { ApiError, type ReadAdapter, type TaskCatalogGroup, type TaskGroup, type TaskPage, type TaskSummary, type TasksQuery } from "../../data";
import { CATALOG_GROUPS } from "./query";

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
  commit: extra.commit ?? (extra.merged_commit ? { sha: extra.merged_commit, kind: "merged" } : null),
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
export const MOCK_COUNTS = { all: 98, open: 16, closed: 82, open_discussions: 1, needs_you: 2, in_motion: 6, stuck: 1, discussions: 1, ready: 9, backlog: 0, done: 54, cancelled: 28 };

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

/** The lane a task sits in, as the catalog projects it: owner-next first, then stuck, open discussions, the rest. */
function laneOf(task: TaskSummary): TaskGroup | null {
  if (task.state === "backlog") return null;
  if (task.owner_next === true) return "needs_you";
  if (task.state === "stale") return "stuck";
  if (task.state === "done" || task.state === "cancelled") return null;
  if (task.task_group === "discussion") return "discussions";
  return task.state === "ready" ? "ready" : "in_motion";
}

/** The read's group filter. Discussions and the finished groups are their own predicates, so they overlap. */
export function inGroup(task: TaskSummary, group: TaskCatalogGroup): boolean {
  const closed = task.state === "done" || task.state === "cancelled";
  const open = !closed && task.state !== "backlog";
  if (group === "open") return open;
  if (group === "closed") return closed;
  if (group === "open_discussions") return open && task.task_group === "discussion";
  if (group === "discussions") return task.state !== "backlog" && task.task_group === "discussion";
  if (group === "backlog" || group === "done" || group === "cancelled") return task.state === group;
  return laneOf(task) === group;
}

const idNumber = (task: TaskSummary): number => Number(task.id.slice(1));
const sortValue = (task: TaskSummary, sort: TasksQuery["sort"]): string =>
  sort === "updated" ? task.latest_event_at ?? "" : String(idNumber(task)).padStart(9, "0");

function matches(task: TaskSummary, q: string): boolean {
  const needle = q.toLowerCase();
  return [task.id, task.title, task.builder ?? "", task.reviewer ?? "", task.merged_commit ?? ""].some((field) => field.toLowerCase().includes(needle));
}

/**
 * A stand-in task-list read: filter before limit, group counts scoped to the search, and keyset cursors of
 * (sort key, task ID), so a page before a cursor never changes but the head moves when tasks change.
 * `rows` is live: change it and the next read sees it. `hold(page)` parks reads (all, or only the head page)
 * until released; `onRead(read)` runs just before a read is served; `fail(page)` makes
 * the next read of the head page, or of any later page, fail with a non-retryable error. `skew` is added to every
 * group count, to stand in for counts that disagree with the rows.
 */
export function taskServer(initial: TaskSummary[]) {
  const server = {
    rows: [...initial],
    calls: [] as TasksQuery[],
    gate: null as Promise<void> | null,
    gated: "all" as "all" | "head",
    onRead: null as ((query: TasksQuery) => void) | null,
    failures: new Set<"head" | "next">(),
    skew: 0,
    hold(page: "all" | "head" = "all"): () => void {
      let release = () => {};
      server.gated = page;
      server.gate = new Promise((resolve) => {
        release = () => {
          server.gate = null;
          resolve();
        };
      });
      return release;
    },
    fail(page: "head" | "next"): void {
      server.failures.add(page);
    },
    async tasks(query: TasksQuery = {}): Promise<TaskPage> {
      server.calls.push(query);
      if (server.gate !== null && (server.gated === "all" || query.before === undefined)) await server.gate;
      server.onRead?.(query);
      if (server.failures.delete(query.before === undefined ? "head" : "next")) throw new ApiError(400, "invalid_input", "The read failed.");
      const sort = query.sort ?? "id";
      const searched = server.rows.filter((task) => (query.board === undefined || task.board === query.board) && matches(task, query.q ?? ""));
      const counts = Object.fromEntries([
        ["all", searched.length + server.skew],
        ...CATALOG_GROUPS.map((group) => [group, searched.filter((task) => inGroup(task, group)).length + server.skew]),
      ]);
      const key = (task: TaskSummary) => `${sortValue(task, sort)}|${String(idNumber(task)).padStart(9, "0")}`;
      const order = searched
        .filter((task) => query.group === undefined || inGroup(task, query.group))
        .sort((a, b) => key(b).localeCompare(key(a)));
      const after = query.before === undefined ? order : order.filter((task) => key(task) < (query.before ?? ""));
      const limit = query.limit ?? 50;
      // Copies, as a real read sends: a changed task is a new object.
      const items = after.slice(0, limit).map((task) => ({ ...task }));
      const last = items[items.length - 1];
      return {
        items,
        next_cursor: after.length > limit && last !== undefined ? key(last) : null,
        group_counts: counts as TaskPage["group_counts"],
      };
    },
  };
  const refuse = () => Promise.reject(new ApiError(404, "not_found", "Not served here."));
  const adapter: ReadAdapter = {
    tasks: (query) => server.tasks(query),
    overview: refuse, lane: refuse, taskDetail: refuse, thread: refuse, activity: refuse, commitLinks: async () => ({ items: [] }),
    presence: refuse, pending: refuse, boards: refuse, session: refuse, bootstrap: refuse,
  };
  return { server, adapter };
}
