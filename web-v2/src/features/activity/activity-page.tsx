// Activity over the data layer: the newest page of the board's events, then older pages on the reader's request.
//
// Every read is a cached `useActivity` read keyed by its cursor (one component per older page, as the task column
// does), so the cache owns cancellation, retries, live refresh and the 401 path. The API pages with exclusive keyset
// cursors: the page before a cursor never changes, but the newest page, and so every cursor behind it, moves when an
// event arrives. A refresh therefore rebuilds the chain from the new newest page, reading as many older pages as the
// reader asked for, and the list on screen changes only when every link of the new chain is in. So a single insert
// or a burst of any size never leaves a gap, and nothing on screen is repeated.
import { useCallback, useEffect, useRef, useState, type ReactElement } from "react";
import { useActivity, type ApiError, type EventPage, type PublicEvent, type ReadResult } from "../../data";
import { ActivityTimeline, FEED_CAP } from "./activity-view";
import { mergePages } from "./timeline";

const PAGE = 50;
/**
 * The cap is in events (FEED_CAP): the API's byte budget can shorten a page and still give a cursor, so pages keep
 * coming while fewer than FEED_CAP events are shown. This bounds the pages behind it as a backstop, since every
 * loaded page is read again on each refresh.
 */
const MAX_OLDER = 99;
const TICK = 60_000;
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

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
  /** At most FEED_CAP events. */
  events: PublicEvent[];
  /** Older events exist beyond the list: the oldest page has a cursor, or the cap cut the list. */
  more: boolean;
  /** The list stopped at the cap (in events, or the page backstop) with older events left. */
  capped: boolean;
}

const samePages = (a: readonly EventPage[], b: readonly EventPage[]) => a.length === b.length && a.every((page, i) => page === b[i]);

function shownOf(pages: readonly EventPage[]): Shown {
  const merged = mergePages(pages.map((page) => page.items));
  const cursor = pages.at(-1)?.next_cursor ?? null;
  const more = cursor !== null || merged.length > FEED_CAP;
  return { pages, events: merged.slice(0, FEED_CAP), more, capped: more && (merged.length >= FEED_CAP || pages.length > MAX_OLDER) };
}

/**
 * The list on screen. It changes only when the newest page and its whole cursor chain are in; it is dropped as soon
 * as the newest page has no data, so a read the cache withdrew (a 403 or 404, a discard, a sign-out) is never shown.
 */
function useShown(head: EventPage | undefined, older: EventPage[] | null): Shown | null {
  const held = useRef<Shown | null>(null);
  if (head === undefined) held.current = null;
  else if (older !== null) {
    const pages = [head, ...older];
    if (held.current === null || !samePages(held.current.pages, pages)) held.current = shownOf(pages);
  }
  return held.current;
}

/** When the newest page last changed, for the stale line. */
function useUpdatedAt(head: EventPage | undefined): number | null {
  const last = useRef<{ page: EventPage | undefined; at: number | null }>({ page: undefined, at: null });
  if (head !== last.current.page) last.current = { page: head, at: head === undefined ? null : Date.now() };
  return last.current.at;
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
  const updatedAt = useUpdatedAt(head.data);
  const olderShown = shown === null ? 0 : shown.pages.length - 1;
  const capped = shown?.capped ?? false;
  const hasMore = shown !== null && shown.more && !capped;
  const blocker = chain?.blocker ?? null;
  // A Retry of a failed page is pending until its read settles: the chain completes, or a new error arrives.
  const [retried, setRetried] = useState<ApiError | null>(null);
  const retrying = retried !== null && chain !== null && chain.pages === null && (blocker === null || blocker.error === retried);
  useEffect(() => {
    if (retried !== null && !retrying) setRetried(null);
  }, [retried, retrying]);
  // A chain that ended early (the board has fewer pages than asked for) is not loading.
  const loadingOlder = retrying || (want > olderShown && blocker === null && shown !== null && shown.more);

  const onLoadOlder = useCallback(() => {
    if (blocker !== null) {
      setRetried(blocker.error ?? null);
      blocker.refresh();
    } else if (hasMore && want <= olderShown) setWant(olderShown + 1);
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

  // The newest page failed behind a list that is still valid: keep it, say how old it is, and offer Retry.
  const stale = shown !== null && head.status === "error" && updatedAt !== null ? (
    <p className="a-stale" aria-live="polite">
      Activity could not refresh. Last updated {clock.format(new Date(updatedAt))}.{" "}
      <button type="button" className="a-link" onClick={head.refresh}>Retry</button>
    </p>
  ) : null;

  return (
    <>
      <ActivityTimeline
        events={shown?.events ?? null}
        now={now}
        hasMore={hasMore}
        capped={capped}
        loadingOlder={loadingOlder}
        olderFailed={blocker !== null && !retrying}
        onLoadOlder={onLoadOlder}
        notice={stale}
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
