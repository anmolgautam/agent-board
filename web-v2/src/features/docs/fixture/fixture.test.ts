import { expect, it } from "vitest";
import { createFixtureSource } from "./index";
import { diffMarkdown, parseMarkdown } from "./parse";

const source = createFixtureSource();

it("gives headings slug anchors and other blocks p<N> anchors", async () => {
  const body = await source.body("DOC-5", 4);
  const anchors = body?.blocks.map((b) => `${b.kind}:${b.anchor}`) ?? [];
  expect(anchors).toContain("heading:doc-heading-reading-and-diffing");
  expect(anchors).toContain("paragraph:p4");
  expect(anchors).toContain("table:p5");
});

it("marks a comment outdated only when its block changed", async () => {
  const comments = [...(await source.threads("DOC-5", { status: "open", cursor: null, limit: 20 })).items, ...(await source.threads("DOC-5", { status: "resolved", cursor: null, limit: 20 })).items];
  expect(comments.find((c) => c.id === 1)?.outdated).toBe(true); // p4 changed in v4
  expect(comments.find((c) => c.id === 4)?.outdated).toBe(true); // p7 changed in v4
  expect(comments.find((c) => c.id === 3)?.outdated).toBe(false); // written on latest
});

it("diffs v3 to v4 with adds and dels", async () => {
  const diff = await source.diff("DOC-5", 3, 4);
  const tags = new Set(diff?.hunks[0].lines.map((l) => l.tag));
  expect(tags).toEqual(new Set(["same", "add", "del"]));
});

it("refuses a diff over the line cap", () => {
  const big = Array.from({ length: 20_001 }, (_, i) => `l${i}`).join("\n");
  expect(diffMarkdown(1, 2, big, "x").too_large).toBe(true);
});

it("parses inline runs and keeps markup-looking text as text", () => {
  const body = parseMarkdown(1, "See `x` and **b** T91 <script>alert(1)</script>");
  const block = body.blocks[0];
  expect(block.kind === "paragraph" && block.runs.map((r) => r.kind)).toEqual(["text", "code", "text", "bold", "text", "id", "text"]);
});

it("emits id runs only for ids on the fixture allow-list", () => {
  const body = parseMarkdown(1, "See T91 and T999999 and DOC-99.");
  const block = body.blocks[0];
  const ids = block.kind === "paragraph" ? block.runs.filter((r) => r.kind === "id").map((r) => (r.kind === "id" ? r.id : "")) : [];
  expect(ids).toEqual(["T91"]);
});

it("splits a list whenever the marker style changes", () => {
  const body = parseMarkdown(1, "- Alpha\n1. Beta\n2. Gamma\n- Delta");
  expect(body.blocks.map((b) => (b.kind === "list" ? [b.ordered, b.items.length] : null))).toEqual([[false, 1], [true, 2], [false, 1]]);
});

// ---- Fix round 3: tables need a valid delimiter row (render.py `_doc_table`) ----
const kinds = (markdown: string) => parseMarkdown(1, markdown).blocks.map((b) => b.kind);

it("keeps two pipe lines without a delimiter row as paragraph text", () => {
  const body = parseMarkdown(1, "| Zone | Owner |\n| West | Sam |");
  expect(body.blocks.map((b) => b.kind)).toEqual(["paragraph"]);
  const block = body.blocks[0];
  expect(block.kind === "paragraph" && block.runs.map((r) => (r.kind === "id" ? r.id : r.text)).join("")).toContain("West | Sam");
});

it("recognises a table only when the delimiter row is valid and as wide as the header", () => {
  const table = parseMarkdown(1, "| Zone | Owner |\n| --- | :---: |\n| West | Sam |").blocks[0];
  expect(table.kind === "table" && [table.header, table.rows]).toEqual([["Zone", "Owner"], [["West", "Sam"]]]);
  expect(kinds("| Zone | Owner |\n| --- |\n| West | Sam |")).toEqual(["paragraph"]); // narrower delimiter
  expect(kinds("| Zone | Owner |\n| --- | x-y |\n| West | Sam |")).toEqual(["paragraph"]); // not a delimiter cell
  expect(kinds("Zone | Owner\n--- | ---")).toEqual(["table"]); // outer pipes are optional
});

it("pads and trims body rows to the header width and stops at a line with no pipe", () => {
  const body = parseMarkdown(1, "| A | B |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |\nafter");
  expect(body.blocks.map((b) => (b.kind === "table" ? b.rows : b.kind))).toEqual([[["1", ""], ["1", "2"]], "paragraph"]);
});

it("does not let a table interrupt a paragraph", () => {
  expect(kinds("Intro line\n| A | B |\n|---|---|")).toEqual(["paragraph"]);
});

it("makes the Sam to Tim edit visible in the parsed blocks", () => {
  const a = parseMarkdown(1, "| Zone | Owner |\n| West | Sam |");
  const b = parseMarkdown(1, "| Zone | Owner |\n| West | Tim |");
  expect(JSON.stringify(a.blocks)).not.toBe(JSON.stringify(b.blocks));
});

it("ends a table at a quoted line and keeps the quote as text (render.py block start)", () => {
  const body = parseMarkdown(1, "| A |\n|---|\n| 1 |\n> quoted | pipe\n> more");
  expect(body.blocks.map((b) => (b.kind === "table" ? b.rows : b.kind === "paragraph" ? b.runs.map((r) => (r.kind === "id" ? r.id : r.text)).join("") : b.kind))).toEqual([[["1"]], "> quoted | pipe > more"]);
  expect(kinds("Intro\n> quoted")).toEqual(["paragraph", "paragraph"]);
});
