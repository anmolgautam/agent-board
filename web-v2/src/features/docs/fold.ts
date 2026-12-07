import type { DiffHunk, DiffTag } from "./types";

export interface LineRow {
  kind: "line";
  tag: DiffTag;
  text: string;
  oldNo: number | null;
  newNo: number | null;
}

export interface FoldRow {
  kind: "fold";
  id: number;
  rows: LineRow[];
}

export type DiffRow = LineRow | FoldRow;

/** Smallest unchanged run worth folding. Shorter runs stay visible. */
const MIN_FOLD = 3;

/** Numbers the lines, then folds unchanged runs, keeping `context` lines around each change. */
export function foldDiff(hunks: DiffHunk[], context = 3): { rows: DiffRow[]; added: number; removed: number } {
  const lines: LineRow[] = [];
  let oldNo = 0;
  let newNo = 0;
  for (const hunk of hunks) {
    for (const line of hunk.lines) {
      if (line.tag !== "add") oldNo += 1;
      if (line.tag !== "del") newNo += 1;
      lines.push({ kind: "line", tag: line.tag, text: line.text, oldNo: line.tag === "add" ? null : oldNo, newNo: line.tag === "del" ? null : newNo });
    }
  }
  const near = lines.map((line) => line.tag !== "same");
  const keep = near.map((_, i) => {
    for (let d = -context; d <= context; d += 1) if (near[i + d]) return true;
    return false;
  });
  const rows: DiffRow[] = [];
  let run: LineRow[] = [];
  let foldId = 0;
  const flush = () => {
    if (run.length >= MIN_FOLD) rows.push({ kind: "fold", id: foldId++, rows: run });
    else rows.push(...run);
    run = [];
  };
  lines.forEach((line, i) => {
    if (keep[i]) {
      flush();
      rows.push(line);
    } else run.push(line);
  });
  flush();
  return {
    rows,
    added: lines.filter((line) => line.tag === "add").length,
    removed: lines.filter((line) => line.tag === "del").length,
  };
}
