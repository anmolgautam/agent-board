// Activity over the data layer: the newest page of the board's events, then older pages on the reader's request.
//
// Every read is a cached `useActivity` read keyed by its cursor (one component per older page, as the task column
// does), so the cache owns cancellation, retries, live refresh and the 401 path. The API pages with exclusive keyset
// cursors: the page before a cursor never changes, but the newest page, and so every cursor behind it, moves when an
// event arrives. A refresh therefore rebuilds the chain from the new newest page, reading as many older pages as the
// reader asked for, and the list on screen changes only when every link of the new chain is in. So a single insert
// or a burst of any size never leaves a gap, and nothing on screen is repeated.
import { useCallback, useEffect, useRef, useState, type ReactElement } from "react";
import { useActivity, type EventPage, type PublicEvent, type ReadResult } from "../../data";
import { ActivityTimeline, FEED_CAP } from "./activity-view";
import { mergePages } from "./timeline";

const PAGE = 50;
/** Older pages the feed reads at most, after the newest page: 1,000 events in all. */
const MAX_OLDER = FEED_CAP / PAGE - 1;
const TICK = 60_000;

type PageRead = Pick<ReadResult<EventPage>, "data" | "status" | "error" | "refresh">;
type Report = (before: string, read: PageRead | undefined) => void;

interface OlderPageProps {
  board: string;
  before: string;
  depth: number;
  /** How many older pages the reader asked for. */
  want: number;
  report: Report;
}

/** One older page. It reports its read under the cursor it answers and renders the next page while more are wanted. */
function OlderPage({ board, before, depth, want, report }: OlderPageProps): ReactElement | null {
  const { data, status, error, refresh } = useActivity({ board, before, limit: PAGE });
  useEffect(() => {
    report(before, { data, status, error, refresh });
  }, [report, before, data, status, error, refresh]);
  useEffect(() => () => report(before, undefined), [report, before]);
  const next = data?.next_cursor;
  return next && depth + 1 < want ? <OlderPage board={board} before={next} depth={depth + 1} want={want} report={report} /> : null;
}

/** The current cursor chain from the newest page, using only reads made for those exact cursors. */
function walk(head: EventPage, reports: ReadonlyMap<string, PageRead>, want: number): { pages: EventPage[] | null; blocker: PageRead | null } {
  const pages: EventPage[] = [];
  let cursor = head.next_cursor;
  for (let depth = 0; cursor !== null && depth < want; depth += 1) {
    const read = reports.get(cursor);
    if (read?.data === undefined) return { pages: null, blocker: read?.status === "error" ? read : null };
    pages.push(read.data);
    cursor = read.data.next_cursor;
  }
  return { pages, blocker: null };
}

/** The last complete list: the newest page and every older page read so far, merged newest first. */
interface Shown {
  pages: readonly EventPage[];
  events: PublicEvent[];
  /** The cursor after the oldest page shown, or null at the start of the board. */
  cursor: string | null;
}

const samePages = (a: readonly EventPage[], b: readonly EventPage[]) => a.length === b.length && a.every((page, i) => page === b[i]);

function useShown(head: EventPage | undefined, older: EventPage[] | null): Shown | null {
  const held = useRef<Shown | null>(null);
  if (head !== undefined && older !== null) {
    const pages = [head, ...older];
    if (held.current === null || !samePages(held.current.pages, pages)) {
      held.current = { pages, events: mergePages(pages.map((page) => page.items)), cursor: pages.at(-1)?.next_cursor ?? null };
    }
  }
  return held.current;
}

/** The clock for chapters and ages, moved on once a minute. */
function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function Feed({ board }: { board: string }): ReactElement {
  const head = useActivity({ board, limit: PAGE });
  const reports = useRef(new Map<string, PageRead>());
  const [, bump] = useState(0);
  const [want, setWant] = useState(0);
  const now = useMinuteClock();
  const report = useCallback<Report>((before, read) => {
    if (read === undefined) reports.current.delete(before);
    else reports.current.set(before, read);
    bump((value) => value + 1);
  }, []);

  const chain = head.data === undefined ? null : walk(head.data, reports.current, want);
  const shown = useShown(head.data, chain?.pages ?? null);
  const olderShown = shown === null ? 0 : shown.pages.length - 1;
  const capped = shown !== null && shown.cursor !== null && olderShown >= MAX_OLDER;
  const hasMore = shown !== null && shown.cursor !== null && !capped;
  const blocker = chain?.blocker ?? null;
  // A chain that ended early (the board has fewer pages than asked for) is not loading.
  const loadingOlder = want > olderShown && blocker === null && shown?.cursor !== null;

  const onLoadOlder = useCallback(() => {
    if (blocker !== null) blocker.refresh();
    else if (hasMore && want <= olderShown) setWant(olderShown + 1);
  }, [blocker, hasMore, want, olderShown]);

  if (shown === null && head.status === "error") {
    return (
      <section className="act" aria-label="Activity">
        <div role="alert" className="a-empty">
          <p className="a-end-note">Activity did not load. Check that the board is running, then retry.</p>
          <button type="button" className="a-link" onClick={head.refresh}>Retry</button>
        </div>
      </section>
    );
  }

  return (
    <>
      <ActivityTimeline
        events={shown?.events ?? null}
        now={now}
        hasMore={hasMore}
        capped={capped}
        loadingOlder={loadingOlder}
        olderFailed={blocker !== null}
        onLoadOlder={onLoadOlder}
      />
      {head.data?.next_cursor && want > 0 ? (
        <OlderPage board={board} before={head.data.next_cursor} depth={0} want={want} report={report} />
      ) : null}
    </>
  );
}

/** The board-wide Activity view at `/activity`: time chapters of task groups, newest first, 50 events a page. */
export function ActivityView({ board }: { board: string }): ReactElement {
  return <Feed key={board} board={board} />;
}
