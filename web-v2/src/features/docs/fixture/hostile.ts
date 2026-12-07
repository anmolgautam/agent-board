import { createFixtureSource } from ".";
import type { DocsSource } from "../source";
import type { DocBody, InlineRun } from "../types";
import { diffMarkdown, parseMarkdown } from "./parse";

/**
 * Every hostile input the T93 reviews used (rounds 1 to 5), plus the cases the redesign brief names. Each replaces
 * DOC-5's v3 (`fromMd`) and v4 (`toMd`). `to` gives a block tree the fixture parser cannot produce (it keeps
 * render.py's 32-column and 200-row table limits); its source ranges point into `toMd`.
 */
export interface Hostile {
  name: string;
  fromMd: string;
  toMd: string;
  to?: DocBody;
  /** What the oversized block must become in Read: a card, with its raw pages rebuilding its source. */
  card?: string;
}

export const lines = (n: number, line: (i: number) => string, sep = "\n") => Array.from({ length: n }, (_, i) => line(i)).join(sep);
const code = (n: number, prefix: string): InlineRun[] => Array.from({ length: n }, (_, i) => ({ kind: "code", text: `${prefix}${i}` }));
const wideCells = Array.from({ length: 20_001 }, (_, i) => `c${i}`);
const wideRowMd = `| A |\n| --- |\n| ${wideCells.join(" | ")} |`;
const wideHeaderMd = `| ${wideCells.join(" | ")} |\n| ${wideCells.slice(0, 3).join(" | ")} |`;
const tallTable = { header: Array.from({ length: 10 }, (_, c) => `H${c}`), rows: Array.from({ length: 1500 }, (_, r) => Array.from({ length: 10 }, (_, c) => `r${r}c${c}`)) };
const tallTableMd = `| ${tallTable.header.join(" | ")} |\n${"| --- ".repeat(10)}|\n${tallTable.rows.map((row) => `| ${row.join(" | ")} |`).join("\n")}`;
const table32 = (edit: string) => `${lines(32, (c) => `| H${c} `, "")}|\n${"| --- ".repeat(32)}|\n${lines(200, (r) => `${lines(32, (c) => `| r${r}c${c}${edit} `, "")}|`)}`;

export const HOSTILE: Hostile[] = [
  { name: "70,500 segments", fromMd: lines(1500, (i) => `${i + 1} ${"a ".repeat(23)}`, "\n\n"), toMd: lines(1500, (i) => `${i + 1} ${"a b ".repeat(23)}`, "\n\n") },
  { name: "20,000 source rows", fromMd: "before", toMd: lines(19_999, () => "- x"), card: "p1" },
  {
    name: "20,001-cell row", fromMd: "before", toMd: wideRowMd, card: "p1",
    to: { version: 4, blocks: [{ kind: "table", anchor: "p1", source: { start: 1, end: 3 }, header: ["A"], rows: [wideCells] }] },
  },
  {
    name: "20,001-cell header", fromMd: "before", toMd: wideHeaderMd, card: "p1",
    to: { version: 4, blocks: [{ kind: "table", anchor: "p1", source: { start: 1, end: 2 }, header: wideCells, rows: [wideCells.slice(0, 3)] }] },
  },
  {
    name: "65,000 spans", fromMd: "before", toMd: lines(65_000, (i) => `\`c${i}\``, " "), card: "p1",
    to: { version: 4, blocks: [{ kind: "paragraph", anchor: "p1", source: { start: 1, end: 1 }, runs: code(65_000, "c") }] },
  },
  { name: "20,000 headings", fromMd: "before", toMd: lines(20_000, (i) => `## Heading ${i + 1}`) },
  { name: "2,000 Topic collisions", fromMd: "before", toMd: lines(2000, (n) => `## Topic ${n}\n## Topic ${n}-2\n## Topic ${n}`) },
  { name: "2,000 code-language changes", fromMd: lines(2000, (i) => `\`\`\`python\nx = ${i}\n\`\`\``, "\n\n"), toMd: lines(2000, (i) => `\`\`\`ruby\nx = ${i}\n\`\`\``, "\n\n") },
  { name: "600-item ordered list", fromMd: "before", toMd: lines(600, (i) => `${i + 1}. A${i + 1} **B** C`) },
  { name: "600-item ordered list of rich items", fromMd: "before", toMd: lines(600, (i) => `${i + 1}. ${lines(30, (k) => `\`i${i}k${k}\``, " ")}`), card: "p1" },
  { name: "200x10 table", fromMd: "before", toMd: `${lines(10, (c) => `| H${c} `, "")}|\n${"| --- ".repeat(10)}|\n${lines(200, (r) => `${lines(10, (c) => `| r${r}c${c} `, "")}|`)}` },
  { name: "200x32 table changed in every cell", fromMd: table32(""), toMd: table32(" x") },
  { name: "one list item of 20,000 spans", fromMd: "before", toMd: `- ${lines(20_000, (i) => `\`s${i}\``, " ")}`, card: "p1" },
  {
    name: "1,500x10 table", fromMd: "before", toMd: tallTableMd, card: "p1",
    to: { version: 4, blocks: [{ kind: "table", anchor: "p1", source: { start: 1, end: 1502 }, ...tallTable }] },
  },
  { name: "37,000-byte and 150,000-byte headings", fromMd: "before", toMd: `## ${"h".repeat(37_000)}\n\n## ${"k".repeat(150_000)}`, card: "doc-heading-kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk" },
  { name: "110,000 one-character lines", fromMd: "before", toMd: lines(110_000, () => "x"), card: "p1" },
];

export function hostileSource(fixture: Hostile, base: DocsSource = createFixtureSource()): DocsSource {
  const from = parseMarkdown(3, fixture.fromMd);
  const to = fixture.to ?? parseMarkdown(4, fixture.toMd);
  return {
    ...base,
    body: async (id, v) => (id !== "DOC-5" ? base.body(id, v) : v === 3 ? from : v === 4 ? to : base.body(id, v)),
    raw: async (id, v) => (id !== "DOC-5" ? base.raw(id, v) : v === 3 ? fixture.fromMd : v === 4 ? fixture.toMd : base.raw(id, v)),
    diff: async (id, a, b) => (id === "DOC-5" && a === 3 && b === 4 ? diffMarkdown(a, b, fixture.fromMd, fixture.toMd) : base.diff(id, a, b)),
  };
}
