// The mounted All tasks view (`/all`). It reads the view's URL through the shell's view route, pages the
// task-list read along its cursor chain, and hands the presentational `AllTasks` its rows, counts and paging.
//
// A live repair can hold the last whole list for up to two seconds before showing the latest arrived pages.
import { useCallback, useEffect, useMemo, useState, type ReactElement, type ReactNode } from "react";
import { navigateView, useRoute, viewRouteOf } from "../../app/router";
import type { ViewRoute, ViewTarget } from "../../app/view-route";
import type { TaskPage, TaskSummary } from "../../data";
import { AllTasks, type QueryChange } from "./all-tasks";
import { useTaskChain, type PageRead } from "./chain";
import { chainState, pagingFor, requestMore, settle, type Paging } from "./paging";
import { allTasksSearch, parseAllTasksSearch, type AllTasksQuery } from "./query";

export type AllTasksViewProps = {
  /** The board the shell resolved. Another board starts the list again. */
  board: string;
  /** The shell's view route (`/all` and its own `group`, `q` and `sort`). Without it the view reads the app URL and writes to `/all`. */
  route?: ViewRoute;
  /** The five-dot story glyph for a row (U4's StoryGlyph). Keep it stable, so rows are not drawn again. */
  glyph?: (task: TaskSummary) => ReactNode;
};

type Footer = { hasMore: boolean; capped: boolean };
type Shown = { key: string; head: TaskPage | undefined; rows: TaskSummary[]; counts: Record<string, number> | null; depth: number; footer: Footer };

const MAX_STALE_MS = 2000;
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

/** One board's list: the paging, the last whole list, and what the footer offers. */
function BoardTasks({ board, query, onQueryChange, glyph }: BoardTasksProps): ReactElement {
  const now = useMinuteClock();
  const readKey = JSON.stringify([board, query.group, query.q, query.sort]);
  const [paging, setPaging] = useState<Paging>(() => pagingFor(readKey));
  const current = useMemo(() => pagingFor(readKey, paging), [readKey, paging]);
  const { head, chain, rows, counts, latestRows, whole, stuck, repair, readFor, older } = useTaskChain(board, query, readKey, current);

  // The last whole list, so a refresh or a new filter never shows a list with a gap.
  const [shown, setShown] = useState<Shown | null>(null);
  useEffect(() => {
    if (!whole) return;
    setPaging(settle(current, chain));
    setShown({ key: readKey, head: chain.pages[0], rows, counts, depth: chain.pages.length, footer: chainState(chain) });
  }, [whole, current, chain, readKey, rows, counts]);

  const same = shown !== null && shown.key === readKey ? shown : null;
  const headFailed = head.data === undefined && head.status === "error";
  const footer = whole ? chainState(chain) : same?.footer ?? { hasMore: false, capped: false };
  const need = chain.need === null ? undefined : readFor(chain.need);
  // A page the owner asked for with Show more is on its way; a re-followed chain keeps the footer it had.
  const asked = !whole && !stuck && same !== null && current.depth > same.depth;
  // A failed page the owner asked for is a Show more failure; one read again behind the head is a failed refresh.
  const needFailed = need?.status === "error";
  const more = needFailed && asked ? "error" : asked ? "loading" : "idle";

  // A read that had answered and then failed to refresh keeps its rows; the footer says so and Retry asks again.
  const stale = [head, ...chain.cursors.map(readFor)].filter(
    (read): read is PageRead => read !== undefined && read.data !== undefined && read.status === "error",
  );
  // Depend on the waiting state, not individual answers: a new head cannot restart the deadline.
  const waiting = same !== null && head.data !== undefined && (!asked || head.data !== same.head)
    && !whole && !stuck && !needFailed;
  const [expiredKey, setExpiredKey] = useState<string | null>(null);
  useEffect(() => {
    if (!waiting) {
      setExpiredKey(null);
      return;
    }
    const timer = setTimeout(() => setExpiredKey(readKey), MAX_STALE_MS);
    return () => clearTimeout(timer);
  }, [waiting, readKey]);
  const updating = waiting && expiredKey === readKey;
  const view = updating ? { rows: latestRows(), counts: head.data?.group_counts ?? null } : whole ? { rows, counts } : shown;
  const onRetry = () => {
    if (headFailed) head.refresh();
    for (const read of stale) read.refresh();
    if (needFailed) need.refresh();
    if (stuck) repair();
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
        status={headFailed || (stuck && same === null) ? "error" : view === null ? "loading" : "ready"}
        refreshing={!whole && shown !== null && same === null}
        refreshFailed={stale.length > 0 || stuck || (needFailed && !asked)}
        updating={updating}
        now={now}
        hasMore={!updating && footer.hasMore}
        capped={!updating && footer.capped}
        more={updating ? "idle" : more}
        onShowMore={onShowMore}
        onRetry={onRetry}
        glyph={glyph}
      />
    </>
  );
}
