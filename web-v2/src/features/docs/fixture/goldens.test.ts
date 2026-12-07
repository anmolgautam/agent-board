import { expect, it } from "vitest";
import { docsHref, parseDocsLocation } from "../route";
import goldens from "./render-goldens.json";
import { parseMarkdown } from "./parse";

/**
 * Headings the server publishes (render.py `render_doc`, captured by `render-goldens.py`) must be the fixture's
 * headings too: same levels, same anchors, on BOM, CRLF, tabs, six levels, fences and truncation collisions.
 */
it.each(goldens.cases.map((c) => [c.name, c] as const))("%s: same headings as render.py", (_name, c) => {
  const headings = parseMarkdown(1, c.markdown).blocks.flatMap((b) => (b.kind === "heading" ? [{ level: b.level, anchor: b.anchor }] : []));
  expect(headings).toEqual(c.headings);
});

it("keeps CRLF line coordinates and heading text without the carriage return", () => {
  const body = parseMarkdown(1, "﻿## One\r\ntext\r\n\r\n### Two\r\n");
  expect(body.blocks.map((b) => [b.kind, b.source.start, b.source.end])).toEqual([["heading", 1, 1], ["paragraph", 2, 2], ["heading", 4, 4]]);
  expect(body.blocks.flatMap((b) => (b.kind === "heading" ? [b.text] : []))).toEqual(["One", "Two"]);
  const para = body.blocks[1];
  expect(para.kind === "paragraph" ? para.runs.map((r) => ("text" in r ? r.text : "")).join("") : null).toBe("text");
});

it("maps render.py headings separated by bare carriage returns to the same raw source line", () => {
  const body = parseMarkdown(1, "## One\r### Two\n## Three");
  expect(body.blocks.map((block) => [block.anchor, block.source])).toEqual([
    ["doc-heading-one", { start: 1, end: 1 }],
    ["doc-heading-two", { start: 1, end: 1 }],
    ["doc-heading-three", { start: 2, end: 2 }],
  ]);
});

it.each(goldens.cases.map((c) => [c.name, c] as const))("%s preserves server anchors and raw ranges through navigation", (_name, c) => {
  const anchors = new Set<string>();
  const rawLines = c.markdown.split("\n");
  let previousEnd = 1;
  for (const block of c.blocks) {
    expect(anchors.has(block.anchor)).toBe(false);
    anchors.add(block.anchor);
    expect(block.source.start).toBeGreaterThanOrEqual(previousEnd);
    expect(block.source.end).toBeGreaterThanOrEqual(block.source.start);
    expect(block.source.end).toBeLessThanOrEqual(rawLines.length);
    previousEnd = block.source.end;
    const href = docsHref("DOC-2", { anchor: block.anchor, raw: block.source });
    const { pathname, search, hash } = new URL(href, "http://localhost");
    const location = parseDocsLocation(pathname, search, hash);
    expect(location?.anchor).toBe(block.anchor);
    expect(location?.raw).toEqual(block.source);
  }
});

it("keeps the paragraph after each oversized table directly reachable", () => {
  for (const name of ["33 columns", "201 rows"]) {
    const fixture = goldens.cases.find((c) => c.name === name);
    expect(fixture?.blocks).toMatchObject([
      { kind: "raw_card", original_kind: "table", anchor: "p1" },
      { kind: "paragraph", anchor: "p2" },
    ]);
  }
});
