// Activity over the data layer: the newest page of the board's events, then older pages on the reader's request.
//
// Every read is a cached `useActivity` read keyed by its cursor (one component per page), so the cache owns
// cancellation, retries, live refresh and the 401 path. The API pages with exclusive keyset cursors: the page before
// a cursor never changes, but the newest page, and so every cursor behind it, moves when an event arrives.
//
// One rule drives every read. The reader wants a number of events (50 to start, 50 more per request, never more
// than FEED_CAP). The chain is followed from the current newest page while it has a cursor and covers fewer events
// than that; the list on screen is swapped as soon as the chain covers it. Page sizes do not matter (the API's byte
// budget can shorten any page), a refresh never waits for a page beyond the window, and a single insert or a burst
// of any size leaves no gap and repeats nothing. The cursor and the event cap bound the reads: each page read adds
// at least one new event, or the chain ends there.
import { memo, useCallback, useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { useStoppedAt } from "../../components/stopped-at";
import { useActivity, type EventPage, type PublicEvent, type ReadResult } from "../../data";
import { ActivityTimeline, FEED_CAP } from "./activity-view";
import { mergePages, type ActivityTask } from "./timeline";

const PAGE = 50;
const TICK = 60_000;
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

type PageRead = ReadResult<EventPage>;
type Report = (before: string, read: PageRead | undefined) => void;

/** Stable props isolate this subscription from feed renders. Report each cache update, even two identical errors. */
const OlderPage = memo(function OlderPage({ board, before, report }: { board: string; before: string; report: Report }) {
  const read = useActivity({ board, before, limit: PAGE });
  useEffect(() => report(before, read), [report, before, read]);
  useEffect(() => () => report(before, undefined), [report, before]);
  return null;
});

interface Chain {
  /** The newest page and the older pages that cover the wanted events; null while a link is missing. */
  pages: EventPage[] | null;
  /** Every cursor the chain reads now, including the missing link. */
  cursors: string[];
  /** The missing link, when its read failed. */
  blocker: { cursor: string; read: PageRead } | null;
  /** Another event is buffered or reachable through a fresh cursor. */
  more: boolean;
}

/** Follow the cursors from the newest page until `target` events are covered or the board's history ends. */
function walk(head: EventPage, reports: ReadonlyMap<string, PageRead>, target: number): Chain {
  const pages = [head];
  const cursors = new Set<string>();
  const seen = new Set(head.items.map((item) => item.id));
  let cursor = seen.size > 0 ? head.next_cursor : null;
  while (cursor !== null && seen.size < target) {
    cursors.add(cursor);
    const read = reports.get(cursor);
    if (read?.data === undefined) {
      return { pages: null, cursors: [...cursors], blocker: read?.status === "error" ? { cursor, read } : null, more: true };
    }
    const before = seen.size;
    for (const item of read.data.items) seen.add(item.id);
    pages.push(read.data);
    const next = read.data.next_cursor;
    cursor = seen.size > before && next !== null && !cursors.has(next) ? next : null;
  }
  return { pages, cursors: [...cursors], blocker: null, more: seen.size > target || cursor !== null };
}

/** The last complete list, merged newest first. */
interface Shown {
  pages: readonly EventPage[];
  target: number;
  /** The newest events within the requested window. */
  events: PublicEvent[];
  /** Older events exist beyond the list. */
  more: boolean;
}

const samePages = (a: readonly EventPage[], b: readonly EventPage[]) => a.length === b.length && a.every((page, i) => page === b[i]);

/**
 * The list on screen. It changes only when the chain covers it; it is dropped as soon as the newest page has no data,
 * so a read the cache withdrew (a 403 or 404, a discard, a sign-out) is never shown.
 */
function useShown(head: EventPage | undefined, chain: Chain | null, target: number): Shown | null {
  const held = useRef<Shown | null>(null);
  if (head === undefined) held.current = null;
  else if (chain?.pages) {
    const { pages } = chain;
    if (held.current?.target !== target || held.current.more !== chain.more || !samePages(held.current.pages, pages)) {
      const merged = mergePages(pages.map((page) => page.items));
      held.current = { pages, target, events: merged.slice(0, target), more: chain.more };
    }
  }
  return held.current;
}

/** When the newest page last changed, for the stale line. */
function useUpdatedAt(head: EventPage | undefined): number | null {
  const last = useRef<{ page: EventPage | undefined; at: number | null }>({ page: undefined, at: null });
  if (head !== last.current.page) last.current = { page: head, at: head === undefined ? null : Date.now() };
  return last.current.at;
}

/** Refresh local date labels once a minute. */
function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** The row glyph slot: the five-dot story line for an ordinary task (U4's StoryGlyph, through the shell). */
type Glyph = (task: ActivityTask) => ReactNode;

function Feed({ board, glyph }: { board: string; glyph?: Glyph }): ReactElement {
  const head = useActivity({ board, limit: PAGE });
  const reports = useRef(new Map<string, PageRead>());
  const [, bump] = useState(0);
  // The events the reader wants covered: the first page, then 50 more per request, up to the cap.
  const [target, setTarget] = useState(PAGE);
  const now = useMinuteClock();
  const report = useCallback<Report>((before, read) => {
    if (read === undefined) reports.current.delete(before);
    else reports.current.set(before, read);
    bump((value) => value + 1);
  }, []);

  // A withdrawn newest page clears the list, and a restored one starts again from the first page.
  const withdrawn = head.data === undefined;
  useEffect(() => {
    if (withdrawn) setTarget(PAGE);
  }, [withdrawn]);

  const chain = head.data === undefined ? null : walk(head.data, reports.current, target);
  const shown = useShown(head.data, chain, target);
  const updatedAt = useUpdatedAt(head.data);
  const blocker = chain?.blocker ?? null;
  const [retry, setRetry] = useState<Chain["blocker"]>(null);
  // A retry owns its original failed report until the replacement window arrives, another failure settles,
  // or a new head drops that cursor. The cache can publish loading and error in a single React commit.
  const retrying = retry !== null && chain?.pages === null && chain.cursors.includes(retry.cursor)
    && (blocker === null || blocker.read === retry.read);
  useEffect(() => {
    if (retry !== null && !retrying) setRetry(null);
  }, [retry, retrying]);
  const count = shown?.events.length ?? 0;
  const more = shown?.more ?? false;
  const capped = more && count >= FEED_CAP;
  const hasMore = more && !capped;
  const loadingOlder = retrying || (target > count && more && blocker === null && shown !== null);

  const onLoadOlder = useCallback(() => {
    if (blocker !== null) {
      setRetry(blocker);
      blocker.read.refresh();
    } else if (hasMore && target <= count) setTarget(Math.min(target + PAGE, FEED_CAP));
  }, [blocker, hasMore, target, count]);

  const pages = chain?.cursors.map((cursor) => <OlderPage key={cursor} board={board} before={cursor} report={report} />);

  // No complete list and a failed read (the newest page, or an older page the first window needs): say so.
  const failed = head.status === "error" && head.data === undefined ? head : blocker?.read;
  // The newest page failed behind a list that is still valid: keep it, say how old it is, and offer Retry.
  const stopped = useStoppedAt() !== null;
  const stale = !stopped && shown !== null && head.status === "error" && updatedAt !== null ? (
    <p className="a-stale" aria-live="polite">
      Activity could not refresh. Last updated {clock.format(new Date(updatedAt))}.{" "}
      <button type="button" className="a-link" onClick={head.refresh}>Retry</button>
    </p>
  ) : null;
  const content = (
    <ActivityTimeline
      events={shown?.events ?? null}
      now={now}
      hasMore={hasMore}
      capped={capped}
      loadingOlder={loadingOlder}
      olderFailed={blocker !== null && !retrying}
      onLoadOlder={onLoadOlder}
      onRetryInitial={shown === null ? failed?.refresh : undefined}
      notice={stale}
      leading={glyph}
    />
  );
  // The page reads stay at one place in the tree whatever shows, so a change of view never remounts (and so
  // re-reads) them.
  return <>{content}{pages}</>;
}

/** The board-wide Activity view at `/activity`: task runs, newest first, 50 events a page. */
export function ActivityView({ board, glyph }: { board: string; glyph?: Glyph }): ReactElement {
  return <Feed key={board} board={board} glyph={glyph} />;
}
