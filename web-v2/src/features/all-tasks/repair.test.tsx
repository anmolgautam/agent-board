// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { DataProvider, useTasks, type TaskSummary } from "../../data";
import * as cacheModule from "../../data/cache";
import { taskServer } from "./fixtures";
import { AllTasksView } from "./view";

const task = (n: number): TaskSummary => ({
  board: "test", id: `T${n}`, title: `Task ${n}`, state: "ready", builder: null, reviewer: null,
  latest_event_at: null, latest_event_id: null,
});
const route = { params: {}, search: new URLSearchParams("sort=id"), hash: "", navigate: () => {} };
const list = <AllTasksView board="test" route={route} />;

function setup(size: number) {
  const { adapter, server } = taskServer(Array.from({ length: size }, (_, i) => task(i + 1)));
  const cache = vi.spyOn(cacheModule, "createDataCache");
  const mount = (extra?: ReactNode) => {
    const view = (second: boolean) => <DataProvider adapter={adapter}>
      <div data-testid="first">{list}</div>
      {second && <div data-testid="second">{list}</div>}
      {extra}
    </DataProvider>;
    const result = render(view(false));
    return { ...result, addSecond: () => result.rerender(view(true)) };
  };
  let event = 0;
  const invalidate = () => act(() => cache.mock.results[0]!.value.invalidate({
    board: "test", id: `e-${++event}`, taskId: null, kinds: ["tasks"],
  }));
  return { adapter, server, mount, invalidate };
}

// Flush React after each clock step so a continuation starts as soon as its predecessor arrives.
async function advance(ms: number) {
  for (let elapsed = 0; elapsed < ms; elapsed += 25) {
    await act(() => vi.advanceTimersByTimeAsync(Math.min(25, ms - elapsed)));
  }
}

const footer = (root: HTMLElement) => root.querySelector(".at-count")?.textContent;
const ids = (root: HTMLElement) => Array.from(root.querySelectorAll(".at-id"), (node) => node.textContent);
const more = (root: HTMLElement) => fireEvent.click(within(root).getByRole("button", { name: "Show more" }));

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("publishes arriving pages during 24 seconds of inserts and converges when inserts stop", async () => {
  const { adapter, server, mount, invalidate } = setup(300);
  const read = adapter.tasks;
  const aborted: string[] = [];
  // The cache also revalidates completed pages. Track the first answer required by each repair.
  const completed = new Set<string>();
  let delayed = false;
  adapter.tasks = async (query, signal) => {
    if (delayed) {
      await new Promise((resolve) => setTimeout(resolve, query?.before ? 450 : 25));
      if (query?.before) {
        if (signal?.aborted && !completed.has(query.before)) aborted.push(query.before);
        if (!signal?.aborted) completed.add(query.before);
      }
    }
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  for (let page = 1; page < 6; page++) {
    more(root);
    await advance(25);
  }
  expect(footer(root)).toBe("300 of 300");

  delayed = true;
  const start = Date.now();
  let firstProgress = Infinity;
  let behindSince: number | null = null;
  let sawPartialPages = false;
  let latestArrived = 300;
  server.onRead = (query) => {
    if (!query.before) latestArrived = server.rows.length;
  };
  for (let second = 0; second < 24; second++) {
    server.rows.push(task(301 + second));
    invalidate();
    for (let sample = 0; sample < 10; sample++) {
      await advance(100);
      const visible = ids(root);
      if (visible[0] !== "T300") firstProgress = Math.min(firstProgress, Date.now() - start);
      expect(new Set(visible).size).toBe(visible.length);
      if (Number(visible[0]!.slice(1)) === latestArrived) behindSince = null;
      else {
        behindSince ??= Date.now();
        expect(Date.now() - behindSince).toBeLessThanOrEqual(2000);
      }
      if (footer(root)?.includes("Updating…")) {
        expect(Number(visible[0]!.slice(1))).toBe(latestArrived);
        if (visible.length > 50) sawPartialPages = true;
        expect(footer(root)).toContain(`${visible.length} of ${visible[0]!.slice(1)}`);
      }
    }
  }
  expect(firstProgress).toBeLessThanOrEqual(2100);
  expect(sawPartialPages).toBe(true);
  expect(Number(ids(root)[0]!.slice(1))).toBeGreaterThan(320);
  expect(aborted).toEqual([]);
  await advance(15_000);
  expect(footer(root)).toBe("324 of 324");
  expect(ids(root)).toEqual(Array.from({ length: 324 }, (_, i) => `T${324 - i}`));
  const reads = server.calls.length;
  await advance(30_000);
  expect(server.calls).toHaveLength(reads);
}, 20_000);

it("spaces follow-up repairs when two delayed head answers arrive close together", async () => {
  const { adapter, server, mount, invalidate } = setup(75);
  const read = adapter.tasks;
  const starts = new Map<string, number>();
  let holdNextHead = false;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  adapter.tasks = async (query, signal) => {
    if (query?.before && !starts.has(query.before)) starts.set(query.before, Date.now());
    const page = await read(query, signal);
    if (holdNextHead && !query?.before) {
      holdNextHead = false;
      await gate;
    }
    return page;
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  holdNextHead = true;
  server.rows.push(task(76));
  invalidate();
  await advance(100);
  server.rows.push(task(77));
  invalidate();
  await advance(2500);
  await act(async () => release());
  await advance(3000);
  const times = [...starts.values()];
  expect(times).toHaveLength(3);
  expect(times[2]! - times[1]!).toBeGreaterThanOrEqual(1000);
  expect(footer(root)).toBe("77 of 77");
});

it("finishes an in-flight page when a live reread also moves its predecessor's boundary", async () => {
  const { adapter, server, mount, invalidate } = setup(151);
  const read = adapter.tasks;
  let repairing = false;
  let slowCursor: string | null = null;
  let pending: AbortSignal | undefined;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  adapter.tasks = async (query, signal) => {
    const page = await read(query, signal);
    if (repairing && query?.before) {
      if (slowCursor === null) slowCursor = page.next_cursor;
      else if (query.before === slowCursor) {
        pending = signal;
        await gate;
      }
    }
    return page;
  };
  const root = mount().container;
  await advance(25);
  for (let page = 1; page < 4; page++) {
    more(root);
    await advance(25);
  }
  repairing = true;
  server.rows.push(task(152));
  invalidate();
  await advance(100);
  expect(pending?.aborted).toBe(false);
  const original = pending;
  server.rows = server.rows.filter((row) => row.id !== "T99");
  server.rows.push(task(153));
  invalidate();
  await advance(4000);
  expect(original?.aborted).toBe(false);
  await act(async () => release());
  await advance(5000);
  expect(footer(root)).toBe("152 of 152");
  expect(ids(root)[0]).toBe("T153");
  expect(ids(root)).not.toContain("T99");
});

it("keeps the deadline when an insert arrives during Show more", async () => {
  const { server, adapter, invalidate, mount } = setup(75);
  const read = adapter.tasks;
  adapter.tasks = async (query, signal) => {
    if (query?.before) await new Promise((resolve) => setTimeout(resolve, 4000));
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  for (let id = 76; id < 79; id++) {
    server.rows.push(task(id));
    invalidate();
    await advance(1000);
  }
  expect(ids(root)[0]).toBe("T78");
  expect(footer(root)).toBe("50 of 78 · Updating…");
  await advance(10_000);
  expect(footer(root)).toBe("78 of 78");
});

it("expands a second subscriber from a warm continuation", async () => {
  const { mount, server } = setup(75);
  const result = mount();
  await advance(25);
  const first = result.getByTestId("first");
  more(first);
  await advance(25);
  expect(footer(first)).toBe("75 of 75");
  result.addSecond();
  const second = result.getByTestId("second");
  more(second);
  await advance(25);
  expect(footer(second)).toBe("75 of 75");
  expect(server.calls).toHaveLength(2);
});

function SubscribeToCursor({ cursor }: { cursor: string }) {
  useTasks({ board: "test", sort: "id", limit: 50, before: cursor });
  return null;
}

function SharedReads() {
  const head = useTasks({ board: "test", sort: "id", limit: 50 });
  return <>
    <button onClick={head.refresh}>Refresh head</button>
    {head.data?.next_cursor && <SubscribeToCursor cursor={head.data.next_cursor} />}
  </>;
}

it("requests a fresh warm continuation once when repairing behind a new head", async () => {
  const { mount, server } = setup(75);
  const root = mount(<SharedReads />).container;
  await advance(25);
  more(root);
  await advance(25);
  server.rows[0]!.title = "New title on the shared page";
  fireEvent.click(within(root).getByText("Refresh head"));
  await advance(3500);
  expect(within(root).queryByText("New title on the shared page")).toBeTruthy();
  expect(server.calls).toHaveLength(4);
  await advance(30_000);
  expect(server.calls).toHaveLength(4);
});

it("releases ID history for retired cursors after replacement pages settle", async () => {
  const { mount, server, invalidate } = setup(101);
  const root = mount().container;
  await advance(25);
  for (let page = 1; page < 3; page++) {
    more(root);
    await advance(25);
  }
  for (let id = 102; id < 126; id++) {
    server.rows.push(task(id));
    invalidate();
    await advance(1000);
  }

  // Inspect indexes used by the final replacement (discarded indexes are free to be collected).
  // A long-lived map can otherwise grow without changing the visible rows or request count.
  const earlier = new Set(server.calls.flatMap((call) => call.before ?? []));
  const set = vi.spyOn(Map.prototype, "set");
  server.rows.push(task(126));
  invalidate();
  await advance(3000);
  const cursors = new Set(server.calls.slice(-2).map((query) => query.before));
  const indexes = set.mock.contexts.filter((_, i) => cursors.has(set.mock.calls[i]![0]));
  set.mockRestore();
  expect(footer(root)).toBe("126 of 126");
  expect(cursors.size).toBe(2);
  expect(cursors.has(undefined)).toBe(false);
  const retired = [...earlier].filter((cursor) => !cursors.has(cursor));
  expect(indexes.length).toBeGreaterThan(0);
  expect(indexes.some((index) => index instanceof Map && retired.some((cursor) => index.has(cursor)))).toBe(false);
});

it.each([true, false])("repairs an exhausted head once and offers Retry (previous list %s)", async (previous) => {
  const { mount, server, invalidate } = setup(3);
  server.skew = previous ? 0 : 1;
  const root = mount().container;
  await advance(25);
  if (previous) {
    expect(footer(root)).toBe("3 of 3");
    server.skew = 1;
    invalidate();
  }
  await advance(3500);
  expect(server.calls).toHaveLength(previous ? 3 : 2);
  expect(root.textContent).not.toContain("3 of 4");
  const retry = within(root).getByRole("button", { name: "Retry" });
  await advance(30_000);
  expect(server.calls).toHaveLength(previous ? 3 : 2);
  server.skew = 0;
  fireEvent.click(retry);
  await advance(100);
  expect(footer(root)).toBe("3 of 3");
  expect(server.calls).toHaveLength(previous ? 4 : 3);
});
