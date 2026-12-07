/**
 * The one paginator of the Docs tab: a greedy pack of a flat list of whole items (blocks in Read, comparison rows in
 * Changes, diff rows in Source, line slices in the raw view). A page breaks only between items. An item that does not
 * fit a fresh page is never packed: the caller replaces it with a small card first (`fits`).
 *
 * The page map depends only on the items, which depend only on immutable content and fixed rules, so late comment
 * counts, resizing or opening replies never move an item to another page.
 */

/** What one item mounts: `content` elements, `extra` elements charged with it (outline entry, reserved comment marker) and visible text bytes. */
export interface Costed {
  content: number;
  extra: number;
  bytes: number;
}

export interface PageLimits {
  /** Content elements per page (the body target). */
  content: number;
  /** Content plus outline entries plus reserved markers per page. */
  total: number;
  /** Visible text bytes per page. */
  bytes: number;
}

/** Items `start`..`end` (exclusive); `charge` is content plus extra, the most the page can mount. */
export interface PageSpan {
  start: number;
  end: number;
  charge: number;
  bytes: number;
}

export function fits(item: Costed, limits: PageLimits): boolean {
  return item.content <= limits.content && item.content + item.extra <= limits.total && item.bytes <= limits.bytes;
}

export function paginate(items: readonly Costed[], limits: PageLimits): PageSpan[] {
  const pages: PageSpan[] = [];
  let start = 0;
  let content = 0;
  let charge = 0;
  let bytes = 0;
  items.forEach((item, index) => {
    if (!fits(item, limits)) throw new RangeError(`item ${index} does not fit a page; replace it with a card before packing`);
    if (index > start && (content + item.content > limits.content || charge + item.content + item.extra > limits.total || bytes + item.bytes > limits.bytes)) {
      pages.push({ start, end: index, charge, bytes });
      start = index;
      content = 0;
      charge = 0;
      bytes = 0;
    }
    content += item.content;
    charge += item.content + item.extra;
    bytes += item.bytes;
  });
  pages.push({ start, end: items.length, charge, bytes });
  return pages;
}

/** The page that holds item `index`. */
export function pageOf(pages: readonly PageSpan[], index: number): number {
  let low = 0;
  let high = pages.length - 1;
  while (low < high) {
    const mid = (low + high + 1) >> 1;
    if (pages[mid].start <= index) low = mid;
    else high = mid - 1;
  }
  return low;
}
