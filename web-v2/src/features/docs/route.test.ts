import { expect, it } from "vitest";
import { boardIdHref, docsHref, parseDocsLocation } from "./route";

it("reads the doc id, version, diff and anchor", () => {
  expect(parseDocsLocation("/docs/DOC-5", "?diff=3..4", "#reading-and-diffing")).toEqual({
    docId: "DOC-5", version: null, diff: { from: 3, to: 4 }, raw: null, anchor: "reading-and-diffing",
  });
  expect(parseDocsLocation("/docs/DOC-5", "?v=2", "")).toEqual({ docId: "DOC-5", version: 2, diff: null, raw: null, anchor: null });
  expect(parseDocsLocation("/docs", "", "")?.docId).toBeNull();
});

it("ignores other paths and malformed parameters", () => {
  expect(parseDocsLocation("/tasks/T1", "", "")).toBeNull();
  expect(parseDocsLocation("/docs/x", "", "")).toBeNull();
  const loc = parseDocsLocation("/docs/DOC-5", "?v=abc&diff=1..", "#<img onerror=1>");
  expect(loc).toEqual({ docId: "DOC-5", version: null, diff: null, raw: null, anchor: null });
});

it("builds hrefs", () => {
  expect(docsHref("DOC-5", { diff: { from: 3, to: 4 }, anchor: "p2" })).toBe("/docs/DOC-5?diff=3..4#p2");
  expect(docsHref("DOC-5", { version: 2 })).toBe("/docs/DOC-5?v=2");
});

it("links only ids it can route, building the href itself", () => {
  expect(boardIdHref("T91")).toBe("/tasks/T91");
  expect(boardIdHref("DOC-5")).toBe("/docs/DOC-5");
  expect(boardIdHref("Q-51")).toBeNull();
  expect(boardIdHref("javascript:alert(1)")).toBeNull();
});

it("reads an older Source link as the same comparison and generates its canonical href", () => {
  const comparison = parseDocsLocation("/docs/DOC-5", "?diff=3..4&view=source", "#new-12");
  expect(comparison).toEqual(parseDocsLocation("/docs/DOC-5", "?diff=3..4", "#new-12"));
  expect(docsHref("DOC-5", { diff: { from: 3, to: 4 }, anchor: "new-12" })).toBe("/docs/DOC-5?diff=3..4#new-12");
});

it("reads and builds the raw Markdown view of a line range or a whole version", () => {
  expect(parseDocsLocation("/docs/DOC-5", "?v=4&raw=12-20", "#p7")).toMatchObject({ version: 4, raw: { start: 12, end: 20 }, anchor: "p7" });
  expect(parseDocsLocation("/docs/DOC-5", "?v=4&raw=all", "")?.raw).toBe("all");
  expect(parseDocsLocation("/docs/DOC-5", "?raw=20-12", "")?.raw).toBeNull();
  expect(parseDocsLocation("/docs/DOC-5", "?raw=0-3", "")?.raw).toBeNull();
  expect(docsHref("DOC-5", { version: 4, raw: { start: 12, end: 20 }, anchor: "p7" })).toBe("/docs/DOC-5?v=4&raw=12-20#p7");
  expect(docsHref("DOC-5", { version: 3, raw: "all" })).toBe("/docs/DOC-5?v=3&raw=all");
});

it("accepts render.py heading anchors up to the longest suffix", () => {
  const longest = `doc-heading-${"a".repeat(64)}-20000`;
  expect(parseDocsLocation("/docs/DOC-5", "", `#${longest}`)?.anchor).toBe(longest);
  expect(parseDocsLocation("/docs/DOC-5", "", "#new-12")?.anchor).toBe("new-12");
});
