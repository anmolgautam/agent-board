// Pin one cursor chain at a time and coalesce incoming heads into one latest follow-up.
// A pass reads at most 20 pages back to back in cursor order. Boundary changes and rereads
// share a one-second start interval. Reread older pages once per head answer. Changed head
// IDs or group counts renew the head ask. Identical answers that still disagree stop at Retry.
// A finished pass with a queued successor can supply the provisional tail beneath the newest
// head. Only a passing check settles paging and replaces the verified list.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useTasks, type ReadResult, type TaskPage } from "../../data";
import { followChain, judgeChain, mergeRows, sameHeadMembership, type Chain, type PageAnswer, type Paging } from "./paging";
import { createPageReports, type PageRead, type Reported } from "./page-reports";
import { catalogGroup, tasksRead, type AllTasksQuery } from "./query";

type Report = (cursor: string, read: PageRead | undefined, gen: number) => void;

/** Re-reads of the older pages start at most this often. */
const REFOLLOW_GAP_MS = 1000;

/**
 * One older page: it reads its cursor and reports the read under it, for the key it was read for. Data the cache
 * already held at mount is usable for Show more. A repair needs an answer newer than that snapshot.
 */
function OlderPage({ board, query, cursor, gen, requireFresh, report }: {
  board: string; query: AllTasksQuery; cursor: string; gen: number; requireFresh: boolean; report: Report;
}): null {
  const { data, status, error, refresh } = useTasks(tasksRead(board, query, cursor));
  const baseline = useRef(requireFresh ? data : undefined);
  const fresh = data === baseline.current ? undefined : data;
  useEffect(() => {
    if (data === undefined || data !== baseline.current || status !== "success") return;
    // The old subscriber may have just unmounted, starting a cold load. Only ask if the
    // shared snapshot survives subscription and still needs refreshing on the next turn.
    const timer = setTimeout(refresh, 0);
    return () => clearTimeout(timer);
  }, [data, status, refresh]);
  useEffect(() => {
    report(cursor, { data: fresh, status, error, refresh }, gen);
  }, [report, cursor, fresh, status, error, refresh, gen]);
  useEffect(() => () => report(cursor, undefined, gen), [report, cursor, gen]);
  return null;
}

type Budget = { askedHead: TaskPage | null; refollowedFor: number; lastRefollow: number };
const freshBudget = (): Budget => ({ askedHead: null, refollowedFor: -1, lastRefollow: -Infinity });

/** Both a moved boundary and a reread of the same boundary consume the same start budget. */
function scheduleRefollow(budget: Budget, follow: () => void) {
  const start = () => {
    budget.lastRefollow = Date.now();
    follow();
  };
  const wait = budget.lastRefollow + REFOLLOW_GAP_MS - Date.now();
  if (wait <= 0) return start();
  const timer = setTimeout(start, wait);
  return () => clearTimeout(timer);
}

type HeadAnswer = { key: string; data: TaskPage | undefined; seq: number };

export type TaskChain = {
  head: ReadResult<TaskPage>;
  chain: Chain<TaskPage>;
  rows: TaskPage["items"];
  counts: Record<string, number> | null;
  /** A newer head is queued, or pages behind the active head need another read. */
  repairing: boolean;
  /** A completed but mismatched pass overtaken by a newer head. */
  provisional: boolean;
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
  // A new query gets its own maps and reporting callback, including during old-page cleanup.
  const reports = useMemo(createPageReports, [readKey]);
  const [version, bump] = useState(0);
  const report = useCallback<Report>((cursor, read, gen) => {
    const before = reports.live.get(cursor);
    // A page from an earlier re-read unmounting must not remove the newer read of the same cursor.
    if (read === undefined) {
      if (before?.gen === gen) reports.live.delete(cursor);
    } else if (read.data !== undefined && read.data !== before?.data) {
      const ids = new Set(read.data.items.map((task) => task.id));
      const previous = before?.data?.items.map((task) => task.id) ?? reports.previousIds.get(cursor) ?? [];
      const lost = previous.filter((id) => !ids.has(id));
      reports.previousIds.delete(cursor);
      reports.live.set(cursor, { ...read, seq: ++answers.current, lost, gen });
    } else reports.live.set(cursor, { ...read, seq: before?.seq ?? 0, lost: before?.lost ?? [], gen });
    bump((value) => value + 1);
  }, [reports]);
  const readFor = useCallback((cursor: string) => reports.live.get(cursor), [reports]);

  const head = useTasks(tasksRead(board, query));
  const lastHead = useRef<HeadAnswer>({ key: readKey, data: undefined, seq: 0 });
  if (lastHead.current.key !== readKey || head.data !== lastHead.current.data) {
    lastHead.current = { key: readKey, data: head.data, seq: ++answers.current };
  }
  const latest = lastHead.current;
  const [active, setActive] = useState(latest);
  const target = active.key === readKey && active.data && latest.data ? active : latest;
  const headSeq = target.seq;
  const [gen, setGen] = useState(0);
  const answerFor = useCallback((cursor: string) => {
    const answer = reports.prefix.get(cursor) ?? readFor(cursor);
    return answer?.gen === gen ? answer : undefined;
  }, [reports, readFor, gen]);
  // `version` stands for the reports map, which changes in place.
  const chain = useMemo(
    () => followChain(target.data, current, (cursor) => answerFor(cursor)?.data),
    [target, current, answerFor, version], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const rows = useMemo(() => mergeRows(chain.pages), [chain]);
  const counts: Readonly<Record<string, number>> | null = target.data?.group_counts ?? null;
  const verdict = useMemo(() => {
    if (!chain.complete || target.data === undefined) return null;
    const shown = new Set(rows.map((task) => task.id));
    const pages: PageAnswer[] = chain.cursors.slice(0, chain.pages.length - 1).map((cursor) => {
      const read = answerFor(cursor);
      return { seq: read?.seq ?? 0, dropped: (read?.lost ?? []).some((id) => !shown.has(id)) };
    });
    const readToEnd = chain.pages[chain.pages.length - 1]?.next_cursor === null;
    return judgeChain(headSeq, pages, rows.length, counts?.[catalogGroup(query.group)] ?? null, readToEnd);
  }, [chain, rows, target, headSeq, counts, query.group, answerFor]);

  const refreshDepth = useRef(1);
  const budget = useRef<Budget>(freshBudget());
  const { refresh: refreshHead } = head;
  const failed = chain.need !== null && readFor(chain.need)?.status === "error";
  const pending = target !== latest;
  useEffect(() => {
    const asked = budget.current.askedHead;
    if (asked && latest.data && !sameHeadMembership(asked, latest.data)) {
      budget.current.askedHead = null;
    }
  }, [latest]);

  useEffect(() => {
    const { prefix, previousIds } = reports;
    if (active !== target || (pending && (chain.complete || failed))) {
      if (active.key !== latest.key) budget.current = freshBudget();
      const adopt = () => {
        prefix.clear();
        previousIds.clear();
        refreshDepth.current = current.depth;
        setActive(latest);
      };
      const next = latest.data?.next_cursor;
      if (pending && current.depth > 1 && next && next !== target.data?.next_cursor) {
        return scheduleRefollow(budget.current, adopt);
      }
      adopt();
    } else if (chain.need) {
      // A live reread of a predecessor may also move its boundary. Keep the answered path
      // until the requested page returns, so each pass visits at most MAX_PAGES.
      for (const cursor of chain.cursors) {
        const answer = answerFor(cursor);
        if (answer?.data) prefix.set(cursor, answer);
      }
    } else {
      // Replay any cache updates received during the pass, once its snapshot is complete.
      const changed = [...prefix].some(([cursor, answer]) => readFor(cursor) !== answer);
      prefix.clear();
      previousIds.clear();
      if (changed) bump((value) => value + 1);
    }
  }, [active, target, pending, latest, failed, current.depth, chain, answerFor, readFor, reports]);

  useEffect(() => {
    if (verdict?.show) budget.current.askedHead = null;
    if (pending || active !== target || verdict === null) return;
    if (verdict.askHead && target.data && !budget.current.askedHead) {
      budget.current.askedHead = target.data;
      refreshHead();
    }
    if (!verdict.refollow || budget.current.refollowedFor === headSeq) return undefined;
    return scheduleRefollow(budget.current, () => {
      budget.current.refollowedFor = headSeq;
      refreshDepth.current = chain.pages.length;
      // Only remounting this chain needs history. A retired cursor has no live answer to compare.
      reports.previousIds.clear();
      for (const cursor of chain.cursors) {
        const page = readFor(cursor)?.data;
        if (page) reports.previousIds.set(cursor, page.items.map((task) => task.id));
      }
      setGen((value) => value + 1);
    });
  }, [active, target, pending, verdict, headSeq, refreshHead, chain, readFor, reports]);

  // The head answers again, and the pages are re-read behind it.
  const repair = useCallback(() => {
    budget.current = freshBudget();
    refreshHead();
  }, [refreshHead]);

  const stuck = !pending && verdict !== null && !verdict.show
    && !(verdict.askHead && !budget.current.askedHead)
    && !(verdict.refollow && budget.current.refollowedFor !== headSeq);
  // A re-read goes one page at a time behind the head: pages past the first not yet read again are not mounted.
  const older = chain.cursors.map((cursor, index) => (
    <OlderPage key={`${readKey}|${gen}|${cursor}`} board={board} query={query} cursor={cursor}
      gen={gen} requireFresh={current.end || index + 2 <= refreshDepth.current} report={report} />
  ));
  const repairing = pending || !chain.complete || verdict?.refollow === true;
  // Publish a passing result even with a newer head queued. With no successor, finish any scheduled reread
  // before replacing the accepted tail, including the first recovery pass after Retry.
  const whole = verdict?.show === true && (pending || !verdict.refollow);
  // A new head (including Retry) cannot republish a pass that finished before it arrived.
  const finished = useRef<Chain<TaskPage> | null>(null);
  const provisional = pending && verdict?.show === false && finished.current !== chain;
  useEffect(() => {
    if (verdict !== null) finished.current = chain;
  }, [chain, verdict]);
  return { head, chain, rows, counts, repairing, provisional, whole, stuck, repair, readFor, older };
}
