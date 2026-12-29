// The shell's reads: the board list, the lane, the board's task total and who is working. Every view reads its
// own data; the shell reads only what the lane, the header and the tab bar draw.
//
// Nothing is read for a board nobody named: `useBoardList` runs always; `ShellReads` (lane, overview, presence)
// mounts only once the board is known and hands its reads up, so the frame around the views never remounts.
import { useLayoutEffect, useMemo } from "react";
import {
  useBoards, useLane, useOverview, usePresence,
  type LaneView, type NeedsYou, type Overview, type PresenceCount, type PresencePage, type ReadResult, type TaskCounts, type TaskSummary,
} from "../data";
import type { LaneGroup } from "../features/lane/model";
import { useRetry, type Retryable } from "./retry";

export type ShellBoard = { id: string; label: string; lead: string; needs_you: PresenceCount };

export type BoardList = {
  /** `ready` with no boards is a settled answer: the owner can see none. */
  status: "loading" | "ready" | "error";
  /** The board list failed because the board did not answer at all. */
  offline: boolean;
  /** The latest board-list read failed, even if an earlier answer is kept. */
  failed: boolean;
  boards: ShellBoard[];
  /** Reads the board list again, also after a good answer (the "No boards" Refresh). */
  refresh: () => void;
  /** Repeats a failed board-list read. */
  retry: () => void;
  retrying: boolean;
};

export type LaneRead = {
  /** `null` until the lane has answered for the resolved board: skeleton rows, never a zero. */
  groups: LaneGroup[] | null;
  /** What waits for the owner, from the same answer. */
  needs: NeedsYou | null;
  /** The latest lane read failed. `groups` keeps what was loaded before, if anything. */
  failed: boolean;
  /** The failure was the board not answering at all (no HTTP status). */
  offline: boolean;
  /** The cache kept the last answer after a stream reset and is reading it again. */
  stale: boolean;
  /** When the lane last answered, on this tab's clock. Never the time of the latest work event. */
  updatedAt: Date | null;
  retry: () => void;
  retrying: boolean;
  /** Reads the lane again even after a good answer: a new local day, or a stale answer. */
  refresh: () => void;
};

/** A side read (overview, presence): whether it answered, and its own Retry. */
export type SideRead = { status: "loading" | "ready" | "error"; retry: () => void; retrying: boolean };

export type ShellRead = {
  /**
   * `none`: the board list answered with no boards and the URL names none. `error`: the board list (with no
   * board known) or the first lane read failed.
   */
  status: "loading" | "ready" | "error" | "none";
  /** The board list failed because the board did not answer at all. */
  offline: boolean;
  /** The latest board-list read failed, even if an earlier answer is kept. */
  boardsFailed: boolean;
  boards: ShellBoard[];
  /** The resolved board: the URL's, else the open task's, else the first the board list names. `null` until known. */
  board: ShellBoard | null;
  lane: LaneRead;
  /** Every task on the board, from the overview counts. `null` while unknown or when a count is capped. */
  allCount: number | null;
  overview: SideRead;
  /** Agents active now, for the lane footer. `null` while the presence read has not answered. */
  working: string[] | null;
  /** The roster has another page, so `working` is a lower bound. */
  workingMore: boolean;
  presence: SideRead;
  /** Every agent the presence read names, for the command menu. */
  agents: string[];
  /** Tasks the shell has titles for (lane previews, then the overview's first page), for the command menu. */
  tasks: TaskSummary[];
  /** Repeats the failed board-level reads (board list, lane). */
  retry: () => void;
  retrying: boolean;
  /** Reads the board list again (the "No boards" Refresh). */
  refreshBoards: () => void;
};

const PRESENCE_PAGE = 50;
/** The server's largest page. Boards past it are not reachable from the pickers yet. */
const BOARD_PAGE = 50;
const idle = (): void => undefined;
const IDLE_SIDE: SideRead = { status: "loading", retry: idle, retrying: false };

function total(counts: TaskCounts | undefined): number | null {
  if (counts === undefined) return null;
  const values = Object.values(counts);
  return values.some((value) => value.capped) ? null : values.reduce((sum, value) => sum + value.count, 0);
}

/** The boards the owner can see. Always mounted. */
export function useBoardList(): BoardList {
  const boards = useBoards({ limit: BOARD_PAGE });
  const gate = useRetry();
  const items = boards.data?.items;
  const list = useMemo(() => (items ?? []).map((entry) => ({ id: entry.id, label: entry.label, lead: entry.lead ?? "nobody", needs_you: entry.needs_you })), [items]);
  return {
    status: items !== undefined ? "ready" : boards.status === "error" ? "error" : "loading",
    offline: boards.status === "error" && boards.error?.status === 0,
    failed: boards.status === "error",
    boards: list,
    refresh: boards.refresh,
    retry: () => gate.retry([boards]),
    retrying: gate.retrying([boards]),
  };
}

/** Nothing is counted yet: "at least none". */
const NOT_KNOWN: PresenceCount = { count: 0, capped: true };

function boardOf(id: string, list: BoardList): ShellBoard {
  const found = list.boards.find((entry) => entry.id === id);
  return { id, label: found?.label ?? id, lead: found?.lead ?? "nobody", needs_you: found?.needs_you ?? NOT_KNOWN };
}

type Snap<T> = Pick<ReadResult<T>, "data" | "status" | "error" | "stale" | "refresh">;

/** The board-scoped reads, as `ShellReads` hands them up. */
export type BoardReads = { board: string; lane: Snap<LaneView>; overview: Snap<Overview>; presence: Snap<PresencePage> };

/**
 * Reads the lane, overview and presence for `board` and hands them to `onRead` before paint. Mount it only
 * once the board is known. Hands up only the snapshot fields, which keep their identity until a read answers.
 */
export function ShellReads({ board, onRead }: { board: string; onRead: (reads: BoardReads | null) => void }): null {
  const lane = useLane(board);
  const overview = useOverview(board);
  const presence = usePresence({ board, limit: PRESENCE_PAGE });
  const snap = <T,>(read: Snap<T>): Snap<T> => ({ data: read.data, status: read.status, error: read.error, stale: read.stale, refresh: read.refresh });
  useLayoutEffect(
    () => onRead({ board, lane: snap(lane), overview: snap(overview), presence: snap(presence) }),
    // Deps are the reads' fields, not the per-render wrappers, so this runs only when a read changes.
    [board, onRead, lane.data, lane.status, lane.error, lane.stale, lane.refresh, overview.data, overview.status, overview.error, overview.refresh,
      presence.data, presence.status, presence.error, presence.refresh],
  );
  useLayoutEffect(() => () => onRead(null), [onRead]);
  return null;
}

/** The shell before a board is known: loading, the board list's error, or no boards at all. Reads nothing. */
export function boardlessShell(list: BoardList, waiting: boolean): ShellRead {
  const status = list.status === "error" ? "error" : list.status === "ready" && !waiting ? "none" : "loading";
  return {
    status,
    offline: list.offline,
    boardsFailed: list.failed,
    boards: list.boards,
    board: null,
    lane: { groups: null, needs: null, failed: false, offline: false, stale: false, updatedAt: null, retry: idle, retrying: false, refresh: idle },
    allCount: null,
    overview: IDLE_SIDE,
    working: null,
    workingMore: false,
    presence: IDLE_SIDE,
    agents: [],
    tasks: [],
    retry: list.retry,
    retrying: list.retrying,
    refreshBoards: list.refresh,
  };
}

type Gate = ReturnType<typeof useRetry>;

function side(read: Retryable & { data?: unknown }, gate: Gate): SideRead {
  const status = read.status === "error" ? "error" : read.data === undefined ? "loading" : "ready";
  return { status, retry: () => gate.retry([read]), retrying: gate.retrying([read]) };
}

const PENDING: Snap<never> = { data: undefined, status: "loading", error: undefined, refresh: idle };

/**
 * The shell for a known board, from the reads `ShellReads` handed up (`null`, or another board's, until it has
 * answered for this one: loading).
 */
export function useShell(boardId: string, list: BoardList, reads: BoardReads | null): ShellRead {
  const own = reads !== null && reads.board === boardId ? reads : null;
  const lane: Snap<LaneView> = own?.lane ?? PENDING;
  const overview: Snap<Overview> = own?.overview ?? PENDING;
  const presence: Snap<PresencePage> = own?.presence ?? PENDING;
  const gate = useRetry();

  const laneData = lane.data;
  // `lane.data` changes identity only when the read answers, so this is the time of the last good answer.
  const updatedAt = useMemo(() => (laneData === undefined ? null : new Date()), [laneData]);
  const failed = lane.status === "error";

  const tasks = useMemo(() => {
    const seen = new Map<string, TaskSummary>();
    for (const group of laneData?.groups ?? []) for (const task of group.preview) seen.set(task.id, task);
    for (const task of overview.data?.tasks.items ?? []) if (!seen.has(task.id)) seen.set(task.id, task);
    return [...seen.values()];
  }, [laneData, overview.data]);

  const roster = presence.data?.items;
  const status = failed && laneData === undefined ? "error" : laneData === undefined ? "loading" : "ready";

  return {
    status,
    offline: list.offline,
    boardsFailed: list.failed,
    boards: list.boards,
    board: boardOf(boardId, list),
    lane: {
      groups: laneData?.groups ?? null,
      needs: laneData?.needs_you ?? null,
      failed,
      offline: failed && lane.error?.status === 0,
      stale: laneData !== undefined && lane.stale === true,
      updatedAt,
      retry: () => gate.retry([lane]),
      retrying: gate.retrying([lane]),
      refresh: lane.refresh,
    },
    allCount: total(overview.data?.counts),
    overview: side(overview, gate),
    // A failed or unanswered roster is unknown, never "No one working".
    working: roster === undefined ? null : roster.filter((agent) => agent.status === "active").map((agent) => agent.name),
    workingMore: presence.data?.next_cursor != null,
    presence: side(presence, gate),
    agents: (roster ?? []).map((agent) => agent.name),
    tasks,
    retry: () => {
      gate.retry([lane]);
      list.retry();
    },
    retrying: gate.retrying([lane]) || list.retrying,
    refreshBoards: list.refresh,
  };
}
