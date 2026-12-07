// The task screen's data (features/task/source.ts) over the T88 data layer, with one read path.
//
// Every read is a cached T88 read: the task detail, the newest event page, and a chain of older pages
// (one component per page, so each is its own keyed, abortable read). The cache owns cancellation,
// stale results (a read for another task can never land here) and the 401 sign-in path.
// `TaskData` turns those reads into one settled state, so the story is only mounted once it is ready:
//   loading | ready | missing (detail 404 only) | error | unauthorized.
//
// History is only ever published whole. The API pages with keyset cursors, so the page before a cursor never
// changes but the newest page, and so every cursor behind it, moves when an event arrives. An older page's
// read is therefore kept by the cursor it answers, and a history is complete only when every link of the
// current chain has data for its own cursor. Until the new chain is complete the last complete history stays
// on screen: the story is never handed a history with a gap.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode } from "react";
import { useTaskDetail, useThread, type ApiError, type EventPage, type ReadResult, type TaskDetail } from "../data";
import { eventsFromApi, summaryFromDetail } from "../features/task/from-api";
import type { TaskSource, TaskUpdate } from "../features/task/source";
import type { BoardEvent } from "../features/task/types";
import { useRetry, type Retryable } from "./retry";

const PAGE = 50;
/** The story reads at most this many pages (500 events) of a task's history. */
const MAX_PAGES = 10;

export type TaskPhase = "loading" | "ready" | "missing" | "error" | "unauthorized";
export type TaskState = {
  phase: TaskPhase;
  /** Why the task is not ready, for `error`. */
  error: ApiError | null;
  /** A read behind an already shown story failed (any page of its history, or the detail). The story stays. */
  refreshError: ApiError | null;
  /** The source the story reads. Only meaningful once `phase` is `ready`. */
  source: TaskSource;
  /** The task has more history than the page cap, so older events are not shown. */
  truncated: boolean;
  /** Repeat only the reads that failed. A read whose retry is still in flight is not asked again. */
  retry: () => void;
  /** Every failed read already has a retry in flight. */
  retrying: boolean;
};

type OlderRead = Pick<ReadResult<EventPage>, "data" | "status" | "error" | "refresh">;
type Report = (taskId: string, before: string, read: OlderRead | undefined) => void;

/** One older page. It reports its read under the cursor it answers and renders the next page once it has one. */
function OlderPage({ taskId, before, depth, report }: { taskId: string; before: string; depth: number; report: Report }): ReactElement | null {
  const { data, status, error, refresh } = useThread(taskId, { before, limit: PAGE });
  useEffect(() => {
    report(taskId, before, { data, status, error, refresh });
  }, [report, taskId, before, data, status, error, refresh]);
  useEffect(() => () => report(taskId, before, undefined), [report, taskId, before]);
  return data?.next_cursor && depth + 1 < MAX_PAGES - 1 ? <OlderPage taskId={taskId} before={data.next_cursor} depth={depth + 1} report={report} /> : null;
}

type Chain = {
  /** Every older page, newest first, when each link of the chain has data for its own cursor; else null. */
  pages: EventPage[] | null;
  /** The reads of the chain as far as it is known. */
  reads: OlderRead[];
  /** The first link without data: its read, or "pending" when it has not reported yet. */
  blocker: OlderRead | "pending" | null;
  /** The chain stopped at the page cap with a cursor still open, so older events exist beyond it. */
  more: boolean;
};

/** Follow the current cursor chain from the newest page, using only reads made for those exact cursors. */
function walk(first: EventPage, reports: ReadonlyMap<string, OlderRead>): Chain {
  const pages: EventPage[] = [];
  const reads: OlderRead[] = [];
  let cursor = first.next_cursor;
  for (let depth = 0; cursor !== null && depth < MAX_PAGES - 1; depth++) {
    const read = reports.get(cursor);
    if (read === undefined) return { pages: null, reads, blocker: "pending", more: false };
    reads.push(read);
    if (read.data === undefined) return { pages: null, reads, blocker: read, more: false };
    pages.push(read.data);
    cursor = read.data.next_cursor;
  }
  return { pages, reads, blocker: null, more: cursor !== null };
}

function blocked(read: Retryable | undefined): "error" | "unauthorized" | null {
  if (read === undefined || read.status !== "error" || read.error === undefined) return null;
  return read.error.status === 401 ? "unauthorized" : "error";
}

type History = { key: string; events: BoardEvent[] };

/** The complete history of the current chain, kept by identity while its events stay the same. */
function useHistory(taskId: string, first: EventPage | undefined, chain: Chain | null): History | null {
  const held = useRef<{ taskId: string; history: History } | null>(null);
  if (held.current !== null && held.current.taskId !== taskId) held.current = null;
  if (first !== undefined && chain?.pages) {
    const items = [...[...chain.pages].reverse().flatMap((page) => page.items), ...first.items];
    const key = items.map((item) => item.id).join(" ");
    if (held.current?.history.key !== key) held.current = { taskId, history: { key, events: eventsFromApi(items) } };
  }
  return held.current?.history ?? null;
}

export function TaskData({ taskId, children }: { taskId: string; children: (state: TaskState) => ReactNode }): ReactElement {
  const detail = useTaskDetail(taskId);
  const first = useThread(taskId, { limit: PAGE });
  const reports = useRef<{ taskId: string; map: Map<string, OlderRead> }>({ taskId, map: new Map() });
  if (reports.current.taskId !== taskId) reports.current = { taskId, map: new Map() };
  const listeners = useRef(new Set<(update: TaskUpdate) => void>());
  const [, bump] = useState(0);
  const report = useCallback<Report>((task, before, read) => {
    const current = reports.current;
    if (current.taskId !== task) return;
    if (read === undefined) current.map.delete(before);
    else current.map.set(before, read);
    bump((value) => value + 1);
  }, []);

  const chain = first.data === undefined ? null : walk(first.data, reports.current.map);
  const history = useHistory(taskId, first.data, chain);
  const truncated = chain !== null && chain.pages !== null && chain.more;
  const reads: Retryable[] = [detail, first, ...(chain?.reads ?? [])];
  const olderBlock = chain !== null && chain.blocker !== null && chain.blocker !== "pending" ? chain.blocker : undefined;
  const opening = [detail.data === undefined ? detail : undefined, first.data === undefined ? first : undefined];

  let phase: TaskPhase = "loading";
  if (detail.data === undefined && detail.status === "error" && detail.error?.status === 404) phase = "missing";
  else if ([...opening, olderBlock].some((read) => blocked(read) === "unauthorized")) phase = "unauthorized";
  else if (opening.some((read) => blocked(read) !== null)) phase = "error";
  else if (detail.data !== undefined && history !== null) phase = "ready";
  else if (blocked(olderBlock) !== null) phase = "error";

  const failure = reads.find((read) => read.status === "error" && read.error !== undefined)?.error ?? null;

  const latest = useRef<{ detail: TaskDetail | undefined; history: History | null }>({ detail: undefined, history: null });
  latest.current = { detail: detail.data, history };
  const source = useMemo<TaskSource>(() => ({
    load: async (id) => {
      const { detail: held, history: whole } = latest.current;
      if (id !== taskId || held === undefined || whole === null) return null;
      return structuredClone({ task: summaryFromDetail(held), detail: held, events: whole.events, signals: [] });
    },
    subscribe(_id, onUpdate) {
      listeners.current.add(onUpdate);
      // Anything published between the load and this subscription reaches the story now.
      const { detail: held, history: whole } = latest.current;
      if (held !== undefined && whole !== null) onUpdate({ detail: held, events: whole.events });
      return () => {
        listeners.current.delete(onUpdate);
      };
    },
  }), [taskId]);

  // After the story is mounted, newer data reaches it as updates: the detail as read, the history only whole.
  const published = phase === "ready" ? history : null;
  useEffect(() => {
    if (phase === "ready" && detail.data !== undefined) for (const listener of listeners.current) listener({ detail: detail.data });
  }, [phase, detail.data]);
  useEffect(() => {
    if (published !== null) for (const listener of listeners.current) listener({ events: published.events });
  }, [published]);

  const gate = useRetry();
  const state: TaskState = {
    phase,
    error: phase === "error" ? failure : null,
    refreshError: phase === "ready" ? failure : null,
    source,
    truncated,
    retry: () => gate.retry(reads),
    retrying: gate.retrying(reads),
  };
  return (
    <>
      {first.data?.next_cursor ? <OlderPage key={taskId} taskId={taskId} before={first.data.next_cursor} depth={0} report={report} /> : null}
      {phase === "ready" && truncated ? (
        <p role="status" className="mx-4 my-2 text-[12.5px] text-t2">
          Showing the newest {MAX_PAGES * PAGE} events. Older events aren't shown.
        </p>
      ) : null}
      {children(state)}
    </>
  );
}
