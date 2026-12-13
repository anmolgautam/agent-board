import { describe, expect, it } from "vitest";
import type { TaskSummary } from "../../data";
import { MAX_PAGES, footerLabel, hasMore, mergeRows, pagingFor, requestMore, type PageLike } from "./paging";

const task = (n: number): TaskSummary => ({
  board: "web", builder: null, id: `T${n}`, latest_event_at: null, latest_event_id: null, reviewer: null, state: "ready", title: `Task ${n}`,
});
const page = (ids: number[], next: string | null): PageLike => ({ items: ids.map(task), next_cursor: next });

describe("paging state", () => {
  it("starts with only the head page for a new key", () => {
    expect(pagingFor("k1")).toEqual({ key: "k1", more: [] });
  });

  it("resets the extra pages when the board, group, search or sort change", () => {
    const state = requestMore(pagingFor("k1"), "c1");
    expect(pagingFor("k1", state)).toBe(state);
    expect(pagingFor("k2", state)).toEqual({ key: "k2", more: [] });
  });

  it("asks for a cursor once", () => {
    const once = requestMore(pagingFor("k"), "c1");
    expect(once.more).toEqual(["c1"]);
    expect(requestMore(once, "c1")).toBe(once);
    expect(requestMore(once, null)).toBe(once);
  });

  it("stops at the page cap", () => {
    let state = pagingFor("k");
    for (let i = 0; i < MAX_PAGES + 5; i++) state = requestMore(state, `c${i}`);
    expect(state.more).toHaveLength(MAX_PAGES - 1);
    expect(MAX_PAGES).toBe(20);
  });
});

describe("mergeRows", () => {
  it("joins loaded pages in order", () => {
    expect(mergeRows([page([5, 4], "a"), page([3, 2], "b")]).map((t) => t.id)).toEqual(["T5", "T4", "T3", "T2"]);
  });

  it("keeps the first copy of a task that moved up after a refresh", () => {
    expect(mergeRows([page([9, 5], "a"), page([9, 4], null)]).map((t) => t.id)).toEqual(["T9", "T5", "T4"]);
  });

  it("stops at the first page that has not loaded, so the list never has a gap", () => {
    expect(mergeRows([page([5], "a"), undefined, page([1], null)]).map((t) => t.id)).toEqual(["T5"]);
  });
});

describe("hasMore", () => {
  it("is true when the last loaded page has a cursor and the cap is not reached", () => {
    expect(hasMore([page([1], "a")])).toBe(true);
    expect(hasMore([page([1], null)])).toBe(false);
    expect(hasMore([])).toBe(false);
    expect(hasMore([page([1], "a"), undefined])).toBe(false);
  });

  it("is false at the page cap", () => {
    expect(hasMore(Array.from({ length: MAX_PAGES }, () => page([1], "a")))).toBe(false);
  });
});

describe("footerLabel", () => {
  it("says shown of total", () => {
    expect(footerLabel(14, 167)).toBe("14 of 167");
    expect(footerLabel(1000, 10512)).toBe("1,000 of 10,512");
  });

  it("falls back when the total is unknown", () => {
    expect(footerLabel(14, null)).toBe("14 tasks");
    expect(footerLabel(1, null)).toBe("1 task");
  });
});
