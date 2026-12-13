// Paging for All tasks: a head page plus the older pages the owner asked for with "Show more".
// Pure state, so the container only keeps `Paging` and the loaded pages.
import type { TaskSummary } from "../../data";

export type PageLike = { items: readonly TaskSummary[]; next_cursor: string | null };

/** `key` names the board, group, search and sort; `more` holds the cursors asked for after the head page. */
export type Paging = { key: string; more: readonly string[] };

/** At most this many pages (1,000 rows) stay in the list; past that the owner narrows the search. */
export const MAX_PAGES = 20;

/** The paging for `key`: the current state when the key is the same, else only the head page. */
export function pagingFor(key: string, state?: Paging): Paging {
  return state !== undefined && state.key === key ? state : { key, more: [] };
}

/** Ask for the page after `cursor`. A cursor is asked once, and never past the page cap. */
export function requestMore(state: Paging, cursor: string | null): Paging {
  if (cursor === null || state.more.includes(cursor) || state.more.length >= MAX_PAGES - 1) return state;
  return { ...state, more: [...state.more, cursor] };
}

/**
 * The rows of the loaded pages in order. A task that moved up after a refresh keeps its first (newest) place.
 * The list stops at the first page that has not loaded, so it never shows a gap.
 */
export function mergeRows<T extends TaskSummary>(pages: readonly ({ items: readonly T[] } | undefined)[]): T[] {
  const seen = new Set<string>();
  const rows: T[] = [];
  for (const page of pages) {
    if (page === undefined) break;
    for (const task of page.items) {
      if (seen.has(task.id)) continue;
      seen.add(task.id);
      rows.push(task);
    }
  }
  return rows;
}

/** More rows exist: every page has loaded, the last one has a cursor and the cap is not reached. */
export function hasMore(pages: readonly (PageLike | undefined)[]): boolean {
  if (pages.length === 0 || pages.length >= MAX_PAGES || pages.includes(undefined)) return false;
  return pages[pages.length - 1]?.next_cursor !== null;
}

/** A count with thousands separators, the same in every locale. */
export const formatCount = (n: number): string => n.toLocaleString("en-GB");

/** "14 of 167", or "14 tasks" while the total is unknown. */
export function footerLabel(shown: number, total: number | null): string {
  if (total === null) return `${formatCount(shown)} ${shown === 1 ? "task" : "tasks"}`;
  return `${formatCount(shown)} of ${formatCount(total)}`;
}
