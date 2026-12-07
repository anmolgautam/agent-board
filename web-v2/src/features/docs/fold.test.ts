import { expect, it } from "vitest";
import { foldDiff } from "./fold";
import type { DiffLine } from "./types";

const same = (n: number): DiffLine[] => Array.from({ length: n }, (_, i) => ({ tag: "same", text: `s${i}` }));
const add = (text: string): DiffLine => ({ tag: "add", text });
const del = (text: string): DiffLine => ({ tag: "del", text });

it("folds long unchanged runs and keeps context around changes", () => {
  const { rows, added, removed } = foldDiff([{ lines: [...same(10), del("old"), add("new"), ...same(10)] }], 2);
  expect(added).toBe(1);
  expect(removed).toBe(1);
  const kinds = rows.map((row) => row.kind);
  expect(kinds).toEqual(["fold", "line", "line", "line", "line", "line", "line", "fold"]);
  const first = rows[0];
  expect(first.kind === "fold" && first.rows.length).toBe(8);
});

it("keeps short unchanged runs inline", () => {
  const { rows } = foldDiff([{ lines: [del("a"), ...same(4), add("b")] }], 2);
  expect(rows.every((row) => row.kind === "line")).toBe(true);
});

it("numbers old and new lines independently", () => {
  const { rows } = foldDiff([{ lines: [del("a"), add("b"), add("c"), ...same(1)] }], 2);
  const lines = rows.flatMap((row) => (row.kind === "line" ? [row] : []));
  expect(lines.map((l) => [l.oldNo, l.newNo])).toEqual([[1, null], [null, 1], [null, 2], [2, 3]]);
});

it("returns no rows for an empty diff", () => {
  expect(foldDiff([], 2).rows).toEqual([]);
});

it("keeps both raw line coordinates continuous across ordered hunks", () => {
  const { rows } = foldDiff([
    { lines: [...same(2), del("removed")] },
    { lines: [add("replacement"), add("added"), ...same(1)] },
  ]);
  const coordinates = rows.flatMap((row) => row.kind === "line" ? [[row.oldNo, row.newNo]] : []);
  expect(coordinates).toEqual([[1, 1], [2, 2], [3, null], [null, 3], [null, 4], [4, 5]]);
});
