/**
 * Mount limits of the Docs tab, in DOM elements and visible text bytes. The text cap covers one page and its outline;
 * the side collections are bounded by their page sizes and the field caps below. `ceiling.test.tsx` counts real elements
 * against all four element limits on every page of every hostile fixture, and the text limit on every page.
 */

/** Content elements one page of Read, Changes, Source or raw Markdown may mount. */
export const BODY_TARGET = 8_000;
/** Content plus the page's outline entries plus a reserved comment marker for every block. */
export const BODY_MAX = 14_000;
/** Everything else in the tab: doc list, header, pickers, pager, outline frame, comments. */
export const CHROME_MAX = 2_000;
export const TAB_MAX = 16_000;
/**
 * Visible text per page, in UTF-8 bytes. A huge single line can pass any element count, so text has its own cap.
 * Measured at 390 px in Chromium at 4x CPU throttling (see the D3 report): 64 KiB lays out and reaches the next
 * frame in about 22 ms as prose and 46 ms as short raw rows, under the 50 ms long-task line; 96 KiB of raw rows
 * takes 66 ms. A page at both this and the element target (2,666 short raw rows) takes about 99 ms.
 */
export const PAGE_TEXT_BYTES = 64 * 1024;
/** A source line longer than this shows as an excerpt with a link to the full line in the raw view. */
export const LINE_EXCERPT_BYTES = 2_000;
/** The raw view cuts a longer line into slices of at most this many bytes, never inside a character. */
export const RAW_SLICE_BYTES = 4_000;
/** Characters of a heading shown in the outline. The page's text cap charges the label too (`cost.ts`). */
export const OUTLINE_LABEL = 120;

/** Collection pages. */
export const DOCS_PAGE = 40;
export const VERSIONS_PAGE = 25;
/** Threads mounted at once: open and resolved sections share this, a section by anchor uses all of it. */
export const THREADS_MOUNTED = 20;
export const THREADS_PAGE = THREADS_MOUNTED / 2;
export const REPLIES_PAGE = 20;

/** Text field caps for collection rows (characters). D2 bounds them on write as well. */
export const FIELD = { title: 200, author: 64, reason: 300, quote: 300, comment: 4_000, space: 64 } as const;

/** Clips a field to `max` characters, never inside a surrogate pair, marking the cut. */
export function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  let end = max - 1;
  const code = text.charCodeAt(end - 1);
  if (code >= 0xd800 && code <= 0xdbff) end -= 1;
  return `${text.slice(0, end)}…`;
}

/** UTF-8 length of a string without allocating. */
export function utf8Bytes(text: string): number {
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      bytes += 4;
      i += 1;
    } else bytes += 3;
  }
  return bytes;
}
