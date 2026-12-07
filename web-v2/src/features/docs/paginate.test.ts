import { expect, it } from "vitest";
import { fits, pageOf, paginate, type Costed, type PageLimits } from "./paginate";

const LIMITS: PageLimits = { content: 100, total: 150, bytes: 1000 };
const item = (content: number, extra = 0, bytes = 0): Costed => ({ content, extra, bytes });

it("packs whole items greedily and never splits one", () => {
  const pages = paginate([item(60), item(30), item(50), item(100)], LIMITS);
  expect(pages).toEqual([{ start: 0, end: 2, charge: 90, bytes: 0 }, { start: 2, end: 3, charge: 50, bytes: 0 }, { start: 3, end: 4, charge: 100, bytes: 0 }]);
});

it("breaks on the total (outline and markers), not only on content", () => {
  // Content fits 100, but content plus outline entries and reserved markers passes 150.
  expect(paginate([item(50, 50), item(40, 40)], LIMITS).map((p) => [p.start, p.end])).toEqual([[0, 1], [1, 2]]);
});

it("breaks on visible text bytes", () => {
  expect(paginate([item(1, 0, 600), item(1, 0, 600)], LIMITS).map((p) => [p.start, p.end])).toEqual([[0, 1], [1, 2]]);
});

it("knows which items are too big for a fresh page", () => {
  expect(fits(item(100, 50, 1000), LIMITS)).toBe(true);
  expect(fits(item(101), LIMITS)).toBe(false);
  expect(fits(item(10, 141), LIMITS)).toBe(false);
  expect(fits(item(1, 0, 1001), LIMITS)).toBe(false);
});

it("refuses to pack an item that does not fit, so callers turn it into a card first", () => {
  expect(() => paginate([item(101)], LIMITS)).toThrow();
});

it("finds the page of an item and gives one empty page for no items", () => {
  const pages = paginate([item(60), item(60), item(60)], LIMITS);
  expect([0, 1, 2].map((i) => pageOf(pages, i))).toEqual([0, 1, 2]);
  expect(paginate([], LIMITS)).toEqual([{ start: 0, end: 0, charge: 0, bytes: 0 }]);
});
