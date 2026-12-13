// The mounted All tasks view (`/all`). It reads the view's URL through the shell's view route, pages the
// task-list read along its cursor chain, and hands the presentational `AllTasks` its rows, counts and paging.
//
// Every read is a cached read: the head page here, and each older page in its own `OlderPage`, so each is
// keyed, abortable and refreshed by live updates on its own. The pages are keyset pages, so a refresh of the
// head can move every cursor behind it; the chain is therefore re-followed from the current head each time
// (see `paging.ts`), and until it is whole again the last whole list stays on screen.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode } from "react";
import { navigateView, useRoute, viewRouteOf } from "../../app/router";
import type { ViewRoute, ViewTarget } from "../../app/view-route";
import { useTasks, type ReadResult, type TaskPage, type TaskSummary } from "../../data";
import { AllTasks, type QueryChange } from "./all-tasks";
import { chainState, followChain, mergeRows, needsNewerHead, pagingFor, requestMore, settle, type Answer, type Paging } from "./paging";
import { allTasksSearch, parseAllTasksSearch, tasksRead, type AllTasksQuery } from "./query";

export type AllTasksViewProps = {
  /** The board the shell resolved. Another board starts the list again. */
  board: string;
  /** The shell's view route (`/all` and its own `group`, `q` and `sort`). Without it the view reads the app URL and writes to `/all`. */
  route?: ViewRoute;
  /** The five-dot story glyph for a row (U4's StoryGlyph). Keep it stable, so rows are not drawn again. */
  glyph?: (task: TaskSummary) => ReactNode;
};

type PageRead = Pick<ReadResult<TaskPage>, "data" | "status" | "error" | "refresh">;
type Reported = PageRead & Answer;
type Report = (key: string, cursor: string, read: PageRead | undefined) => void;
type Footer = { hasMore: boolean; capped: boolean };
type Shown = { key: string; rows: TaskSummary[]; counts: Record<string, number> | null; depth: number; footer: Footer };

const MINUTE = 60_000;

/** The time row ages are measured from, moved on once a minute. */
function useMinuteClock(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), MINUTE);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** One older page: it reads its cursor and reports the read under it, for the key it was read for. */
function OlderPage({ readKey, board, query, cursor, report }: { readKey: string; board: string; query: AllTasksQuery; cursor: string; report: Report }): null {
  const { data, status, error, refresh } = useTasks(tasksRead(board, query, cursor));
  useEffect(() => {
    report(readKey, cursor, { data, status, error, refresh });
  }, [report, readKey, cursor, data, status, error, refresh]);
  useEffect(() => () => report(readKey, cursor, undefined), [report, readKey, cursor]);
  return null;
}

function navigateAll(to: ViewTarget, options?: { replace?: boolean }): void {
  navigateView({ ...to, path: "/all" }, options);
}

export function AllTasksView({ board, route, glyph }: AllTasksViewProps): ReactElement {
  const app = useRoute();
  const viewRoute = route ?? viewRouteOf(app);
  // Without the shell's route, every write names `/all`, so a filter change can never land on another page.
  const navigate = route?.navigate ?? navigateAll;
  const search = viewRoute.search.toString();
  const query = useMemo(() => parseAllTasksSearch(search), [search]);
  const onQueryChange = useCallback(
    (next: AllTasksQuery, how: QueryChange) => navigate({ search: allTasksSearch(next) }, { replace: how === "replace" }),
    [navigate],
  );
  // Each board is its own list: rows, paging, focus and a pending search never cross to another board.
  return <BoardTasks key={board} board={board} query={query} onQueryChange={onQueryChange} glyph={glyph} />;
}

type BoardTasksProps = Required<Pick<AllTasksViewProps, "board">> & Pick<AllTasksViewProps, "glyph"> & {
  query: AllTasksQuery;
  onQueryChange: (next: AllTasksQuery, how: QueryChange) => void;
};

/**
 * The head read and the cursor chain behind it for one board, filter, search and sort (`readKey`). `whole` is true
 * only for a complete chain that is one consistent list; for an inconsistent one the head is asked again first.
 * `older` holds the older pages' reads and must be rendered.
 */
function useTaskChain(board: string, query: AllTasksQuery, readKey: string, current: Paging) {
  // Each new answer, head or older page, takes the next number, so the list can tell which read is newer.
  const answers = useRef(0);
  const reports = useRef<{ key: string; map: Map<string, Reported> }>({ key: readKey, map: new Map() });
  if (reports.current.key !== readKey) reports.current = { key: readKey, map: new Map() };
  const [version, bump] = useState(0);
  const report = useCallback<Report>((key, cursor, read) => {
    const current = reports.current;
    if (current.key !== key) return;
    const before = current.map.get(cursor);
    if (read === undefined) current.map.delete(cursor);
    else if (read.data !== undefined && read.data !== before?.data) current.map.set(cursor, { ...read, seq: ++answers.current, again: before?.data !== undefined });
    else current.map.set(cursor, { ...read, seq: before?.seq ?? 0, again: before?.again ?? false });
    bump((value) => value + 1);
  }, []);
  const readFor = (cursor: string): Reported | undefined => reports.current.map.get(cursor);

  const head = useTasks(tasksRead(board, query));
  const headAnswer = useRef<{ data: TaskPage | undefined; seq: number }>({ data: undefined, seq: 0 });
  if (head.data !== headAnswer.current.data) headAnswer.current = { data: head.data, seq: ++answers.current };
  // `version` stands for the reports map, which changes in place.
  const chain = useMemo(
    () => followChain(head.data, current, (cursor) => reports.current.map.get(cursor)?.data),
    [head.data, current, version], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const rows = useMemo(() => mergeRows(chain.pages), [chain]);
  const counts = head.data?.group_counts ?? null;
  const held = chain.complete && head.data !== undefined && needsNewerHead(
    { seq: headAnswer.current.seq, again: false },
    chain.cursors.slice(0, chain.pages.length - 1).map((cursor) => readFor(cursor) ?? { seq: 0, again: false }),
    rows.length,
    counts?.[query.group] ?? null,
    chain.pages[chain.pages.length - 1]?.next_cursor === null,
  );
  // Ask the head once per answer it gave, so a hold always ends and never loops on one answer.
  const askedHead = useRef(-1);
  const { refresh: refreshHead } = head;
  useEffect(() => {
    if (!held || askedHead.current === headAnswer.current.seq) return;
    askedHead.current = headAnswer.current.seq;
    refreshHead();
  }, [held, refreshHead]);

  const older = chain.cursors.map((cursor) => (
    <OlderPage key={`${readKey}|${cursor}`} readKey={readKey} board={board} query={query} cursor={cursor} report={report} />
  ));
  return { head, chain, rows, counts, whole: chain.complete && head.data !== undefined && !held, readFor, older };
}

/** One board's list: the paging, the last whole list, and what the footer offers. */
function BoardTasks({ board, query, onQueryChange, glyph }: BoardTasksProps): ReactElement {
  const now = useMinuteClock();
  const readKey = JSON.stringify([board, query.group, query.q, query.sort]);
  const [paging, setPaging] = useState<Paging>(() => pagingFor(readKey));
  const current = useMemo(() => pagingFor(readKey, paging), [readKey, paging]);
  const { head, chain, rows, counts, whole, readFor, older } = useTaskChain(board, query, readKey, current);

  // The last whole list, so a refresh or a new filter never shows a list with a gap.
  const [shown, setShown] = useState<Shown | null>(null);
  useEffect(() => {
    if (!whole) return;
    setPaging(settle(current, chain));
    setShown({ key: readKey, rows, counts, depth: chain.pages.length, footer: chainState(chain) });
  }, [whole, current, chain, readKey, rows, counts]);

  const same = shown !== null && shown.key === readKey ? shown : null;
  const headFailed = head.data === undefined && head.status === "error";
  const view = whole ? { rows, counts } : shown;
  const footer = whole ? chainState(chain) : same?.footer ?? { hasMore: false, capped: false };
  const need = chain.need === null ? undefined : readFor(chain.need);
  // A page the owner asked for with Show more is on its way; a re-followed chain keeps the footer it had.
  const asked = !whole && same !== null && current.depth > same.depth;
  const more = need?.status === "error" ? "error" : asked ? "loading" : "idle";

  // A read that had answered and then failed to refresh keeps its rows; the footer says so and Retry asks again.
  const stale = [head, ...chain.cursors.map(readFor)].filter(
    (read): read is PageRead => read !== undefined && read.data !== undefined && read.status === "error",
  );
  const onRetry = () => {
    if (headFailed) head.refresh();
    for (const read of stale) read.refresh();
  };

  const onShowMore = () => {
    if (need?.status === "error") need.refresh();
    else setPaging(requestMore(current));
  };

  return (
    <>
      {older}
      <AllTasks
        query={query}
        onQueryChange={onQueryChange}
        rows={view?.rows ?? []}
        counts={view?.counts ?? null}
        status={headFailed ? "error" : view === null ? "loading" : "ready"}
        refreshing={!whole && shown !== null && same === null}
        refreshFailed={stale.length > 0}
        now={now}
        hasMore={footer.hasMore}
        capped={footer.capped}
        more={more}
        onShowMore={onShowMore}
        onRetry={onRetry}
        glyph={glyph}
      />
    </>
  );
}
