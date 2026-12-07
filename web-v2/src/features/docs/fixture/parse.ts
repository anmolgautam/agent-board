import type { Block, DiffHunk, DiffLine, DocBody, DocDiff, InlineRun } from "../types";

/** Fixture-side stand-in for the server's Markdown parser (render.py document mode). The UI never calls it. */

/** Ids the fixture board knows. D2 emits id runs only for ids visible to the viewer; anything else stays plain text. */
export const KNOWN_IDS: ReadonlySet<string> = new Set(["T63", "T91", "T93", "Q-41", "Q-51", "D-7", "DOC-2", "DOC-3", "DOC-4", "DOC-5"]);

const INLINE = /`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*|\b(T\d+|Q-\d+|D-\d+|DOC-\d+)\b/g;

export function parseInline(source: string): InlineRun[] {
  const runs: InlineRun[] = [];
  let last = 0;
  for (const match of source.matchAll(INLINE)) {
    const index = match.index ?? 0;
    if (index > last) runs.push({ kind: "text", text: source.slice(last, index) });
    if (match[1] !== undefined) runs.push({ kind: "code", text: match[1] });
    else if (match[2] !== undefined) runs.push({ kind: "bold", text: match[2] });
    else if (match[3] !== undefined) runs.push({ kind: "italic", text: match[3] });
    else if (KNOWN_IDS.has(match[4])) runs.push({ kind: "id", id: match[4] });
    else runs.push({ kind: "text", text: match[4] });
    last = index + match[0].length;
  }
  if (last < source.length) runs.push({ kind: "text", text: source.slice(last) });
  return runs;
}

/**
 * Port of render.py `_DocAnchors`: heading anchors are reserved across the whole revision, so `Topic`, `Topic-2`,
 * `Topic` (in any order) never collide. JS has no casefold; `ß` is the one fold that changes ASCII output here.
 */
export class DocAnchors {
  private readonly used = new Set<string>();
  private readonly next = new Map<string, number>();

  reserve(title: string): string {
    const folded = title.toLowerCase().replaceAll("ß", "ss").normalize("NFKD").replace(/[^\x00-\x7f]/g, "");
    const slug = folded.replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64).replace(/-+$/, "");
    const base = `doc-heading-${slug || "section"}`;
    let anchor = base;
    if (this.used.has(anchor)) {
      let number = this.next.get(base) ?? 2;
      while (this.used.has(`${base}-${number}`)) number += 1;
      this.next.set(base, number + 1);
      anchor = `${base}-${number}`;
    }
    this.used.add(anchor);
    return anchor;
  }
}

/** Column and body-row limits of render.py's document tables. */
const TABLE_COLUMNS = 32;
const TABLE_ROWS = 200;
const DELIMITER_CELL = /^:?-+:?$/;

/** Port of render.py `_table_cells`: splits on unescaped pipes; null when there is no pipe (if required) or too many cells. */
function tableCells(raw: string, requirePipe = true): string[] | null {
  const line = raw.trim();
  const fields: string[] = [];
  let start = 0;
  let escaped = false;
  let hasPipe = false;
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index];
    if (character === "|" && !escaped) {
      hasPipe = true;
      if (index > 0) fields.push(line.slice(start, index).trim().replaceAll("\\|", "|"));
      start = index + 1;
      if (fields.length > TABLE_COLUMNS) return null;
    }
    escaped = character === "\\" && !escaped;
  }
  if (!hasPipe && requirePipe) return null;
  if (start < line.length) fields.push(line.slice(start).trim().replaceAll("\\|", "|"));
  return fields.length > 0 && fields.length <= TABLE_COLUMNS ? fields : null;
}

/** render.py `_doc_block_start`: a heading, fence, list item or quote (`>`) ends a paragraph or table. */
const HEADING = /^(#{1,6})[ \t]+([^\n]*)$/;
const FENCE = /^[ \t]*```/;
const FENCE_CLOSE = /^[ \t]*```[ \t]*$/;
const DOC_CONTROLS = /[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b\u200e-\u200f\u202a-\u202e\u2060\u2066-\u2069\ud800-\udfff\ufeff]/gu;
const OTHER_BLOCK_START = /^(- |\d+\. |>)/;
const isBlockStart = (line: string) => line.trim() === "" || HEADING.test(line) || FENCE.test(line) || OTHER_BLOCK_START.test(line);

/**
 * Port of render.py `_doc_table`: a table needs a header row with a pipe and, on the next line, a delimiter row of
 * `:?-+:?` cells exactly as wide as the header. Otherwise null, and the lines stay ordinary paragraph text.
 * Body rows are padded or trimmed to the header width and end at a block start or a line with no pipe.
 */
function parseTable(lines: string[], index: number): { header: string[]; rows: string[][]; next: number } | null {
  if (index + 1 >= lines.length || !lines[index + 1].includes("-")) return null;
  const header = tableCells(lines[index]);
  const delimiter = tableCells(lines[index + 1], false);
  if (header === null || delimiter === null || header.length !== delimiter.length || !delimiter.every((cell) => DELIMITER_CELL.test(cell))) return null;
  const rows: string[][] = [];
  let next = index + 2;
  while (next < lines.length && rows.length < TABLE_ROWS && !isBlockStart(lines[next])) {
    const row = tableCells(lines[next]);
    if (row === null) break;
    rows.push(header.map((_, i) => row[i] ?? ""));
    next += 1;
  }
  return { header, rows, next };
}

/** Gives the parser render.py's logical lines and the raw view's LF-based line numbers. */
function markdownLines(markdown: string): { lines: string[]; rawLine: number[] } {
  const lines: string[] = [];
  const rawLine: number[] = [];
  const physicalLines = markdown.replace(/^\ufeff/, "").replaceAll("\r\n", "\n").split("\n");
  physicalLines.forEach((physical, i) => {
    for (const logical of physical.split("\r")) {
      lines.push(logical.replace(DOC_CONTROLS, "\ufffd"));
      rawLine.push(i + 1);
    }
  });
  return { lines, rawLine };
}

export function parseMarkdown(version: number, markdown: string): DocBody {
  const { lines, rawLine } = markdownLines(markdown);
  const blocks: Block[] = [];
  const anchors = new DocAnchors();
  let counter = 0;
  const nextAnchor = () => `p${++counter}`;
  /** The stored LF-based range containing these parsed lines (1-based, inclusive). */
  const range = (from: number, to: number) => ({ start: rawLine[from], end: rawLine[to - 1] });
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const start = i;
    if (line.trim() === "") {
      i += 1;
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading !== null) {
      i += 1;
      const text = heading[2].trim();
      const level = heading[1].length as 1 | 2 | 3 | 4 | 5 | 6;
      blocks.push({ kind: "heading", level, text, anchor: anchors.reserve(text), source: range(start, i) });
    } else if (FENCE.test(line)) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE_CLOSE.test(lines[i])) body.push(lines[i++]);
      i = Math.min(i + 1, lines.length);
      blocks.push({ kind: "code", anchor: nextAnchor(), source: range(start, i), lang: line.trimStart().slice(3).trim(), text: body.join("\n") });
    } else if (/^(- |\d+\. )/.test(line)) {
      // A list ends where the marker style changes (CommonMark), so a bullet-to-numbered edit stays visible.
      const ordered = /^\d+\. /.test(line);
      const items: InlineRun[][] = [];
      while (i < lines.length && /^(- |\d+\. )/.test(lines[i]) && /^\d+\. /.test(lines[i]) === ordered) items.push(parseInline(lines[i++].replace(/^(- |\d+\. )/, "")));
      blocks.push({ kind: "list", anchor: nextAnchor(), source: range(start, i), ordered, items });
    } else if (line.startsWith(">")) {
      // DocBody has no quote block: a quote stays its own paragraph, text kept as written.
      const quote: string[] = [];
      while (i < lines.length && lines[i].startsWith(">")) quote.push(lines[i++]);
      blocks.push({ kind: "paragraph", anchor: nextAnchor(), source: range(start, i), runs: parseInline(quote.join(" ")) });
    } else {
      const table = parseTable(lines, i);
      if (table !== null) {
        i = table.next;
        blocks.push({ kind: "table", anchor: nextAnchor(), source: range(start, i), header: table.header, rows: table.rows });
        continue;
      }
      // A table cannot interrupt a paragraph (render.py), so pipe lines here are ordinary text.
      const text: string[] = [lines[i++]];
      while (i < lines.length && !isBlockStart(lines[i])) text.push(lines[i++]);
      blocks.push({ kind: "paragraph", anchor: nextAnchor(), source: range(start, i), runs: parseInline(text.join(" ")) });
    }
  }
  return { version, blocks };
}

export const DIFF_LINE_CAP = 20_000;
/** Product of the two line counts above which the LCS table is refused. */
export const DIFF_PAIR_CAP = 4_000_000;

export function diffMarkdown(from: number, to: number, a: string, b: string): DocDiff {
  const x = a.split("\n");
  const y = b.split("\n");
  if (x.length > DIFF_LINE_CAP || y.length > DIFF_LINE_CAP || x.length * y.length > DIFF_PAIR_CAP) {
    return { from, to, too_large: true, hunks: [] };
  }
  const table: number[][] = Array.from({ length: x.length + 1 }, () => new Array<number>(y.length + 1).fill(0));
  for (let r = x.length - 1; r >= 0; r -= 1) {
    for (let c = y.length - 1; c >= 0; c -= 1) {
      table[r][c] = x[r] === y[c] ? table[r + 1][c + 1] + 1 : Math.max(table[r + 1][c], table[r][c + 1]);
    }
  }
  const lines: DiffLine[] = [];
  let r = 0;
  let c = 0;
  while (r < x.length && c < y.length) {
    if (x[r] === y[c]) {
      lines.push({ tag: "same", text: x[r] });
      r += 1;
      c += 1;
    } else if (table[r + 1][c] >= table[r][c + 1]) lines.push({ tag: "del", text: x[r++] });
    else lines.push({ tag: "add", text: y[c++] });
  }
  while (r < x.length) lines.push({ tag: "del", text: x[r++] });
  while (c < y.length) lines.push({ tag: "add", text: y[c++] });
  const hunk: DiffHunk = { lines };
  return { from, to, too_large: false, hunks: [hunk] };
}
