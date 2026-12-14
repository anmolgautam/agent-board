// Paging for All tasks: a head page plus the older pages the owner asked for with "Show more".
//
// The read pages with keyset cursors, so when the head page refreshes every cursor behind it can move.
// The state therefore keeps no cursors: it keeps how deep the owner has read (`depth`) and whether they
// read to the end (`end`). Each refresh re-follows the chain from the current head, one page's
// `next_cursor` to the next, so a cursor from an older chain is never reused and no task is skipped.
// Reads for those cursors live in the container's cache; these functions only decide which ones it needs.
import type { TaskPage, TaskSort, TaskSummary } from "../../data";
import { GROUPS, PAGE_SIZE } from "./query";

export type PageLike = { items: readonly TaskSummary[]; next_cursor: string | null };

/** `key` names the board, group, search and sort. `depth` is the pages asked for; `end` means the owner read to the end. */
export type Paging = { key: string; depth: number; end: boolean };

/** The pages of the current chain from the head, the cursors it reads, and the first cursor without a read. */
export type Chain<P extends PageLike = PageLike> = { pages: P[]; cursors: string[]; need: string | null; complete: boolean };

/** At most this many pages (1,000 rows) stay in the list; past that the owner narrows the search. */
export const MAX_PAGES = 20;

/** The paging for `key`: the current state when the key is the same, else only the head page. */
export function pagingFor(key: string, state?: Paging): Paging {
  return state !== undefined && state.key === key ? state : { key, depth: 1, end: false };
}

/** Ask for one more page, never past the page cap. */
export function requestMore(state: Paging): Paging {
  return state.depth >= MAX_PAGES ? state : { ...state, depth: state.depth + 1 };
}

/**
 * Follow the chain from `head`: each page's `next_cursor` names the next read. It stops at the depth asked
 * for (or, once the owner has read to the end, at the end, so new tasks above never push a loaded one out),
 * at the page cap, or at the first cursor whose read is not in `pageFor` yet (`need`).
 */
export function followChain<P extends PageLike>(head: P | undefined, paging: Paging, pageFor: (cursor: string) => P | undefined): Chain<P> {
  if (head === undefined) return { pages: [], cursors: [], need: null, complete: false };
  const pages: P[] = [head];
  const cursors: string[] = [];
  for (let last = head; pages.length < MAX_PAGES && (paging.end || pages.length < paging.depth); ) {
    const cursor = last.next_cursor;
    if (cursor === null) break;
    cursors.push(cursor);
    const next = pageFor(cursor);
    if (next === undefined) return { pages, cursors, need: cursor, complete: false };
    pages.push(next);
    last = next;
  }
  return { pages, cursors, need: null, complete: true };
}

/**
 * After a complete chain: keep the depth reached, and note whether the owner read the list to its end. Only a list
 * the owner expanded with Show more counts: a head page that happened to hold everything (or nothing) stays one page.
 */
export function settle(paging: Paging, chain: Chain): Paging {
  if (!chain.complete) return paging;
  const depth = Math.max(paging.depth, chain.pages.length);
  const end = depth > 1 && chain.pages[chain.pages.length - 1]?.next_cursor === null;
  return depth === paging.depth && end === paging.end ? paging : { ...paging, depth, end };
}

/** A head reread confirms the same membership only when order and all group counts agree. */
export function sameHeadMembership(left: TaskPage, right: TaskPage): boolean {
  const earlier: Readonly<Record<string, number>> | null | undefined = left.group_counts;
  const later: Readonly<Record<string, number>> | null | undefined = right.group_counts;
  return left.items.length === right.items.length
    && left.items.every((row, index) => row.id === right.items[index]?.id)
    && ["all", "open", "closed", "open_discussions", ...GROUPS].every((group) => earlier?.[group] === later?.[group]);
}

/** When a page's data arrived (a counter shared with the head), and whether it lost a task the rest of the chain lacks. */
export type PageAnswer = { seq: number; dropped: boolean };

/** What to do with a whole chain: show it, read the head again, re-read the older pages behind the head. */
export type Verdict = { show: boolean; askHead: boolean; refollow: boolean };

/**
 * Judge a whole chain. The pages are separate reads, so they can disagree:
 * - a page that answered after the head and dropped a task the chain does not show may have lost a task that moved
 *   above it while the head still shows the old order: the head is read again;
 * - pages that answered before the head are re-read behind its current cursor;
 * - a list read to its end must add up to the head's group total; if pages newer than the head do not, the head
 *   is read again, and if older ones do not, they are re-read.
 * Only a passing check settles the list. The caller may overlay a queued head on a provisional result.
 */
export function judgeChain(headSeq: number, pages: readonly PageAnswer[], rows: number, total: number | null, readToEnd: boolean): Verdict {
  const newer = pages.filter((page) => page.seq > headSeq);
  const mismatch = readToEnd && total !== null && rows !== total;
  const askHead = newer.some((page) => page.dropped) || (mismatch && (pages.length === 0 || newer.length > 0));
  return { show: !askHead && !mismatch, askHead, refollow: newer.length < pages.length };
}

/** What the footer offers: Show more, the cap note, or a page on its way. */
export function chainState(chain: Chain): { hasMore: boolean; capped: boolean; loadingMore: boolean } {
  const last = chain.pages[chain.pages.length - 1];
  if (!chain.complete) return { hasMore: last !== undefined, capped: false, loadingMore: last !== undefined };
  const open = last !== undefined && last.next_cursor !== null;
  const atCap = chain.pages.length >= MAX_PAGES;
  return { hasMore: open && !atCap, capped: open && atCap, loadingMore: false };
}

/** The rows of a chain in order. A task that moved up after a refresh keeps its first (newest) place. */
export function mergeRows<T extends TaskSummary>(pages: readonly { items: readonly T[] }[]): T[] {
  const seen = new Set<string>();
  const rows: T[] = [];
  for (const page of pages) {
    for (const task of page.items) {
      if (seen.has(task.id)) continue;
      seen.add(task.id);
      rows.push(task);
    }
  }
  return rows;
}

/** The catalog compares timestamps to microsecond precision, then numeric task IDs. */
function compareUpdated(left: string | null, right: string | null): number {
  if (left === right) return 0;
  if (left === null) return -1;
  if (right === null) return 1;
  const millis = Date.parse(left) - Date.parse(right);
  if (millis !== 0) return millis;
  const fraction = (date: string) => Number(`0.${date.match(/\.(\d+)/)?.[1] ?? "0"}`);
  return fraction(left) - fraction(right);
}

/** Newest first, with numeric task IDs breaking timestamp ties. */
export function compareTaskOrder(left: TaskSummary, right: TaskSummary, sort: "id" | "updated"): number {
  if (sort === "updated") {
    const order = compareUpdated(right.latest_event_at, left.latest_event_at);
    if (order !== 0) return order;
  }
  // T-numbers are canonical decimal IDs and can exceed Number.MAX_SAFE_INTEGER.
  return right.id.length - left.id.length || (left.id > right.id ? -1 : left.id < right.id ? 1 : 0);
}

/** Keep the accepted tail below the head's boundary. Remember proven departures only
 * among those accepted rows, until a head shows the task again or a whole pass replaces them. */
export function overlayHead(
  head: PageLike, accepted: readonly TaskSummary[], sort: TaskSort, total: number | null,
  previousDepartures?: ReadonlySet<string>,
): { rows: TaskSummary[]; departed: Set<string> } {
  const headIds = new Set(head.items.map(row => row.id));
  const boundary = head.items.at(-1);
  let createdStart = 0;
  if (sort === "created") {
    // Creation time is immutable but absent from TaskSummary. A common ID proves relative order.
    createdStart = accepted.length;
    while (createdStart > 0 && !headIds.has(accepted[createdStart - 1]!.id)) createdStart--;
  }
  const departed = new Set<string>();
  const tail = accepted.filter((row, index) => {
    if (headIds.has(row.id)) return false;
    const covered = sort === "created" ? index < createdStart : boundary && compareTaskOrder(row, boundary, sort) <= 0;
    if (head.next_cursor !== null && !covered && !previousDepartures?.has(row.id)) return true;
    departed.add(row.id);
    return false;
  });
  const rows = mergeRows([head, { items: tail }]).slice(0, Math.min(total ?? Infinity, MAX_PAGES * PAGE_SIZE));
  return { rows, departed };
}

/** A count with thousands separators, the same in every locale. */
export const formatCount = (n: number): string => n.toLocaleString("en-GB");

/** "14 of 167", or "14 tasks" while the total is unknown. */
export function footerLabel(shown: number, total: number | null): string {
  if (total === null) return `${formatCount(shown)} ${shown === 1 ? "task" : "tasks"}`;
  return `${formatCount(shown)} of ${formatCount(total)}`;
}
