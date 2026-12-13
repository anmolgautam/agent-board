// The All tasks cursor chain over the cached reads: the head page, the older pages behind it, and when the chain
// is one consistent list.
//
// Every read is a cached read: the head here, each older page in its own `OlderPage`, so each is keyed, abortable
// and refreshed by live updates. The pages are keyset pages read one after another, so they can disagree; the chain
// is judged by `judgeChain` (see `paging.ts`) and the caller shows it only when nothing disagrees.
//
// Repairs are bounded. Pages older than the head are re-read behind it once per head answer, back to back (a new
// subscription loads at once; a shared-cache refresh waits its turn, one a second), and at most once a second. The
// head is asked again at most once until the list is shown. If the reads still disagree the list is `stuck`: the
// caller keeps the last whole list, says so, and `repair()` (Retry) starts again.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useTasks, type ReadResult, type TaskPage } from "../../data";
import { followChain, judgeChain, mergeRows, type Chain, type PageAnswer, type Paging } from "./paging";
import { tasksRead, type AllTasksQuery } from "./query";

export type PageRead = Pick<ReadResult<TaskPage>, "data" | "status" | "error" | "refresh">;
/** A page read with its answer number and the tasks its newest answer lost against the one before. */
export type Reported = PageRead & { seq: number; lost: readonly string[]; gen: number };
type Report = (key: string, cursor: string, read: PageRead | undefined, gen: number) => void;

/** Re-reads of the older pages start at most this often. */
const REFOLLOW_GAP_MS = 1000;

/**
 * One older page: it reads its cursor and reports the read under it, for the key it was read for. Data the cache
 * already held when the page mounted is an earlier answer (a re-read remounts the page), so only a new answer counts.
 */
function OlderPage({ readKey, board, query, cursor, gen, report }: { readKey: string; board: string; query: AllTasksQuery; cursor: string; gen: number; report: Report }): null {
  const { data, status, error, refresh } = useTasks(tasksRead(board, query, cursor));
  const atMount = useRef(data);
  const fresh = data === atMount.current ? undefined : data;
  useEffect(() => {
    report(readKey, cursor, { data: fresh, status, error, refresh }, gen);
  }, [report, readKey, cursor, fresh, status, error, refresh, gen]);
  useEffect(() => () => report(readKey, cursor, undefined, gen), [report, readKey, cursor, gen]);
  return null;
}

type Budget = { askedHead: boolean; refollowedFor: number; lastRefollow: number };
const freshBudget = (): Budget => ({ askedHead: false, refollowedFor: -1, lastRefollow: -Infinity });

export type TaskChain = {
  head: ReadResult<TaskPage>;
  chain: Chain<TaskPage>;
  rows: TaskPage["items"];
  counts: Record<string, number> | null;
  /** A complete chain that is one consistent list. */
  whole: boolean;
  /** The chain disagrees and no bounded repair is left: keep the last whole list and offer Retry. */
  stuck: boolean;
  /** Start the repairs again: read the head, then the older pages behind it. */
  repair: () => void;
  readFor: (cursor: string) => Reported | undefined;
  /** The older pages' reads. Render them. */
  older: ReactElement[];
};

/** The head read and the cursor chain behind it for one board, filter, search and sort (`readKey`). */
export function useTaskChain(board: string, query: AllTasksQuery, readKey: string, current: Paging): TaskChain {
  // Each new answer, head or older page, takes the next number, so the chain can tell which read is newer.
  const answers = useRef(0);
  const reports = useRef({ key: readKey, map: new Map<string, Reported>(), ids: new Map<string, string[]>() });
  if (reports.current.key !== readKey) reports.current = { key: readKey, map: new Map(), ids: new Map() };
  const [version, bump] = useState(0);
  const report = useCallback<Report>((key, cursor, read, gen) => {
    const held = reports.current;
    if (held.key !== key) return;
    const before = held.map.get(cursor);
    // A page from an earlier re-read unmounting must not remove the newer read of the same cursor.
    if (read === undefined) {
      if (before?.gen === gen) held.map.delete(cursor);
    } else if (read.data !== undefined && read.data !== before?.data) {
      const ids = read.data.items.map((task) => task.id);
      const lost = (held.ids.get(cursor) ?? []).filter((id) => !ids.includes(id));
      held.ids.set(cursor, ids);
      held.map.set(cursor, { ...read, seq: ++answers.current, lost, gen });
    } else held.map.set(cursor, { ...read, seq: before?.seq ?? 0, lost: before?.lost ?? [], gen });
    bump((value) => value + 1);
  }, []);
  const readFor = useCallback((cursor: string): Reported | undefined => reports.current.map.get(cursor), []);

  const head = useTasks(tasksRead(board, query));
  const headAnswer = useRef<{ data: TaskPage | undefined; seq: number }>({ data: undefined, seq: 0 });
  if (head.data !== headAnswer.current.data) headAnswer.current = { data: head.data, seq: ++answers.current };
  const headSeq = headAnswer.current.seq;
  // `version` stands for the reports map, which changes in place.
  const chain = useMemo(
    () => followChain(head.data, current, (cursor) => reports.current.map.get(cursor)?.data),
    [head.data, current, version], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const rows = useMemo(() => mergeRows(chain.pages), [chain]);
  const counts = head.data?.group_counts ?? null;
  const verdict = useMemo(() => {
    if (!chain.complete || head.data === undefined) return null;
    const shown = new Set(rows.map((task) => task.id));
    const pages: PageAnswer[] = chain.cursors.slice(0, chain.pages.length - 1).map((cursor) => {
      const read = readFor(cursor);
      return { seq: read?.seq ?? 0, dropped: (read?.lost ?? []).some((id) => !shown.has(id)) };
    });
    const readToEnd = chain.pages[chain.pages.length - 1]?.next_cursor === null;
    return judgeChain(headSeq, pages, rows.length, counts?.[query.group] ?? null, readToEnd);
  }, [chain, rows, head.data, headSeq, counts, query.group, readFor]);

  const [gen, setGen] = useState(0);
  const [tick, setTick] = useState(0);
  const budget = useRef<Budget>(freshBudget());
  const { refresh: refreshHead } = head;
  useEffect(() => {
    if (verdict === null) return undefined;
    if (verdict.show) budget.current.askedHead = false;
    if (verdict.askHead && !budget.current.askedHead) {
      budget.current.askedHead = true;
      refreshHead();
    }
    if (!verdict.refollow || budget.current.refollowedFor === headSeq) return undefined;
    const wait = budget.current.lastRefollow + REFOLLOW_GAP_MS - Date.now();
    if (wait > 0) {
      const timer = setTimeout(() => setTick((value) => value + 1), wait);
      return () => clearTimeout(timer);
    }
    budget.current.refollowedFor = headSeq;
    budget.current.lastRefollow = Date.now();
    setGen((value) => value + 1);
    return undefined;
  }, [verdict, headSeq, refreshHead, tick]);

  // The head answers again, and the pages are re-read behind it.
  const repair = useCallback(() => {
    budget.current = freshBudget();
    refreshHead();
  }, [refreshHead]);

  const stuck = verdict !== null && !verdict.show
    && !(verdict.askHead && !budget.current.askedHead)
    && !(verdict.refollow && budget.current.refollowedFor !== headSeq);
  // A re-read goes one page at a time behind the head: pages past the first not yet read again are not mounted.
  const behind = chain.cursors.findIndex((cursor) => readFor(cursor)?.gen !== gen);
  const older = chain.cursors.slice(0, behind === -1 ? undefined : behind + 1).map((cursor) => (
    <OlderPage key={`${readKey}|${gen}|${cursor}`} readKey={readKey} board={board} query={query} cursor={cursor} gen={gen} report={report} />
  ));
  return { head, chain, rows, counts, whole: verdict?.show === true, stuck, repair, readFor, older };
}
