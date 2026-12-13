// The mounted All tasks view (`/all`). It reads the view's URL through the shell's view route, pages the
// task-list read along its cursor chain, and hands the presentational `AllTasks` its rows, counts and paging.
//
// Every read is a cached read: the head page here, and each older page in its own `OlderPage`, so each is
// keyed, abortable and refreshed by live updates on its own. The pages are keyset pages, so a refresh of the
// head can move every cursor behind it; the chain is therefore re-followed from the current head each time
// (see `paging.ts`), and until it is whole again the last whole list stays on screen.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode } from "react";
import { useRoute, viewRouteOf } from "../../app/router";
import type { ViewRoute } from "../../app/view-route";
import { useTasks, type ReadResult, type TaskPage, type TaskSummary } from "../../data";
import { AllTasks, type QueryChange } from "./all-tasks";
import { chainState, followChain, mergeRows, pagingFor, requestMore, settle, type Paging } from "./paging";
import { allTasksSearch, parseAllTasksSearch, tasksRead, type AllTasksQuery } from "./query";

export type AllTasksViewProps = {
  /** The board the shell resolved. Another board starts the list again. */
  board: string;
  /** The shell's view route (`/all` and its own `group`, `q` and `sort`). Without it the view reads the app URL. */
  route?: ViewRoute;
  /** The five-dot story glyph for a row (U4's StoryGlyph). Keep it stable, so rows are not drawn again. */
  glyph?: (task: TaskSummary) => ReactNode;
};

type PageRead = Pick<ReadResult<TaskPage>, "data" | "status" | "error" | "refresh">;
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

export function AllTasksView({ board, route, glyph }: AllTasksViewProps): ReactElement {
  const app = useRoute();
  const viewRoute = route ?? viewRouteOf(app);
  const search = viewRoute.search.toString();
  const query = useMemo(() => parseAllTasksSearch(search), [search]);
  const { navigate } = viewRoute;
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

/** One board's list: the head read, the cursor chain and the last whole list. */
function BoardTasks({ board, query, onQueryChange, glyph }: BoardTasksProps): ReactElement {
  const now = useMinuteClock();

  // The older pages' reads, by cursor, for the current board, filter, search and sort only.
  const readKey = JSON.stringify([board, query.group, query.q, query.sort]);
  const reports = useRef<{ key: string; map: Map<string, PageRead> }>({ key: readKey, map: new Map() });
  if (reports.current.key !== readKey) reports.current = { key: readKey, map: new Map() };
  const [version, bump] = useState(0);
  const report = useCallback<Report>((key, cursor, read) => {
    const current = reports.current;
    if (current.key !== key) return;
    if (read === undefined) current.map.delete(cursor);
    else current.map.set(cursor, read);
    bump((value) => value + 1);
  }, []);

  const head = useTasks(tasksRead(board, query));
  const [paging, setPaging] = useState<Paging>(() => pagingFor(readKey));
  const current = useMemo(() => pagingFor(readKey, paging), [readKey, paging]);
  // `version` stands for the reports map, which changes in place.
  const chain = useMemo(
    () => followChain(head.data, current, (cursor) => reports.current.map.get(cursor)?.data),
    [head.data, current, version], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const rows = useMemo(() => mergeRows(chain.pages), [chain]);
  const whole = chain.complete && head.data !== undefined;
  const counts = head.data?.group_counts ?? null;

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
  const need = chain.need === null ? undefined : reports.current.map.get(chain.need);
  // A page the owner asked for with Show more is on its way; a re-followed chain keeps the footer it had.
  const asked = !whole && same !== null && current.depth > same.depth;
  const more = need?.status === "error" ? "error" : asked ? "loading" : "idle";

  // A read that had answered and then failed to refresh keeps its rows; the footer says so and Retry asks again.
  const stale = [head, ...chain.cursors.map((cursor) => reports.current.map.get(cursor))].filter(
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
      {chain.cursors.map((cursor) => (
        <OlderPage key={`${readKey}|${cursor}`} readKey={readKey} board={board} query={query} cursor={cursor} report={report} />
      ))}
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
