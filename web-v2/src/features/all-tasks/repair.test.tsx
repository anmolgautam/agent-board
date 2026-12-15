// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { DataProvider, useTasks, type TaskSummary } from "../../data";
import * as cacheModule from "../../data/cache";
import * as pageReports from "./page-reports";
import { taskServer } from "./fixtures";
import { DEFAULT_QUERY, tasksRead } from "./query";
import { AllTasksView } from "./view";

const task = (n: number): TaskSummary => ({
  board: "test", id: `T${n}`, title: `Task ${n}`, state: "ready", builder: null, reviewer: null,
  latest_event_at: null, latest_event_id: null,
});

function setup(size: number, search = "sort=id") {
  const route = { params: {}, search: new URLSearchParams(search), hash: "", navigate: () => {} };
  const list = <AllTasksView board="test" route={route} />;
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

it.each([
  { size: 300, seconds: 24, delay: 450, change: "insert" },
  { size: 300, seconds: 30, delay: 300, change: "touch" },
  { size: 1000, seconds: 30, delay: 100, change: "insert" },
])("retains $size loaded rows during $seconds seconds of $change events at $delay ms per page", async ({ size, seconds, delay, change }) => {
  const touching = change === "touch";
  const { adapter, server, mount, invalidate } = setup(size, touching ? "" : "sort=id");
  if (touching) {
    for (const [i, row] of server.rows.entries()) row.latest_event_at = new Date(Date.UTC(2020, 0, 1) + i * 1000).toISOString();
  }
  const read = adapter.tasks;
  const aborted: string[] = [];
  const completed = new Set<string>();
  let delayed = false;
  let latestId = `T${size}`;
  let latestTotal = size;
  adapter.tasks = async (query, signal) => {
    if (delayed) {
      await new Promise((resolve) => setTimeout(resolve, query?.before ? delay : 25));
      if (query?.before) {
        if (signal?.aborted && !completed.has(query.before)) aborted.push(query.before);
        if (!signal?.aborted) completed.add(query.before);
      }
    }
    const page = await read(query, signal);
    if (!query?.before && !signal?.aborted) {
      latestId = page.items[0]!.id;
      latestTotal = page.group_counts!.all;
    }
    return page;
  };
  const root = mount().container;
  await advance(25);
  for (let page = 1; page < size / 50; page++) {
    more(root);
    await advance(25);
  }
  expect(ids(root)).toHaveLength(size);
  const initialReads = server.calls.length;
  delayed = true;
  let sawUpdate = false;
  let firstProgress = Infinity;
  const start = Date.now();
  for (let second = 0; second < seconds; second++) {
    if (touching) server.rows[second]!.latest_event_at = new Date(start + second * 1000).toISOString();
    else server.rows.push(task(size + second + 1));
    invalidate();
    for (let sample = 0; sample < 10; sample++) {
      await advance(100);
      const visible = ids(root);
      expect(visible.length).toBeGreaterThanOrEqual(size);
      expect(visible.length).toBeLessThanOrEqual(1000);
      expect(new Set(visible).size).toBe(visible.length);
      expect(visible[0]).toBe(latestId);
      if (touching) {
        // All touched tasks fit on the newest head. The remaining rows keep their original order.
        const latestTouch = latestId === `T${size}` ? 0 : Number(latestId.slice(1));
        const tail = visible.slice(latestTouch).map(id => Number(id!.slice(1)));
        expect(tail).toEqual([...tail].sort((left, right) => right - left));
      }
      if (visible[0] !== `T${size}`) firstProgress = Math.min(firstProgress, Date.now() - start);
      if (footer(root)?.includes("Updating…")) {
        expect(visible[0]).toBe(latestId);
        const shown = visible.length.toLocaleString("en-GB");
        expect(footer(root)).toBe(`${shown} of ${latestTotal.toLocaleString("en-GB")} · Updating…`);
        sawUpdate = true;
      }
    }
  }
  expect(firstProgress).toBeLessThanOrEqual(2100);
  expect(sawUpdate).toBe(true);
  expect(ids(root)[0]).toBe(touching ? latestId : `T${latestTotal}`);
  expect(Number(latestId.slice(1))).toBeGreaterThan((touching ? 0 : size) + seconds - 4);
  expect(aborted).toEqual([]);
  await advance(35_000);
  const expected = touching
    ? [...server.rows.slice(0, seconds).reverse(), ...server.rows.slice(seconds).reverse()]
    : server.rows.slice().reverse().slice(0, 1000);
  expect(ids(root)).toEqual(expected.map((row) => row.id));
  expect(footer(root)).toBe(`${expected.length.toLocaleString("en-GB")} of ${server.rows.length.toLocaleString("en-GB")}`);
  const reads = server.calls.length;
  // One cache refresh start per second plus at most one bounded continuation pass per start.
  expect(reads - initialReads).toBeLessThanOrEqual((seconds + 2) * (Math.min(20, size / 50 + 1) + 1));
  await advance(30_000);
  expect(server.calls).toHaveLength(reads);
}, 30_000);

async function loadReadyList(pageDelay: number) {
  const { adapter, server, mount, invalidate } = setup(300, "group=ready&sort=id");
  const read = adapter.tasks;
  let delayed = false;
  adapter.tasks = async (query, signal) => {
    if (delayed) await new Promise(resolve => setTimeout(resolve, query?.before ? pageDelay : 25));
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
  return { root, server, invalidate };
}

it("bounds stale Ready rows during 40 seconds of deep departures and inserts", async () => {
  const { root, server, invalidate } = await loadReadyList(450);
  const departedAt = new Map<string, number>();
  let maxStale = 0;
  let oldestDeparture = 0;
  for (let second = 0; second < 40; second++) {
    const leaving = server.rows[100 + second]!;
    leaving.state = "building";
    departedAt.set(leaving.id, Date.now());
    server.rows.push(task(301 + second));
    invalidate();
    for (let sample = 0; sample < 10; sample++) {
      await advance(100);
      const visible = ids(root);
      const stale = visible.filter(id => departedAt.has(id!));
      maxStale = Math.max(maxStale, stale.length);
      for (const id of stale) oldestDeparture = Math.max(oldestDeparture, Date.now() - departedAt.get(id!)!);
      expect(new Set(visible).size).toBe(visible.length);
      expect(root.querySelectorAll(".at-list > li")).toHaveLength(300);
      if (root.querySelector("[data-skeleton]")) expect(footer(root)).toContain("Updating…");
    }
  }
  // Five 450 ms continuations and one one-second refresh interval.
  expect(maxStale).toBeLessThanOrEqual(3);
  expect(oldestDeparture).toBeLessThanOrEqual(5 * 450 + 1000);
  await advance(10_000);
  expect(footer(root)).toBe("300 of 300");
  expect(ids(root)).toEqual(server.rows.filter(row => row.state === "ready").reverse().map(row => row.id));
  const reads = server.calls.length;
  await advance(30_000);
  expect(server.calls).toHaveLength(reads);
});

it.each([500, 1000])("keeps Retry off and settles after deep Ready departures %i ms apart", async gap => {
  const { root, server, invalidate } = await loadReadyList(30);
  let sawRetry = false;
  const observer = new MutationObserver(() => {
    if (footer(root)?.includes("Could not refresh.")) sawRetry = true;
  });
  observer.observe(root.querySelector(".at-count")!, { childList: true, characterData: true, subtree: true });
  try {
    for (let index = 0; index < 10; index++) {
      server.rows[100 + index]!.state = "building";
      invalidate();
      await advance(gap);
    }
    await advance(10_000);
    expect(footer(root)).toBe("290 of 290");
    expect(sawRetry).toBe(false);
    expect(ids(root)).toEqual(server.rows.filter(row => row.state === "ready").reverse().map(row => row.id));
    const reads = server.calls.length;
    await advance(30_000);
    expect(server.calls).toHaveLength(reads);
  } finally {
    observer.disconnect();
  }
});

it("shows a finished pass's deep change while the next head is queued", async () => {
  const { adapter, server, mount, invalidate } = setup(75);
  const read = adapter.tasks;
  let gate: Promise<void> | undefined;
  adapter.tasks = async (query, signal) => {
    if (query?.before) await gate;
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  server.rows[0]!.title = "Updated on the pinned pass";
  let release!: () => void;
  gate = new Promise((resolve) => { release = resolve; });
  server.rows.push(task(76));
  invalidate();
  await advance(100);
  server.rows.push(task(77));
  invalidate();
  await advance(2200);
  expect(ids(root)[0]).toBe("T77");
  // Only the pinned pass may finish. The next pass cannot supply the changed title.
  gate = new Promise(() => {});
  await act(async () => release());
  await advance(100);
  expect(within(root).queryByText("Updated on the pinned pass")).toBeTruthy();
  expect(ids(root)).toHaveLength(77);
  expect(footer(root)).toBe("77 of 77 · Updating…");
});

it("uses a mismatched queued pass only provisionally and retains the verified list for Retry", async () => {
  const { adapter, server, mount, invalidate } = setup(100, "group=ready&sort=id");
  const read = adapter.tasks;
  let gate: Promise<void> | undefined;
  adapter.tasks = async (query, signal) => {
    if (query?.before) await gate;
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  const verified = ids(root);
  let releaseFirst!: () => void;
  gate = new Promise(resolve => { releaseFirst = resolve; });
  server.rows.push(task(101));
  invalidate();
  await advance(100);
  // The pinned head counted 101. Its continuation will now miss T30.
  server.rows[29]!.state = "building";
  server.rows[2]!.title = "From the provisional tail";
  server.rows.push(task(102));
  server.skew = 3;
  invalidate();
  await advance(2200);
  let releaseNext!: () => void;
  gate = new Promise(resolve => { releaseNext = resolve; });
  await act(async () => releaseFirst());
  await advance(100);
  expect(footer(root)).toContain("Updating…");
  expect(ids(root)[0]).toBe("T102");
  expect(ids(root)).not.toContain("T30");
  expect(within(root).queryByText("From the provisional tail")).toBeTruthy();

  await act(async () => releaseNext());
  await advance(6000);
  expect(footer(root)).toContain("100 of 100 · Could not refresh.");
  expect(ids(root)).toEqual(verified);
  expect(within(root).queryByText("From the provisional tail")).toBeNull();
  const reads = server.calls.length;
  await advance(30_000);
  expect(server.calls).toHaveLength(reads);
});

it("shows an overtaken Show more pass provisionally without settling the expansion", async () => {
  const { adapter, server, mount, invalidate } = setup(100, "group=ready&sort=id");
  const read = adapter.tasks;
  let release!: () => void;
  let gate = new Promise<void>(resolve => { release = resolve; });
  adapter.tasks = async (query, signal) => {
    if (query?.before) await gate;
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  server.rows[29]!.state = "building";
  server.rows.push(task(101));
  invalidate();
  await advance(100);
  expect(ids(root)[0]).toBe("T101");
  // The original head plus its continuation yield 99 against 100. Hold the successor.
  gate = new Promise(() => {});
  await act(async () => release());
  await advance(100);
  expect(ids(root)).toEqual(server.rows.filter(row => row.state === "ready").reverse().map(row => row.id));
  expect(footer(root)).toBe("100 of 100 · Updating…");
  expect(within(root).getByRole("button", { name: "Loading…" }).getAttribute("aria-disabled")).toBe("true");
});

it("keeps Show more usable during repair and reconciles the requested depth", async () => {
  const { adapter, server, mount, invalidate } = setup(180);
  const read = adapter.tasks;
  let delay = 0;
  adapter.tasks = async (query, signal) => {
    if (delay && query?.before) await new Promise((resolve) => setTimeout(resolve, delay));
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  delay = 3000;
  server.rows.push(task(181));
  invalidate();
  await advance(2200);
  expect(footer(root)).toContain("Updating…");
  const button = within(root).getByRole("button", { name: "Show more" });
  button.focus();
  fireEvent.click(button);
  expect(button.getAttribute("aria-disabled")).toBe("true");
  server.rows.push(task(182));
  invalidate();
  await advance(200);
  expect(ids(root)[0]).toBe("T182");
  expect(document.activeElement).toBe(button);
  await advance(16_000);
  expect(footer(root)).toBe("150 of 182");
  expect(ids(root)).toHaveLength(150);
});

it.each(["id", "updated", "created"])("drops a proven group departure and retains the tail in %s order", async (sort) => {
  const { adapter, server, mount, invalidate } = setup(100, `group=ready&sort=${sort}`);
  const read = adapter.tasks;
  let hold = false;
  adapter.tasks = async (query, signal) => {
    if (hold && query?.before) await new Promise(() => {});
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  hold = true;
  server.rows[98]!.state = "building";
  invalidate();
  await advance(2200);
  expect(ids(root)).toEqual(server.rows.filter(row => row.state === "ready").reverse().map(row => row.id));
  expect(footer(root)).toBe("99 of 99 · Updating…");
});

it("retains evidence of a departure across queued heads until the task reappears", async () => {
  const { adapter, server, mount, invalidate } = setup(100, "group=ready");
  const read = adapter.tasks;
  let blocked = false;
  adapter.tasks = async (query, signal) => {
    if (query?.before && blocked) await new Promise(() => {});
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  blocked = true;
  server.rows[94]!.state = "building";
  invalidate();
  await advance(100);
  expect(ids(root)).not.toContain("T95");
  // T95 is now below the visible head boundary. The pending pass still holds its old Ready row.
  server.rows.push(...Array.from({ length: 55 }, (_, i) => task(101 + i)));
  invalidate();
  await advance(2000);
  expect(ids(root)[0]).toBe("T155");
  expect(ids(root)).not.toContain("T95");
  server.rows[94]!.state = "ready";
  server.rows[94]!.latest_event_at = new Date().toISOString();
  invalidate();
  await advance(2000);
  expect(ids(root)[0]).toBe("T95");
  expect(ids(root).filter(id => id === "T95")).toHaveLength(1);
});

it.each(["success", "failure"])("reserves the loaded depth only while Updating… (replacement %s)", async result => {
  const { adapter, server, mount, invalidate } = setup(180, "group=ready&sort=id");
  server.rows[0]!.state = "building";
  const read = adapter.tasks;
  let gate: Promise<void> | undefined;
  adapter.tasks = async (query, signal) => {
    if (query?.before) await gate;
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  more(root);
  await advance(25);
  expect(footer(root)).toBe("100 of 179");
  let release!: () => void;
  gate = new Promise((resolve) => { release = resolve; });
  server.rows[178]!.state = "building";
  server.rows[0]!.state = "ready";
  invalidate();
  await advance(100);
  expect(ids(root)).not.toContain("T179");
  expect(footer(root)).toBe("99 of 179 · Updating…");
  expect(root.querySelectorAll(".at-list > li")).toHaveLength(100);
  expect(root.querySelectorAll("[data-skeleton]")).toHaveLength(1);
  if (result === "failure") server.fail("next");
  await act(async () => release());
  if (result === "failure") {
    await advance(100);
    expect(footer(root)).toContain("Could not refresh.");
    expect(footer(root)).not.toContain("Updating…");
    expect(root.querySelectorAll("[data-skeleton]")).toHaveLength(0);
    fireEvent.click(within(root).getByRole("button", { name: "Retry" }));
  }
  await advance(1500);
  expect(footer(root)).toBe("100 of 179");
  expect(ids(root).at(-1)).toBe("T80");
  expect(root.querySelectorAll("[data-skeleton]")).toHaveLength(0);
});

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
  useTasks(tasksRead("test", { ...DEFAULT_QUERY, sort: "id" }, cursor));
  return null;
}

function SharedReads() {
  const head = useTasks(tasksRead("test", { ...DEFAULT_QUERY, sort: "id" }));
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
  const makeReports = vi.spyOn(pageReports, "createPageReports");
  const { adapter, mount, server, invalidate } = setup(101);
  const read = adapter.tasks;
  let gate: Promise<void> | undefined;
  adapter.tasks = async (query, signal) => {
    if (query?.before) await gate;
    return read(query, signal);
  };
  const root = mount().container;
  await advance(25);
  for (let page = 1; page < 3; page++) {
    more(root);
    await advance(25);
  }
  const reports = makeReports.mock.results[0]!.value;
  const oldCursors = [...reports.live.keys()];
  expect(oldCursors).toHaveLength(2);

  // An unchanged head boundary forces a generation reread and populates the actual ID history.
  let release!: () => void;
  gate = new Promise((resolve) => { release = resolve; });
  server.rows[0]!.title = "Reread this page";
  invalidate();
  await advance(200);
  expect([...reports.previousIds.keys()]).toEqual(oldCursors);
  expect([...reports.previousIds.values()].flat()).toHaveLength(51);

  server.rows.push(task(102));
  invalidate();
  await advance(1500);
  await act(async () => release());
  await advance(2000);
  for (let id = 103; id <= 126; id++) {
    server.rows.push(task(id));
    invalidate();
    await advance(1000);
  }
  await advance(3000);
  expect(footer(root)).toBe("126 of 126");
  expect(reports.live.size).toBe(2);
  expect(oldCursors.some(cursor => reports.live.has(cursor))).toBe(false);
  expect(reports.prefix.size).toBe(0);
  expect(reports.previousIds.size).toBe(0);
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
