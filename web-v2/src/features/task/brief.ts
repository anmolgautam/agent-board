/** A brief folds past this many lines. */
export const FOLD_LINES = 8;
/** A rough wrap width, in characters, for a source line at the reading measure before layout. */
export const WRAP = 80;

/**
 * The brief's length in lines, estimated before it is laid out: each source line counts by how many
 * lines it wraps to at `perLine` characters. The page measures the real count once rendered.
 */
export function briefLines(text: string, perLine = WRAP): { lines: number; fold: boolean } {
  const lines = text.split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / perLine)), 0);
  return { lines, fold: lines > FOLD_LINES };
}

const WORDS = new Intl.Segmenter(undefined, { granularity: "word" });

/**
 * Where a preview may end at or before `end`: never inside a closed code span, never inside a word
 * (a script without spaces breaks between its words), and never inside a link, so a shortened
 * address can never become a link to somewhere else.
 */
function cutPoint(text: string, end: number): number {
  let cut = end;
  for (const span of text.matchAll(/`+[^`]*`+/g)) {
    if (span.index >= cut) break;
    if (span.index + span[0].length > cut) cut = span.index;
  }
  if (!/\S/.test(text.charAt(cut)) || !/\S/.test(text.charAt(cut - 1))) return cut;
  const start = text.slice(0, cut).search(/\S+$/);
  const stop = text.slice(cut).search(/\s|$/) + cut;
  const token = text.slice(start, stop);
  if (token.includes("://")) return start;
  let boundary = start;
  for (const { index } of WORDS.segment(token)) {
    if (start + index > cut) break;
    boundary = start + index;
  }
  return boundary;
}

/** A line that holds only a list, quote or heading marker: it says nothing once its words are cut. */
const BARE_MARKER = /(?:^|\n)[^\S\n]*(?:[-*+>]|\d+[.)]|#{1,6})$/;

/**
 * The text before the cut, with an ellipsis when the cut falls inside a line. An address keeps a
 * space before it. A line left with only its marker is dropped, so the preview ends on the line before.
 */
function previewAt(text: string, end: number): string {
  const cut = cutPoint(text, end);
  const prefix = text.slice(0, cut).trimEnd();
  if (BARE_MARKER.test(prefix)) return prefix.replace(BARE_MARKER, "").trimEnd();
  if (prefix === "" || /^[^\S\n]*(\n|$)/.test(text.slice(cut))) return prefix;
  return `${prefix}${/\S*:\/\/\S*$/.test(prefix) ? " " : ""}…`;
}

/** Source-line fallback for the first render and environments without layout. */
export function briefPreview(text: string, perLine = WRAP, maxLines = FOLD_LINES): string {
  let remaining = maxLines;
  let start = 0;
  for (const line of text.split("\n")) {
    const need = Math.max(1, Math.ceil(line.length / perLine));
    if (need > remaining) return previewAt(text, start + remaining * perLine);
    remaining -= need;
    start += line.length + 1;
  }
  return text;
}

/** Decoration inside the body (a link's arrow marker) is not source text: it is skipped. */
function decoration(node: Text, body: HTMLElement): boolean {
  const hidden = node.parentElement?.closest("[aria-hidden='true']");
  return hidden != null && hidden !== body && body.contains(hidden);
}

/** Find the last complete word on line eight using the laid-out body, including inline links. */
export function measuredBriefPreview(body: HTMLElement, source: string, lineHeight: number): string | undefined {
  const range = document.createRange();
  const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const bottom = body.getBoundingClientRect().top + FOLD_LINES * lineHeight;
  let offset = 0;
  for (let node = nodes.nextNode() as Text | null; node; node = nodes.nextNode() as Text | null) {
    if (decoration(node, body)) continue;
    const start = source.indexOf(node.data, offset);
    if (start < 0) return undefined;
    offset = start + node.length;
    range.setStart(node, 0);
    range.setEnd(node, node.length);
    if (range.getBoundingClientRect().bottom <= bottom) continue;
    // An anchor crossing the boundary is omitted as a unit.
    if (node.parentElement?.closest("a")) return previewAt(source, start);
    let low = 0;
    let high = node.length;
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      range.setEnd(node, middle);
      if (range.getBoundingClientRect().bottom <= bottom) low = middle;
      else high = middle - 1;
    }
    return previewAt(source, start + low);
  }
  return undefined;
}
