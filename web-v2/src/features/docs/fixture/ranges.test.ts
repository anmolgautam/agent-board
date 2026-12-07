import { expect, it } from "vitest";
import { createFixtureSource } from "./index";
import { parseMarkdown } from "./parse";

it("gives every block its source line range, ordered and non-overlapping", () => {
  const md = "# Title\n\nPara one\nstill one\n\n- a\n- b\n\n```py\nx\n```\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n> quote";
  const ranges = parseMarkdown(1, md).blocks.map((b) => [b.kind, b.source.start, b.source.end]);
  expect(ranges).toEqual([["heading", 1, 1], ["paragraph", 3, 4], ["list", 6, 7], ["code", 9, 11], ["table", 13, 15], ["paragraph", 16, 16]]);
});

it("serves the raw Markdown of a version", async () => {
  const source = createFixtureSource();
  const raw = await source.raw("DOC-5", 4);
  expect(raw?.startsWith("# Docs and attachments\n")).toBe(true);
  expect(await source.raw("DOC-5", 99)).toBeNull();
});

it("rebuilds every block's source from its range", async () => {
  const source = createFixtureSource();
  const raw = (await source.raw("DOC-5", 4)) ?? "";
  const lines = raw.split("\n");
  for (const block of (await source.body("DOC-5", 4))?.blocks ?? []) {
    const text = lines.slice(block.source.start - 1, block.source.end).join("\n");
    expect(text.trim().length).toBeGreaterThan(0);
  }
});

it("pages docs, versions, threads and replies with cursors", async () => {
  const source = createFixtureSource();
  const docs = await source.docs({ cursor: null, limit: 2 });
  expect(docs.items).toHaveLength(2);
  expect(docs.total).toBeGreaterThan(2);
  const next = await source.docs({ cursor: docs.next, limit: 2 });
  expect(next.items[0].id).not.toBe(docs.items[0].id);
  expect(next.prev).not.toBeNull();
  const versions = await source.versions("DOC-5", { cursor: null, limit: 3 });
  expect(versions.items.map((v) => v.version)).toEqual([4, 3, 2]);
  expect((await source.version("DOC-5", 1))?.version).toBe(1);
  expect(await source.version("DOC-5", 9)).toBeNull();
  expect((await source.doc("DOC-5"))?.title).toBe("Docs and attachments");
  const open = await source.threads("DOC-5", { status: "open", cursor: null, limit: 20 });
  expect(open.items.every((t) => t.status === "open")).toBe(true);
  const withReplies = open.items.find((t) => t.reply_count > 0);
  expect(withReplies).toBeDefined();
  const replies = await source.replies("DOC-5", withReplies?.id ?? 0, { cursor: null, limit: 20 });
  expect(replies.items).toHaveLength(withReplies?.reply_count ?? -1);
  const counts = await source.blockComments("DOC-5", 4);
  expect(counts.length).toBeGreaterThan(0);
  const at = await source.threads("DOC-5", { anchor: counts[0].anchor, cursor: null, limit: 20 });
  expect(at.items.every((t) => t.anchor === counts[0].anchor)).toBe(true);
});
