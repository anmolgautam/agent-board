// The mounted All tasks view (`/all`). It reads the view's URL through the shell's view route, pages the
// task-list read along its cursor chain, and hands the presentational `AllTasks` its rows, counts and paging.
//
// A live repair keeps the accepted tail on screen behind the newest head.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode } from "react";
import { navigateView, useRoute, viewRouteOf } from "../../app/router";
import type { ViewRoute, ViewTarget } from "../../app/view-route";
import type { TaskPage, TaskSummary } from "../../data";
import { AllTasks, type QueryChange } from "./all-tasks";
import { useTaskChain } from "./chain";
import type { PageRead } from "./page-reports";
import { chainState, compareTaskOrder, mergeRows, overlayHead, pagingFor, requestMore, settle, type Paging } from "./paging";
import { allTasksSearch, catalogGroup, parseAllTasksSearch, type AllTasksQuery } from "./query";

export type AllTasksViewProps = {
  /** The board the shell resolved. Another board starts the list again. */
  board: string;
  /** The shell's view route (`/all` and its own `group`, `q` and `sort`). Without it the view reads the app URL and writes to `/all`. */
  route?: ViewRoute;
  /** The five-dot story glyph for a row (U4's StoryGlyph). Keep it stable, so rows are not drawn again. */
  glyph?: (task: TaskSummary) => ReactNode;
};

type Footer = { hasMore: boolean; capped: boolean };
type Shown = { key: string; head: TaskPage | undefined; rows: TaskSummary[]; provisionalTail?: TaskSummary[]; counts: Record<string, number> | null; depth: number; footer: Footer; at?: number };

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
  const { head, chain, rows, counts, repairing, provisional, whole, stuck, repair, readFor, older } = useTaskChain(board, query, readKey, current);

  // A passing pinned chain is a new base even when the tab cache already has a newer head.
  const [shown, setShown] = useState<Shown | null>(null);
  const readAt = useRef<number | undefined>(undefined);
  readAt.current = head.updatedAt;
  const accepted = useMemo<Shown | null>(() => whole
    ? { key: readKey, head: chain.pages[0], rows, counts, depth: chain.pages.length, footer: chainState(chain), at: readAt.current }
    : null, [whole, readKey, chain, rows, counts]);
  useEffect(() => {
    if (accepted) {
      setPaging(settle(current, chain));
      setShown(accepted);
    } else if (provisional && current.depth > 1) {
      // The next head is already here. Keep this pass's fresher tail for its overlay,
      // preserving the verified rows, depth and footer until a pass checks out.
      setShown(base => base?.key === readKey ? { ...base, provisionalTail: rows } : base);
    } else if (stuck) {
      setShown(base => base?.provisionalTail ? { ...base, provisionalTail: undefined } : base);
    }
  }, [accepted, current, chain, provisional, readKey, rows, stuck]);

  const same = accepted ?? (shown?.key === readKey ? shown : null);
  const headFailed = head.data === undefined && head.status === "error";
  const footer = same?.footer;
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
  const latest = head.data;
  const latestCounts = latest?.group_counts ?? null;
  const total = latestCounts?.[catalogGroup(query.group)] ?? null;
  const newHead = latest !== undefined && latest !== same?.head;
  // An exhausted, contradictory head still needs its bounded validation and Retry.
  const usable = latest !== undefined && (latest.next_cursor !== null || total === null || new Set(latest.items.map(row => row.id)).size === total);
  const updating = same !== null && usable && !stuck && !needFailed && stale.length === 0
    && (newHead || (repairing && !asked));
  const departures = useMemo(() => ({ ids: new Set<string>() }), [readKey]);
  const overlay = useMemo(() => {
    if (!usable || stuck || !newHead || !same) return null;
    const verified = same.depth > 1 ? same.rows : [];
    const tail = updating ? same.provisionalTail : undefined;
    const display = overlayHead(latest, tail ?? verified, query.sort, total, departures.ids);
    // In Open's default Updated order a task can move above the pinned boundary before its
    // new head arrives. Keep its verified row if the provisional pass leaves a gap.
    const floor = Math.min(verified.length, total ?? Infinity);
    if (tail && query.group === "all" && !query.q && query.sort === "updated" && display.rows.length < floor) {
      const previous = overlayHead(latest, verified, query.sort, total, departures.ids);
      display.rows = mergeRows([{ items: display.rows }, { items: previous.rows }])
        .slice(0, floor).sort((left, right) => compareTaskOrder(left, right, "updated"));
    }
    return display;
  }, [usable, stuck, newHead, latest, same, updating, query, total, departures]);
  useEffect(() => {
    if (overlay) departures.ids = overlay.departed;
    else if (whole && !newHead) departures.ids.clear();
  }, [overlay, whole, newHead, departures]);
  const view = overlay ? { rows: overlay.rows, counts: latestCounts } : same ?? shown;
  // A filtered head can prove a departure before any page identifies its replacement.
  // Reserve that row's space and count only the task IDs we can actually show.
  const reservedRows = same && view ? Math.max(0, Math.min(same.rows.length, total ?? Infinity) - view.rows.length) : 0;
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
        updatedAt={stale.reduce((oldest, read) => Math.min(oldest, read.updatedAt ?? oldest), same?.at ?? Infinity)}
        updating={updating}
        reservedRows={reservedRows}
        now={now}
        hasMore={footer?.hasMore}
        capped={footer?.capped}
        more={more}
        onShowMore={onShowMore}
        onRetry={onRetry}
        glyph={glyph}
      />
    </>
  );
}
