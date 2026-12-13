// The shell's reads: the board list, the lane, the board's task total and who is working. Every view reads its
// own data; the shell reads only what the lane, the header and the tab bar draw.
import { useMemo } from "react";
import { useBoards, useLane, useOverview, usePresence, type TaskCounts, type TaskSummary } from "../data";
import type { LaneGroup } from "../features/lane/model";
import { useRetry } from "./retry";

export type ShellBoard = { id: string; label: string; lead: string };

export type LaneRead = {
  /** `null` until the lane has answered for the resolved board: skeleton rows, never a zero. */
  groups: LaneGroup[] | null;
  /** The latest lane read failed. `groups` keeps what was loaded before, if anything. */
  failed: boolean;
  /** The failure was the board not answering at all (no HTTP status). */
  offline: boolean;
  /** When the lane last answered, on this tab's clock. Never the time of the latest work event. */
  updatedAt: Date | null;
  retry: () => void;
  retrying: boolean;
};

export type ShellRead = {
  /** `error`: the board list (with no board in the URL) or the first lane read failed. */
  status: "loading" | "ready" | "error";
  /** The board list failed because the board did not answer at all. */
  offline: boolean;
  boards: ShellBoard[];
  /** The resolved board: the URL's, else the first the board list names. `null` until known. */
  board: ShellBoard | null;
  lane: LaneRead;
  /** Every task on the board, from the overview counts. `null` while unknown or when a count is capped. */
  allCount: number | null;
  /** Agents active now, for the lane footer. */
  working: string[];
  /** Every agent the presence read names, for the command menu. */
  agents: string[];
  /** Tasks the shell has titles for (lane previews, then the overview's first page), for the command menu. */
  tasks: TaskSummary[];
  /** Repeats the failed board-level reads (board list, lane). */
  retry: () => void;
  retrying: boolean;
};

const PRESENCE_PAGE = 50;

function total(counts: TaskCounts | undefined): number | null {
  if (counts === undefined) return null;
  const values = Object.values(counts);
  return values.some((value) => value.capped) ? null : values.reduce((sum, value) => sum + value.count, 0);
}

export function useShell(boardId: string | null): ShellRead {
  const boards = useBoards();
  const resolved = boardId ?? boards.data?.items[0]?.id;
  const known = resolved !== undefined;
  // The reads cannot wait for the board, so until it is known they ask for the least and are ignored.
  const lane = useLane(resolved);
  const overview = useOverview(resolved);
  const presence = usePresence({ board: resolved, limit: known ? PRESENCE_PAGE : 1 });
  const gate = useRetry();

  const laneData = known ? lane.data : undefined;
  // `lane.data` changes identity only when the read answers, so this is the time of the last good answer.
  const updatedAt = useMemo(() => (laneData === undefined ? null : new Date()), [laneData]);
  const failed = known && lane.status === "error";

  const items = boards.data?.items ?? [];
  const found = items.find((entry) => entry.id === resolved);
  const board = resolved === undefined ? null : { id: resolved, label: found?.label ?? resolved, lead: found?.lead ?? "nobody" };

  const tasks = useMemo(() => {
    const seen = new Map<string, TaskSummary>();
    for (const group of laneData?.groups ?? []) for (const task of group.preview) seen.set(task.id, task);
    for (const task of (known ? overview.data?.tasks.items : undefined) ?? []) if (!seen.has(task.id)) seen.set(task.id, task);
    return [...seen.values()];
  }, [laneData, overview.data, known]);

  const roster = known ? (presence.data?.items ?? []) : [];
  const blocked = boardId === null && boards.data === undefined;
  const status = (blocked && boards.status === "error") || (failed && laneData === undefined) ? "error" : blocked || laneData === undefined ? "loading" : "ready";
  const boardReads = [boards, lane].filter((read) => read.status === "error");

  return {
    status,
    offline: boards.status === "error" && boards.error?.status === 0,
    boards: items.map((entry) => ({ id: entry.id, label: entry.label, lead: entry.lead ?? "nobody" })),
    board,
    lane: {
      groups: laneData?.groups ?? null,
      failed,
      offline: failed && lane.error?.status === 0,
      updatedAt,
      retry: () => gate.retry([lane]),
      retrying: gate.retrying([lane]),
    },
    allCount: known ? total(overview.data?.counts) : null,
    working: roster.filter((agent) => agent.status === "active").map((agent) => agent.name),
    agents: roster.map((agent) => agent.name),
    tasks,
    retry: () => gate.retry(boardReads),
    retrying: gate.retrying(boardReads),
  };
}
