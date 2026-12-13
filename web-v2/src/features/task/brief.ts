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
