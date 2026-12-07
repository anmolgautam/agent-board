import { BODY_MAX, BODY_TARGET, clip, OUTLINE_LABEL, PAGE_TEXT_BYTES, utf8Bytes } from "./limits";
import { fits, type Costed, type PageLimits } from "./paginate";
import type { Block, InlineRun } from "./types";

/**
 * The one table of what each rendered piece mounts, in DOM elements. `cost-table.test.tsx` renders one piece of each
 * kind and checks the measured count equals the table. Every renderer prices its items here, and pages are packed
 * from these prices (`paginate.ts`).
 */
export const COST = {
  /** Read: div.docs-block > div.docs-block-main. */
  readFrame: 2,
  /** Read: button.docs-marker > svg > path. Reserved for every block, mounted only when it has comments. */
  marker: 3,
  /** Outline entry for a heading: li > a. */
  outlineEntry: 2,
  heading: 1,
  paragraph: 1,
  list: 1,
  listItem: 1,
  /** code, strong, em, or the a/span of a board id. A text run mounts no element (adjacent text runs merge). */
  run: 1,
  /** figure > pre > code. */
  code: 3,
  codeCaption: 1,
  /** div.docs-table-wrap > table > thead > tr, and tbody. */
  table: 5,
  headerCell: 1,
  row: 1,
  cell: 1,
  /** A block too large for a page: div.docs-card > p, p, plus its links. */
  card: 3,
  cardLink: 1,
  /** A collapsed run of unchanged lines: div > button. */
  fold: 2,
  /** Source: div.docs-line > two numbers, the mark span and its marker, code. */
  sourceLine: 6,
  sourceLineLabel: 1,
  /** A source line shown as an excerpt: its label and the link to the full line. */
  excerpt: 2,
  /** Raw Markdown: div.docs-raw-line > span.docs-no, code. */
  rawLine: 3,
  /** The "continued" label on the second and later slices of one long line. */
  rawContinued: 1,
} as const;

/** Upper bound of a card's own text in bytes (its labels and numbers). */
export const CARD_BYTES = 200;

export const PAGE: PageLimits = { content: BODY_TARGET, total: BODY_MAX, bytes: PAGE_TEXT_BYTES };

const runElements = (run: InlineRun) => (run.kind === "text" ? 0 : COST.run);
const runBytes = (run: InlineRun) => utf8Bytes(run.kind === "id" ? run.id : run.text);
const sum = <T>(items: readonly T[], of: (item: T) => number) => items.reduce((n, item) => n + of(item), 0);
const outlined = (block: Block) => block.kind === "heading" && block.level > 1;

/**
 * A heading's outline entry, in elements and in the bytes of its label. The label is the heading text clipped to
 * `OUTLINE_LABEL` characters (`outlineLabel`), so a huge heading costs at most that much twice: once in the page,
 * once in the outline.
 */
function outlineCost(block: Block): { elements: number; bytes: number } {
  if (block.kind !== "heading" || !outlined(block)) return { elements: 0, bytes: 0 };
  return { elements: COST.outlineEntry, bytes: utf8Bytes(outlineLabel(block.text)) };
}

/** The outline's label for a heading: its text, clipped to a fixed length. */
export function outlineLabel(text: string): string {
  return clip(text, OUTLINE_LABEL);
}

/** A block's own markup and text, without any frame. */
export function blockContent(block: Block): { elements: number; bytes: number } {
  switch (block.kind) {
    case "heading":
      return { elements: COST.heading, bytes: utf8Bytes(block.text) };
    case "paragraph":
      return { elements: COST.paragraph + sum(block.runs, runElements), bytes: sum(block.runs, runBytes) };
    case "list":
      return {
        elements: COST.list + sum(block.items, (item) => COST.listItem + sum(item, runElements)),
        bytes: sum(block.items, (item) => sum(item, runBytes)),
      };
    case "code":
      return { elements: COST.code + (block.lang === "" ? 0 : COST.codeCaption), bytes: utf8Bytes(block.text) + utf8Bytes(block.lang) };
    case "table":
      return {
        elements: COST.table + block.header.length * COST.headerCell + sum(block.rows, (row) => COST.row + row.length * COST.cell),
        bytes: sum(block.header, utf8Bytes) + sum(block.rows, (row) => sum(row, utf8Bytes)),
      };
  }
}

/** Reserved text of a comment marker in bytes: its count (below 10^8). */
const MARKER_BYTES = 8;

/** A Read block, whole: frame, content, the reserved marker and its outline entry with its label. */
export function readCost(block: Block): Costed {
  const own = blockContent(block);
  const outline = outlineCost(block);
  return { content: COST.readFrame + own.elements, extra: COST.marker + outline.elements, bytes: own.bytes + MARKER_BYTES + outline.bytes };
}

/** The same block as a card (one link: its Markdown source). Keeps the anchor, the marker and the outline entry. */
export function readCardCost(block: Block): Costed {
  const outline = outlineCost(block);
  return { content: COST.readFrame + COST.card + COST.cardLink, extra: COST.marker + outline.elements, bytes: CARD_BYTES + MARKER_BYTES + outline.bytes };
}

/** Read item: the block whole when it fits a fresh page, otherwise its card. */
export function readItem(block: Block): { cost: Costed; card: boolean } {
  const whole = readCost(block);
  return fits(whole, PAGE) ? { cost: whole, card: false } : { cost: readCardCost(block), card: true };
}

export const FOLD_COST: Costed = { content: COST.fold, extra: 0, bytes: 64 };
