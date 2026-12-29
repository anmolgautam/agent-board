import t71 from "../fixtures/t71.json";
import { ApiError } from "./adapters";
import type {
  BoardItem, CommitLinkList, LaneKey, NeedsYou, Overview, PageQuery, PendingItem, PresenceCount, PresenceItem, PublicEvent,
  ReadAdapter, TaskCounts, TaskDetail, TaskState, TaskSummary, VerdictEvent,
} from "./types";

const generation = "fixture";
const none: PresenceCount = { count: 0, capped: false };
/** A lane in which everything works. */
export const ALL_WORKS = { problems: none, unreachable: { count: 0, items: [] }, wakes: { count: 0, over: 0, items: [] } } satisfies Partial<NeedsYou>;
/** One answer about a commit: with its address, or with none. */
export const commitLink = (commit: string, url: string | null): CommitLinkList["items"][number] => ({ commit, url, state: url === null ? "no_link" : "github" });
const boards: BoardItem[] = [
  { id: "board", label: "Agent Board", lead: "observer", needs_you: none },
  { id: "web", label: "Web v2", lead: "observer", needs_you: none },
];
const tasks: TaskSummary[] = [
  { id: "T91", board: "web", title: "Build the task workspace", state: "building", builder: "builder-sonnet-s3b", reviewer: null, latest_event_id: "e-15", latest_event_at: "2026-08-01T00:00:15Z" },
  { id: "T90", board: "web", title: "Build the workspace shell", state: "blocked_owner", builder: "builder-sonnet-s3c", reviewer: null, latest_event_id: "e-14", latest_event_at: "2026-08-01T00:00:14Z" },
  { id: "T71", board: "board", title: t71.title, state: "passed_review", builder: "codex-a", reviewer: "reviewer-claude-1", latest_event_id: "e-12", latest_event_at: "2026-08-01T00:00:12Z" },
];

const shellQuestion = "Which board should open first in the workspace?";
const events: PublicEvent[] = [
  { id: "e-15", created_at: "2026-08-01T00:00:15Z", board: "web", task_id: "T91", author: "observer", cause_id: null, type: "task.create", payload: { text: "Build the selected task workspace." } },
  { id: "e-14", created_at: "2026-08-01T00:00:14Z", board: "web", task_id: "T90", author: "builder-sonnet-s3c", cause_id: "e-13", type: "question.ask", payload: { question_id: "Q-141", question: shellQuestion } },
  { id: "e-13", created_at: "2026-08-01T00:00:13Z", board: "web", task_id: "T90", author: "observer", cause_id: null, type: "task.create", payload: { text: "Build the shell and navigation." } },
  { id: "e-12", created_at: "2026-08-01T00:00:12Z", board: "board", task_id: "T71", author: "reviewer-claude-1", cause_id: "e-10", type: "verdict", payload: { result: "pass", commit: "410715b", text: t71.milestones[1].text } },
  { id: "e-11", created_at: "2026-08-01T00:00:11Z", board: "board", task_id: "T71", author: "security-claude-1", cause_id: "e-10", type: "verdict", payload: { result: "pass", commit: "410715b", text: "Binding failures only warn." } },
  { id: "e-10", created_at: "2026-08-01T00:00:10Z", board: "board", task_id: "T71", author: "codex-a", cause_id: "e-8", type: "review.request", payload: { commit: "410715b" } },
  { id: "e-9", created_at: "2026-08-01T00:00:09Z", board: "board", task_id: "T71", author: "codex-a", cause_id: "e-8", type: "post", payload: { text: "Saved joins issue a receipt even when the binding fails." } },
  { id: "e-8", created_at: "2026-08-01T00:00:08Z", board: "board", task_id: "T71", author: "reviewer-claude-1", cause_id: "e-7", type: "verdict", payload: { result: "findings", commit: "c086eba", text: "P1: A failed binding can leave the session without a receipt." } },
  { id: "e-7", created_at: "2026-08-01T00:00:07Z", board: "board", task_id: "T71", author: "codex-a", cause_id: null, type: "review.request", payload: { commit: "c086eba" } },
  { id: "e-6", created_at: "2026-08-01T00:00:06Z", board: "board", task_id: "T71", author: "observer", cause_id: "e-5", type: "question.answer", payload: { question_id: "Q-140", answer: "Use a narrow read-only helper. Skip bind_helper for ordinary joins." } },
  { id: "e-5", created_at: "2026-08-01T00:00:05Z", board: "board", task_id: "T71", author: "codex-a", cause_id: null, type: "question.ask", payload: { question_id: "Q-140", question: "May I add a read-only helper for the binding metadata?" } },
  { id: "e-4", created_at: "2026-08-01T00:00:04Z", board: "board", task_id: "T71", author: "codex-a", cause_id: "e-2", type: "claim", payload: {} },
  { id: "e-3", created_at: "2026-08-01T00:00:03Z", board: "board", task_id: "T71", author: "observer", cause_id: "e-2", type: "post", payload: { text: "Check the binding behavior against the ordinary join path." } },
  { id: "e-2", created_at: "2026-08-01T00:00:02Z", board: "board", task_id: "T71", author: "observer", cause_id: null, type: "task.create", payload: { text: t71.milestones[0].text } },
];

const pending: PendingItem[] = [{
  id: "Q-141", board: "web", kind: "question.ask", thread_id: "T90", event_id: "e-14",
  asked_at: "2026-08-01T00:00:14Z", question: shellQuestion,
}];

const agents: { boards: string[]; item: PresenceItem }[] = [
  { boards: ["board", "web"], item: {
    name: "observer", kind: "claude", team: null, roles: ["lead"], status: "waiting",
    status_since: null, last_seen_at: null, claims: [], claims_more: false, reviews_owed: [],
    reviews_more: false, unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, needs_you: false, fix: null,
  } },
  { boards: ["board"], item: {
    name: "codex-a", kind: "codex", team: "codex", roles: ["coordinator"], status: "active",
    status_since: null, last_seen_at: null, claims: [], claims_more: false,
    reviews_owed: [], reviews_more: false, unread: { count: 1, capped: false }, pickup: { count: 0, capped: false }, needs_you: false, fix: null,
  } },
  { boards: ["web"], item: {
    name: "builder-sonnet-s3b", kind: "claude", team: null, roles: [], status: "active",
    status_since: null, last_seen_at: null,
    claims: [{ task: "T91", title: "Build the task workspace", state: "building" }], claims_more: false,
    reviews_owed: [], reviews_more: false, unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, needs_you: false, fix: null,
  } },
];

const states: readonly TaskState[] = [
  "ready", "backlog", "building", "blocked_owner", "in_review", "fixing", "stale", "passed_review", "done", "cancelled",
];

function page<T>(items: readonly T[], scope: string, query: PageQuery = {}) {
  const limit = query.limit ?? 20;
  const prefix = `fixture:${scope}:`;
  const offset = query.before?.startsWith(prefix) ? Number(query.before.slice(prefix.length)) : NaN;
  const start = query.before === undefined ? 0 : offset;
  if (!Number.isSafeInteger(start) || start < 0 || start > items.length) {
    throw new ApiError(400, "invalid_cursor", "Invalid page cursor.");
  }
  if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
    throw new ApiError(400, "invalid_input", "Invalid page size.");
  }
  const end = start + limit;
  return { items: structuredClone(items.slice(start, end)), next_cursor: end < items.length ? prefix + end : null };
}

function scoped<T extends { board: string }>(items: readonly T[], board?: string) {
  if (board !== undefined && !boards.some((item) => item.id === board)) {
    throw new ApiError(404, "not_found", "Board not found.");
  }
  return board === undefined ? items : items.filter((item) => item.board === board);
}

function task(id: string): TaskSummary {
  const item = tasks.find((entry) => entry.id === id);
  if (!item) throw new ApiError(404, "not_found", "Task not found.");
  return item;
}

function overview(board?: string, bootstrap = false): Overview {
  const visible = scoped(tasks, board);
  const activity = scoped(events, board);
  return {
    board: board ?? null, generation, snapshot_event_id: activity[0]?.id ?? null,
    bootstrap_cursor: bootstrap ? "fixture-bootstrap" : null,
    counts: Object.fromEntries(states.map((state) => [state, { count: visible.filter((item) => item.state === state).length, capped: false }])) as TaskCounts,
    tasks: page(visible, JSON.stringify(["tasks", board, undefined])),
    activity: page(activity, JSON.stringify(["activity", board])),
    pending: page(scoped(pending, board), JSON.stringify(["pending", board])),
  };
}

const laneLimits: Record<LaneKey, number> = {
  needs_you: 5, stuck: 3, in_motion: 5, discussions: 3, ready: 5, merged_today: 5,
};

function laneKey(item: TaskSummary): LaneKey | null {
  if (item.state === "backlog" || item.state === "done" || item.state === "cancelled") return null;
  if (pending.some((ask) => ask.thread_id === item.id && ask.kind === "decision.ask")) return "needs_you";
  if (item.state === "passed_review") return "needs_you";
  if (item.state === "stale") return "stuck";
  if (item.task_group === "discussion") return "discussions";
  return item.state === "ready" ? "ready" : "in_motion";
}

/** Return isolated data for the pilot screens using the read shapes. */
export function createFixtureAdapter(): ReadAdapter {
  return {
    overview: async (board) => overview(board),
    tasks: async (query) => {
      const visible = scoped(tasks, query?.board);
      if (query?.state !== undefined && query.group !== undefined) {
        throw new ApiError(400, "invalid_input", "Choose either a state or a group.");
      }
      const q = query?.q?.trim().toLowerCase();
      const candidates = q ? visible.filter((item) => {
        if (/^t[1-9][0-9]*$/.test(q)) return item.id.toLowerCase() === q;
        if (item.title.toLowerCase().includes(q)) return true;
        const created = events.find((event) => event.task_id === item.id && event.type === "task.create");
        if ([item.builder, item.reviewer, created?.author].some((name) => name?.toLowerCase().includes(q))) return true;
        if (q.length < 7 || !/^[0-9a-f]+$/.test(q)) return false;
        return item.merged_commit?.toLowerCase().startsWith(q) === true || events.some(
          (event) => event.task_id === item.id && event.type === "review.request" && event.payload.commit.toLowerCase().startsWith(q),
        );
      }) : visible;
      const groupMatches = (item: TaskSummary, group: NonNullable<typeof query>["group"]) => {
        if (group === undefined) return true;
        const closed = item.state === "done" || item.state === "cancelled";
        const open = !closed && item.state !== "backlog";
        if (group === "open") return open;
        if (group === "closed") return closed;
        if (group === "open_discussions") return open && item.task_group === "discussion";
        if (group === "discussions") return item.state !== "backlog" && item.task_group === "discussion";
        if (group === "backlog" || group === "done" || group === "cancelled") return item.state === group;
        return laneKey(item) === group;
      };
      const filtered = candidates.filter((item) => (query?.state === undefined || item.state === query.state)
        && groupMatches(item, query?.group));
      const sort = query?.sort;
      const stamp = (item: TaskSummary) => sort === "created"
        ? events.find((event) => event.task_id === item.id && event.type === "task.create")?.created_at ?? ""
        : item.latest_event_at ?? "";
      const sorted = sort === "updated" || sort === "created"
        ? [...filtered].sort((left, right) => stamp(right).localeCompare(stamp(left)) || Number(right.id.slice(1)) - Number(left.id.slice(1)))
        : filtered;
      const result = page(sorted, JSON.stringify(["tasks", query?.board, query?.state, q, query?.group, sort]), query);
      if (q === undefined && query?.sort === undefined && query?.group === undefined) return result;
      const count = (group: NonNullable<typeof query>["group"]) => candidates.filter((item) => groupMatches(item, group)).length;
      return {
        ...result,
        group_counts: {
          all: candidates.length, open: count("open"), closed: count("closed"), open_discussions: count("open_discussions"), needs_you: count("needs_you"), ready: count("ready"),
          in_motion: count("in_motion"), stuck: count("stuck"), discussions: count("discussions"),
          backlog: count("backlog"), done: count("done"), cancelled: count("cancelled"),
        },
      };
    },
    lane: async (query) => {
      const visible = scoped(tasks, query?.board);
      const decisions = pending.flatMap((ask) => {
        const item = visible.find(({ id }) => id === ask.thread_id);
        return ask.kind !== "decision.ask" || item === undefined ? []
          : [{ decision_id: ask.id, question: ask.question, asked_at: ask.asked_at, task: structuredClone(item) }];
      });
      const merges = structuredClone(visible.filter((item) => laneKey(item) === "needs_you" && !decisions.some(({ task }) => task.id === item.id)));
      return {
        needs_you: {
          count: decisions.length + merges.length, capped: false, decisions: { count: decisions.length, items: decisions },
          merges: { count: merges.length, items: merges }, wake_requests: { count: 0, items: [] }, ...ALL_WORKS,
        },
        groups: Object.entries(laneLimits).map(([key, limit]) => {
          const rows = visible.filter((item) => laneKey(item) === key);
          return { key: key as LaneKey, count: rows.length, preview: structuredClone(rows.slice(0, limit)) };
        }),
      };
    },
    taskDetail: async (id) => {
      const item = task(id);
      const verdict = events.find((event): event is VerdictEvent => event.task_id === id && event.type === "verdict");
      const detail: TaskDetail = {
        ...item, brief: id === "T71" ? t71.milestones[0].text : item.title,
        coordinator: "observer", next_to_act: id === "T71" || id === "T90" ? "owner" : item.builder,
        review_request_id: id === "T71" ? "e-10" : null, current_verdict: verdict ?? null,
        open_findings: [], open_decisions: [],
      };
      return structuredClone(detail);
    },
    thread: async (id, query) => {
      task(id);
      const result = page(events.filter((event) => event.task_id === id), id, query);
      return { ...result, items: result.items.reverse() };
    },
    activity: async (query) => page(scoped(events, query?.board), JSON.stringify(["activity", query?.board]), query),
    boards: async (query) => page(boards, "boards", query),
    pending: async (query) => page(scoped(pending, query?.board), JSON.stringify(["pending", query?.board]), query),
    presence: async (query) => {
      scoped(tasks, query?.board);
      const visible = agents.filter((agent) => query?.board === undefined || agent.boards.includes(query.board));
      return page(visible.map((agent) => agent.item), JSON.stringify(["presence", query?.board]), query);
    },
    commitLinks: async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, null)) }),
    session: async () => ({ authenticated: true, generation }),
    bootstrap: async () => overview(undefined, true),
  };
}
