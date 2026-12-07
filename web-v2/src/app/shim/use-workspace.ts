// Map data hooks onto the shell types. Fields absent from the server stay empty.
import { useCallback, useMemo, useRef, useState } from "react";
import { useActivity, useBoards, useOverview, usePending, usePresence, useTasks, type ApiError, type ReadResult, type TaskPage, type TaskState } from "../../data";
import { useRetry, type Retryable } from "../retry";
import { allSpace, burstsFrom, GROUPS, groupsFrom, needsYouFrom, person, whoFrom, type GroupPage } from "./derive";
import type { Board, ReadNote, Workspace } from "./types";

const PAGE = 5;
/** The API's largest page. A group never loads more rows than this. */
const MAX_PAGE = 50;
const NONE = { id: "", lead: "nobody" } as const;

export type WorkspaceStatus = "loading" | "ready" | "error";
/**
 * A read a consumer cannot fully rely on: still loading with nothing to show, or failed (even when earlier
 * data is still shown, `stale`). `scope` is the column that names it. Never drawn as an empty list or a zero.
 * Every issue retries only its own read.
 */
export type Issue = ReadNote & { key: string; label: string; scope: "centre" | "rail" };
export type WorkspaceRead = {
  data: Workspace;
  loadMore: (groupKey: string) => void;
  status: WorkspaceStatus;
  error: ApiError | undefined;
  /**
   * Reads that are not usable: every group, activity, presence, pending and board-list read, and a failed
   * refresh of the overview whose counts are still shown. Their consumers show these instead of empty copy.
   */
  issues: Issue[];
  /** The board-level Retry: repeats only a failed board list or overview, the reads `status` reports. */
  retry: () => void;
  /** A board-level retry is in flight. */
  retrying: boolean;
};

type Read = Retryable & Pick<ReadResult<unknown>, "data">;
type Gate = ReturnType<typeof useRetry>;

/** The issue for one read, or null when it is usable. `waiting` says whether a read with no data yet counts. */
function issueOf(gate: Gate, key: string, label: string, scope: Issue["scope"], read: Read, waiting = true): Issue | null {
  const stale = read.data !== undefined;
  const note = { key, label, scope, stale, retry: () => gate.retry([read]), retrying: gate.retrying([read]) };
  if (read.status === "error") return { ...note, status: "error" };
  return waiting && !stale ? { ...note, status: "loading" } : null;
}

/**
 * One list read per state. The count is fixed, so the hook order never changes. A page that is
 * reloading (a larger one was asked for) keeps showing the rows it had.
 */
function useGroupReads(board: string | undefined, pageSize: (state: TaskState) => number): Record<TaskState, ReadResult<TaskPage>> {
  return {
    blocked_owner: useTasks({ board, state: "blocked_owner", limit: pageSize("blocked_owner") }),
    building: useTasks({ board, state: "building", limit: pageSize("building") }),
    fixing: useTasks({ board, state: "fixing", limit: pageSize("fixing") }),
    in_review: useTasks({ board, state: "in_review", limit: pageSize("in_review") }),
    passed_review: useTasks({ board, state: "passed_review", limit: pageSize("passed_review") }),
    ready: useTasks({ board, state: "ready", limit: pageSize("ready") }),
    stale: useTasks({ board, state: "stale", limit: pageSize("stale") }),
    done: useTasks({ board, state: "done", limit: pageSize("done") }),
    cancelled: useTasks({ board, state: "cancelled", limit: pageSize("cancelled") }),
  };
}

export function useWorkspace(boardId: string | null, spaceId: string): WorkspaceRead {
  const [extra, setExtra] = useState<Record<string, number>>({});
  const boards = useBoards();
  const resolved = boardId ?? boards.data?.items[0]?.id;
  // Until the board is known every read stays at one row: the hooks have no way to wait.
  const known = resolved !== undefined;
  const pageSize = useCallback(
    (state: TaskState) => (known ? Math.min(MAX_PAGE, PAGE + (extra[`${resolved}/${state}`] ?? 0)) : 1),
    [extra, known, resolved],
  );
  const overview = useOverview(resolved);
  const reads = useGroupReads(resolved, pageSize);
  const kept = useRef<{ board: string | undefined; pages: Partial<Record<TaskState, TaskPage>> }>({ board: resolved, pages: {} });
  if (kept.current.board !== resolved) kept.current = { board: resolved, pages: {} };
  const pages: Record<string, GroupPage | undefined> = {};
  const lost = [overview, boards, ...GROUPS.map(({ key }) => reads[key])].some((read) => read.error?.status === 401);
  if (lost) kept.current.pages = {};
  for (const { key } of GROUPS) {
    if (lost) continue;
    const fresh = reads[key].data;
    if (fresh !== undefined) kept.current.pages[key] = fresh;
    const page = fresh ?? kept.current.pages[key];
    pages[key] = page === undefined ? undefined : { rows: page.items, hasMore: page.next_cursor !== null && pageSize(key) < MAX_PAGE };
  }
  const activity = useActivity({ board: resolved, limit: known ? MAX_PAGE : 1 });
  const presence = usePresence({ board: resolved, limit: known ? MAX_PAGE : 1 });
  const pending = usePending({ board: resolved, limit: known ? 10 : 1 });

  const loadMore = useCallback(
    (groupKey: string) => setExtra((current) => ({ ...current, [`${resolved}/${groupKey}`]: (current[`${resolved}/${groupKey}`] ?? 0) + PAGE })),
    [resolved],
  );

  const data = useMemo<Workspace>(() => {
    const items = boards.data?.items ?? [];
    const found = items.find((entry) => entry.id === resolved);
    const board: Board = resolved === undefined ? { ...NONE, label: boards.data === undefined ? "Loading…" : "No boards" } : { id: resolved, label: found?.label ?? resolved, lead: found?.lead ?? "nobody" };
    const counts = overview.data?.counts;
    const inSpace = spaceId === "all";
    const groups = inSpace ? groupsFrom(counts, pages) : [];
    const titles = new Map<string, string>();
    for (const task of overview.data?.tasks.items ?? []) titles.set(task.id, task.title);
    for (const group of groups) for (const task of group.items) titles.set(task.id, task.title);
    const crowd = whoFrom(presence.data?.items ?? []);
    return {
      boards: items.map((entry) => ({ id: entry.id, label: entry.label, lead: entry.lead ?? "nobody" })),
      board,
      spaces: [allSpace(counts)],
      groups,
      bursts: inSpace ? burstsFrom(activity.data?.items ?? [], titles, board.id) : [],
      ...crowd,
      activeCount: crowd.who.length,
      presencePartial: presence.data?.next_cursor != null,
      needsYou: needsYouFrom(pending.data?.items ?? []),
      tasks: [...titles].map(([id, title]) => ({ id, title, space: board.id })),
      agents: (presence.data?.items ?? []).map((agent) => person(agent.name)),
    };
  }, [boards.data, resolved, overview.data, pages, activity.data, presence.data, pending.data, spaceId]);

  const gate = useRetry();
  const counts = overview.data?.counts;
  const found: (Issue | null)[] = known ? GROUPS.map(({ key, label }) => {
    // A failure is always shown. A group is only waited for when the overview says it has tasks.
    const waiting = (counts?.[key]?.count ?? 0) > 0;
    return issueOf(gate, key, label, "centre", { ...reads[key], data: pages[key] }, waiting);
  }) : [];
  if (known) {
    // A first overview failure is the board-level state; a failed refresh keeps the counts and is named here.
    if (overview.data !== undefined) found.push(issueOf(gate, "overview", "Task counts", "centre", overview, false));
    found.push(
      issueOf(gate, "activity", "Activity", "centre", activity),
      issueOf(gate, "presence", "Who is here", "rail", presence),
      issueOf(gate, "pending", "Needs you", "rail", pending),
    );
  } else {
    // Until the board is known the presence read is a placeholder: its count would claim an absence.
    found.push({ key: "presence", label: "Who is here", scope: "rail", status: "loading", stale: false, retry: () => undefined, retrying: false });
  }
  // Without a board in the URL, a board list with no data yet is the board-level state.
  if (boardId !== null || boards.data !== undefined) found.push(issueOf(gate, "boards", "Boards", "rail", boards));
  const issues = found.filter((value): value is Issue => value !== null);
  const boardReads = [boards, overview].filter((read) => read.data === undefined);

  const failed = overview.data === undefined && overview.status === "error";
  const blocked = boardId === null && boards.data === undefined;
  const status: WorkspaceStatus = failed || (blocked && boards.status === "error") ? "error" : overview.data === undefined || blocked ? "loading" : "ready";
  return { data, loadMore, status, error: overview.error ?? boards.error, issues, retry: () => gate.retry(boardReads), retrying: gate.retrying(boardReads) };
}
