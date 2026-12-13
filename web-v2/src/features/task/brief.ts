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
 * The collapsed brief: the leading source lines that fit in `maxLines` wrapped lines at `perLine`
 * characters. A paragraph that does not fit is cut at a space and ends with an ellipsis, so a word,
 * name or link is never split.
 */
export function briefPreview(text: string, perLine = WRAP, maxLines = FOLD_LINES): string {
  const out: string[] = [];
  let used = 0;
  for (const line of text.split("\n")) {
    const need = Math.max(1, Math.ceil(line.length / perLine));
    if (used + need <= maxLines) {
      out.push(line);
      used += need;
      continue;
    }
    const budget = (maxLines - used) * perLine;
    if (budget > 0) {
      const space = line.lastIndexOf(" ", budget);
      const cut = line.slice(0, space > 0 ? space : budget).trimEnd();
      if (cut !== "") out.push(`${cut}…`);
    }
    break;
  }
  return out.join("\n");
}
