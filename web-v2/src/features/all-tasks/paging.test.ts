import { describe, expect, it } from "vitest";
import type { TaskSummary } from "../../data";
import { MAX_PAGES, chainState, judgeChain, followChain, footerLabel, mergeRows, overlayHead, pagingFor, requestMore, sameHeadMembership, settle, type PageLike, type Paging } from "./paging";

const task = (n: number): TaskSummary => ({
  board: "web", builder: null, id: `T${n}`, latest_event_at: null, latest_event_id: null, reviewer: null, state: "ready", title: `Task ${n}`,
});
const page = (ids: number[], next: string | null): PageLike => ({ items: ids.map(task), next_cursor: next });
const range = (from: number, to: number): number[] => Array.from({ length: from - to + 1 }, (_, i) => from - i);

/**
 * A stand-in for the keyset read: `order` is the board in sort order (task numbers), pages of `size`,
 * and the cursor names the last task of a page. A read is answered from the order as it is when it runs.
 */
function server(order: number[], size = 50) {
  return {
    order,
    read(before?: string): PageLike {
      const start = before === undefined ? 0 : order.indexOf(Number(before)) + 1;
      const ids = order.slice(start, start + size);
      const last = ids[ids.length - 1];
      return page(ids, start + size < order.length && last !== undefined ? String(last) : null);
    },
  };
}

/** The container in miniature: a cache of reads by cursor, filled one missing link at a time. */
function load(srv: ReturnType<typeof server>, paging: Paging, cache: Map<string, PageLike>, head: PageLike) {
  let chain = followChain(head, paging, (cursor) => cache.get(cursor));
  for (let guard = 0; chain.need !== null && guard < MAX_PAGES; guard++) {
    cache.set(chain.need, srv.read(chain.need));
    chain = followChain(head, paging, (cursor) => cache.get(cursor));
  }
  return { chain, paging: settle(paging, chain) };
}

describe("paging state", () => {
  it("starts with only the head page for a new key", () => {
    expect(pagingFor("k1")).toEqual({ key: "k1", depth: 1, end: false });
  });

  it("resets when the board, group, search or sort change", () => {
    const state = requestMore(pagingFor("k1"));
    expect(pagingFor("k1", state)).toBe(state);
    expect(pagingFor("k2", state)).toEqual({ key: "k2", depth: 1, end: false });
  });

  it("asks for one more page at a time and stops at the cap", () => {
    expect(requestMore(pagingFor("k")).depth).toBe(2);
    let state = pagingFor("k");
    for (let i = 0; i < MAX_PAGES + 5; i++) state = requestMore(state);
    expect(state.depth).toBe(MAX_PAGES);
    expect(MAX_PAGES).toBe(20);
  });
});

describe("followChain", () => {
  it("follows the current head's cursor, never a cursor from an older chain", () => {
    const cache = new Map([["51", page(range(50, 1), null)]]);
    const head = page(range(101, 52), "52");
    const chain = followChain(head, { key: "k", depth: 2, end: false }, (cursor) => cache.get(cursor));
    expect(chain.complete).toBe(false);
    expect(chain.need).toBe("52");
    expect(chain.cursors).toEqual(["52"]);
    expect(chain.pages).toHaveLength(1);
  });

  it("is complete with nothing to fetch for the head alone", () => {
    const chain = followChain(page([3, 2], "2"), pagingFor("k"), () => undefined);
    expect(chain).toMatchObject({ complete: true, need: null, cursors: [] });
    expect(chain.pages).toHaveLength(1);
  });

  it("waits for the head", () => {
    expect(followChain(undefined, pagingFor("k"), () => undefined)).toMatchObject({ complete: false, need: null, pages: [] });
  });
});

describe("refresh while paged", () => {
  it("keeps every task when a new one arrives above a fully loaded list (T101 over T100..T1)", () => {
    const srv = server(range(100, 1));
    const cache = new Map<string, PageLike>();
    let paging = requestMore(pagingFor("k"));
    ({ paging } = load(srv, paging, cache, srv.read()));
    expect(paging.end).toBe(true);

    srv.order.unshift(101);
    const { chain } = load(srv, paging, cache, srv.read());
    const ids = mergeRows(chain.pages).map((t) => t.id);
    expect(ids).toHaveLength(101);
    expect(ids).toContain("T51");
    expect(new Set(ids).size).toBe(101);
    expect(chainState(chain)).toEqual({ hasMore: false, capped: false, loadingMore: false });
  });

  it("keeps every task once when an older task moves to the head", () => {
    const srv = server(range(100, 1));
    const cache = new Map<string, PageLike>();
    let paging = requestMore(pagingFor("k"));
    ({ paging } = load(srv, paging, cache, srv.read()));

    srv.order.splice(srv.order.indexOf(30), 1);
    srv.order.unshift(30);
    const { chain } = load(srv, paging, cache, srv.read());
    const ids = mergeRows(chain.pages).map((t) => t.id);
    expect(ids[0]).toBe("T30");
    expect(ids).toHaveLength(100);
    expect(new Set(ids).size).toBe(100);
  });

  it("keeps offering Show more when the list was not read to its end", () => {
    const srv = server(range(300, 1));
    const cache = new Map<string, PageLike>();
    let paging = requestMore(pagingFor("k"));
    ({ paging } = load(srv, paging, cache, srv.read()));
    expect(paging.end).toBe(false);
    srv.order.unshift(301);
    const { chain } = load(srv, paging, cache, srv.read());
    expect(mergeRows(chain.pages)).toHaveLength(100);
    expect(chainState(chain).hasMore).toBe(true);
  });
});

describe("a list the owner never expanded", () => {
  it("does not follow to the end after a refresh, even when it first had nothing (empty board grows to 1,000)", () => {
    const empty = server([]);
    let paging = pagingFor("k");
    ({ paging } = load(empty, paging, new Map(), empty.read()));
    expect(paging.end).toBe(false);

    const busy = server(range(1000, 1));
    const reads: string[] = [];
    const { chain } = load({ ...busy, read: (before?: string) => (before !== undefined && reads.push(before), busy.read(before)) }, paging, new Map(), busy.read());
    expect(reads).toEqual([]);
    expect(mergeRows(chain.pages)).toHaveLength(50);
    expect(chainState(chain).hasMore).toBe(true);
  });
});

describe("settle", () => {
  it("remembers the depth reached and whether the list was read to its end", () => {
    const paging = { key: "k", depth: 2, end: false };
    const chain = followChain(page([2], "2"), paging, () => page([1], null));
    expect(settle(paging, chain)).toEqual({ key: "k", depth: 2, end: true });
  });

  it("changes nothing while a link is missing", () => {
    const paging = { key: "k", depth: 2, end: false };
    expect(settle(paging, followChain(page([2], "2"), paging, () => undefined))).toBe(paging);
  });
});

describe("chainState", () => {
  it("offers more only when the chain is complete and its last page has a cursor", () => {
    const paging = pagingFor("k");
    expect(chainState(followChain(page([1], "a"), paging, () => undefined))).toEqual({ hasMore: true, capped: false, loadingMore: false });
    expect(chainState(followChain(page([1], null), paging, () => undefined)).hasMore).toBe(false);
  });

  it("is loading more while a link of the chain is missing", () => {
    const paging = { key: "k", depth: 2, end: false };
    expect(chainState(followChain(page([1], "a"), paging, () => undefined))).toEqual({ hasMore: true, capped: false, loadingMore: true });
  });

  it("is capped at the page cap with more rows left", () => {
    const paging = { key: "k", depth: MAX_PAGES, end: false };
    const chain = followChain(page([1], "a"), paging, () => page([0], "a"));
    expect(chain.pages).toHaveLength(MAX_PAGES);
    expect(chainState(chain)).toEqual({ hasMore: false, capped: true, loadingMore: false });
  });
});

describe("mergeRows", () => {
  it("joins pages in order and keeps the first copy of a task", () => {
    expect(mergeRows([page([9, 5], "a"), page([9, 4], null)]).map((t) => t.id)).toEqual(["T9", "T5", "T4"]);
  });
});

describe("overlayHead", () => {
  it.each(["id", "updated"] as const)("drops missing IDs above a disjoint %s boundary", (sort) => {
    const accepted = [100, 99, 10, 9].map(n => task(n));
    const newest = page([80, 79], "older");
    expect(overlayHead(newest, accepted, sort, 4).rows.map(row => row.id)).toEqual(["T80", "T79", "T10", "T9"]);
  });

  it("resolves sub-millisecond boundaries and numeric ID ties", () => {
    const at = (n: number, micros: number) => ({
      ...task(n), latest_event_at: `2026-12-01T00:00:00.12300${micros}Z`,
    });
    const newest = { items: [at(10, 4)], next_cursor: "older" };
    const previous = [at(9, 5), at(100, 4), at(2, 4), at(99, 3)];
    expect(overlayHead(newest, previous, "updated", null).rows.map(row => row.id)).toEqual(["T10", "T2", "T99"]);
  });

  it("keeps displaced rows below a promoted task and uses the head's new content", () => {
    const accepted = [4, 3, 2, 1].map(n => task(n));
    const newest = { items: [{ ...task(1), latest_event_at: "2026-12-01T00:00:00Z", title: "Touched" }, task(4)], next_cursor: "older" };
    const { rows } = overlayHead(newest, accepted, "updated", 4);
    expect(rows.map(row => row.id)).toEqual(["T1", "T4", "T3", "T2"]);
    expect(rows[0]?.title).toBe("Touched");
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

it("renews a head ask for changed ordered IDs or counts and ignores content-only changes", () => {
  const counts = { all: 5, open: 4, closed: 1, open_discussions: 0, ready: 2, backlog: 0, done: 1, cancelled: 0, in_motion: 2, discussions: 0, needs_you: 0, stuck: 0 };
  const head = { items: [task(5), task(4)], next_cursor: "cursor", group_counts: counts };
  expect(sameHeadMembership(head, { ...head, items: [task(5), task(3)] })).toBe(false);
  expect(sameHeadMembership(head, { ...head, items: [task(4), task(5)] })).toBe(false);
  expect(sameHeadMembership(head, { ...head, group_counts: { ...counts, done: 2 } })).toBe(false);
  expect(sameHeadMembership(head, { ...head, group_counts: { ...counts, open: 3 } })).toBe(false);
  expect(sameHeadMembership(head, { ...head, group_counts: null })).toBe(false);
  expect(sameHeadMembership(head, {
    ...head, items: [task(5), { ...task(4), title: "New title" }], next_cursor: "new cursor", group_counts: { ...counts },
  })).toBe(true);
});

describe("judgeChain", () => {
  const head = 5;
  const page = (seq: number, dropped = false) => ({ seq, dropped });

  it("shows a chain whose pages answered after the head and add up", () => {
    expect(judgeChain(head, [page(7)], 100, 100, true)).toEqual({ show: true, askHead: false, refollow: false });
    expect(judgeChain(head, [page(7)], 100, 140, false)).toEqual({ show: true, askHead: false, refollow: false });
  });

  it("asks the head again when a newer page dropped a task the head does not show", () => {
    expect(judgeChain(head, [page(7, true)], 99, 100, true)).toEqual({ show: false, askHead: true, refollow: false });
    expect(judgeChain(head, [page(7, true)], 99, 140, false)).toEqual({ show: false, askHead: true, refollow: false });
  });

  it("re-reads pages older than the head, showing them meanwhile only when nothing disagrees", () => {
    expect(judgeChain(head, [page(3)], 100, 140, false)).toEqual({ show: true, askHead: false, refollow: true });
    expect(judgeChain(head, [page(3)], 100, 99, true)).toEqual({ show: false, askHead: false, refollow: true });
    expect(judgeChain(head, [page(3)], 100, 101, true)).toEqual({ show: false, askHead: false, refollow: true });
  });

  it("asks the head again when pages newer than it do not add up to its total", () => {
    expect(judgeChain(head, [page(7)], 100, 101, true)).toEqual({ show: false, askHead: true, refollow: false });
    expect(judgeChain(head, [page(3), page(7)], 100, 101, true)).toEqual({ show: false, askHead: true, refollow: true });
  });

  it("checks an exhausted head, leaving partial and unknown totals alone", () => {
    expect(judgeChain(head, [], 3, 4, true)).toEqual({ show: false, askHead: true, refollow: false });
    expect(judgeChain(head, [], 3, 4, false).show).toBe(true);
    expect(judgeChain(head, [page(7)], 100, null, true).show).toBe(true);
  });
});
