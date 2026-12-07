import { expect, it } from "vitest";
import { parseMarkdown } from "./parse";

/** Heading anchors follow render.py `_DocAnchors.reserve`: one reservation across the whole revision. */
const headings = (md: string) => parseMarkdown(1, md).blocks.filter((b) => b.kind === "heading").map((b) => b.anchor);

it("reserves Topic, Topic-2, Topic as three different anchors", () => {
  expect(headings("## Topic\n## Topic-2\n## Topic")).toEqual(["doc-heading-topic", "doc-heading-topic-2", "doc-heading-topic-3"]);
});

it("reserves them in the reverse collision order too", () => {
  expect(headings("## Topic-2\n## Topic\n## Topic")).toEqual(["doc-heading-topic-2", "doc-heading-topic", "doc-heading-topic-3"]);
});

it("keeps 2,000 triples of Topic N, Topic N-2, Topic N unique", () => {
  const md = Array.from({ length: 2000 }, (_, n) => `## Topic ${n}\n## Topic ${n}-2\n## Topic ${n}`).join("\n");
  const all = headings(md);
  expect(new Set(all).size).toBe(6000);
});

it("normalises Unicode the way render.py does (NFKD, casefold, ASCII only)", () => {
  expect(headings("## Café déjà vu\n## Straße\n## 日本語\n## ＡＢＣ")).toEqual(["doc-heading-cafe-deja-vu", "doc-heading-strasse", "doc-heading-section", "doc-heading-abc"]);
});

it("truncates the slug to 64 characters and drops a trailing dash", () => {
  expect(headings(`## ${"a".repeat(100)}`)).toEqual([`doc-heading-${"a".repeat(64)}`]);
  expect(headings(`## ${"a".repeat(63)} bcd`)).toEqual([`doc-heading-${"a".repeat(63)}`]);
});

it("keeps the heading and p<N> namespaces apart", () => {
  const body = parseMarkdown(1, "## p1\n\ntext\n\n## P2");
  expect(body.blocks.map((b) => b.anchor)).toEqual(["doc-heading-p1", "p1", "doc-heading-p2"]);
});
