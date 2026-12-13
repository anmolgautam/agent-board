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

/**
 * The lines `root`'s text renders to: its text line boxes grouped by height on the page, so block
 * margins and padding never count as lines. Zero when there is no layout (no line boxes).
 */
export function renderedLines(root: HTMLElement): number {
  const rects: DOMRect[] = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) if (rect.width > 0 && rect.height > 0) rects.push(rect);
  }
  rects.sort((a, b) => a.top - b.top);
  let lines = 0;
  let bottom = Number.NEGATIVE_INFINITY;
  for (const rect of rects) {
    // A box whose middle sits below the current line starts a new one; taller inline boxes (code
    // with padding) on the same line do not.
    if ((rect.top + rect.bottom) / 2 > bottom) {
      lines += 1;
      bottom = rect.bottom;
    } else bottom = Math.max(bottom, rect.bottom);
  }
  return lines;
}
