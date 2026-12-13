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

/** Avoid turning a partial board reference into a new task link when the prefix is rendered. */
function safePrefix(text: string, end: number): string {
  let prefix = text.slice(0, end);
  if (/[\w-]/.test(text.charAt(end))) prefix = prefix.replace(/(?<![\w/@-])T\d+$/, "");
  // BoardText treats a closed code span as literal. Keep it intact across the cut.
  for (const span of text.matchAll(/`+[^`]*`+/g)) {
    if (span.index >= end) break;
    if (span.index + span[0].length > end) return text.slice(0, span.index).trimEnd();
  }
  return prefix.trimEnd();
}

/** Source-line fallback for the first render and environments without layout. */
export function briefPreview(text: string, perLine = WRAP, maxLines = FOLD_LINES): string {
  let remaining = maxLines;
  let start = 0;
  for (const line of text.split("\n")) {
    const need = Math.max(1, Math.ceil(line.length / perLine));
    if (need > remaining) {
      const budget = remaining * perLine;
      const space = line.lastIndexOf(" ", budget);
      const prefix = safePrefix(text, start + (space > 0 ? space : budget));
      return budget > 0 && prefix ? `${prefix}…` : prefix;
    }
    remaining -= need;
    start += line.length + 1;
  }
  return text;
}

/** Find the last complete character on line eight using the laid-out body, including inline links. */
export function measuredBriefPreview(body: HTMLElement, source: string, lineHeight: number): string | undefined {
  const range = document.createRange();
  const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const bottom = body.getBoundingClientRect().top + FOLD_LINES * lineHeight;
  let offset = 0;
  for (let node = nodes.nextNode() as Text | null; node; node = nodes.nextNode() as Text | null) {
    const start = source.indexOf(node.data, offset);
    if (start < 0) return undefined;
    offset = start + node.length;
    range.setStart(node, 0);
    range.setEnd(node, node.length);
    if (range.getBoundingClientRect().bottom <= bottom) continue;
    // An anchor crossing the boundary is omitted as a unit.
    if (node.parentElement?.closest("a")) return safePrefix(source, start);
    let low = 0;
    let high = node.length;
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      range.setEnd(node, middle);
      if (range.getBoundingClientRect().bottom <= bottom) low = middle;
      else high = middle - 1;
    }
    return safePrefix(source, start + low);
  }
  return undefined;
}
