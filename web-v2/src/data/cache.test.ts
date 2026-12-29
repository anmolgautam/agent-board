import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "./adapters";
import { createDataCache } from "./cache";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const resource = (key: string, load: () => Promise<number>) => ({ key, kind: "tasks" as const, load });
const frame = (id: number) => ({ id: `e-${id}`, board: "board", taskId: null, kinds: ["tasks"] as const });

it("coalesces bursts across resources, including a dirty request in flight", async () => {
  const cache = createDataCache();
  let resolve!: (value: number) => void;
  const first = vi.fn()
    .mockResolvedValueOnce(1)
    .mockImplementationOnce(() => new Promise<number>((done) => { resolve = done; }))
    .mockResolvedValue(3);
  const second = vi.fn(async () => 1);
  const stopFirst = cache.subscribe(resource("a", first), () => {});
  const stopSecond = cache.subscribe(resource("b", second), () => {});
  await vi.advanceTimersByTimeAsync(0);
  for (let id = 1; id <= 20; id++) {
    cache.invalidate(frame(id));
    await vi.advanceTimersByTimeAsync(100);
  }
  expect(first).toHaveBeenCalledTimes(2);
  expect(second).toHaveBeenCalledTimes(3);
  resolve(2);
  await vi.advanceTimersByTimeAsync(999);
  expect(first).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(first).toHaveBeenCalledTimes(3);
  stopFirst();
  stopSecond();
  cache.dispose();
});

it("ignores old and foreign broadcasts and defers hidden refreshes", async () => {
  const cache = createDataCache();
  const load = vi.fn(async () => 1);
  const scoped = { ...resource("a", load), board: "board", watermark: () => "e-10" };
  cache.subscribe(scoped, () => {});
  await vi.advanceTimersByTimeAsync(0);
  cache.invalidate(frame(10));
  cache.invalidate({ ...frame(11), board: "other" });
  await vi.advanceTimersByTimeAsync(1000);
  expect(load).toHaveBeenCalledTimes(1);
  cache.setVisible(false);
  cache.invalidate(frame(11));
  cache.invalidate(frame(11));
  await vi.advanceTimersByTimeAsync(5000);
  expect(load).toHaveBeenCalledTimes(1);
  cache.setVisible(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(load).toHaveBeenCalledTimes(2);
  cache.dispose();
});

it("clears scope synchronously and drops a pre-reset response", async () => {
  const cache = createDataCache();
  let resolve!: (value: number) => void;
  const load = vi.fn()
    .mockImplementationOnce(() => new Promise<number>((done) => { resolve = done; }))
    .mockResolvedValue(2);
  const scoped = resource("a", load);
  cache.subscribe(scoped, () => {});
  cache.reset();
  resolve(1);
  await vi.advanceTimersByTimeAsync(0);
  expect(cache.snapshot(scoped).data).toBe(2);
  cache.dispose();
});

it("retains one dirty marker through a 503 retry and obeys its deadline", async () => {
  const cache = createDataCache();
  const load = vi.fn().mockRejectedValueOnce(new ApiError(503, "busy", "Try again.", 3000)).mockResolvedValue(2);
  const scoped = resource("a", load);
  cache.subscribe(scoped, () => {});
  await vi.advanceTimersByTimeAsync(0);
  cache.invalidate(frame(1));
  cache.invalidate(frame(2));
  await vi.advanceTimersByTimeAsync(2999);
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(load).toHaveBeenCalledTimes(2);
  expect(cache.snapshot(scoped).data).toBe(2);
  cache.dispose();
});

it("makes progress on every dirty resource during sustained invalidations", async () => {
  const cache = createDataCache();
  const first = vi.fn(async () => 1);
  const second = vi.fn(async () => 1);
  cache.subscribe(resource("a", first), () => {});
  cache.subscribe(resource("b", second), () => {});
  await vi.advanceTimersByTimeAsync(0);
  for (let id = 1; id <= 30; id++) {
    cache.invalidate(frame(id));
    await vi.advanceTimersByTimeAsync(100);
  }
  expect(second).toHaveBeenCalledTimes(3);
  expect(first).toHaveBeenCalledTimes(3);
  cache.dispose();
});

it("keeps other resources stale while refetching on generation change", async () => {
  const cache = createDataCache();
  const overview = { ...resource("overview", vi.fn().mockResolvedValueOnce(1).mockResolvedValue(2)), generation: String };
  const tasks = resource("tasks", vi.fn(async () => 5));
  cache.subscribe(overview, () => {});
  cache.subscribe(tasks, () => {});
  await vi.advanceTimersByTimeAsync(0);
  expect(cache.snapshot(tasks).data).toBe(5);
  cache.refresh("overview");
  await vi.advanceTimersByTimeAsync(0);
  expect(cache.snapshot(overview).data).toBe(2);
  expect(cache.snapshot(tasks)).toMatchObject({ data: 5, stale: true });
  await vi.advanceTimersByTimeAsync(1000);
  expect(cache.snapshot(tasks).data).toBe(5);
  cache.dispose();
});

it("retries the pending event after a connection failure and repeated 503s", async () => {
  const cache = createDataCache();
  const load = vi.fn().mockResolvedValueOnce(1)
    .mockRejectedValueOnce(new ApiError(0, "connection_error", "Offline."))
    .mockRejectedValueOnce(new ApiError(503, "busy", "Busy.", 5000))
    .mockRejectedValueOnce(new ApiError(503, "busy", "Busy.", 3000))
    .mockResolvedValue(2);
  const scoped = resource("a", load);
  cache.subscribe(scoped, () => {});
  await vi.advanceTimersByTimeAsync(0);
  cache.invalidate(frame(40));
  await vi.advanceTimersByTimeAsync(0);
  expect(load).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(2000);
  expect(load).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(4999);
  expect(load).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(1);
  expect(load).toHaveBeenCalledTimes(4);
  await vi.advanceTimersByTimeAsync(8000);
  expect(load).toHaveBeenCalledTimes(5);
  expect(cache.snapshot(scoped).data).toBe(2);
  cache.dispose();
});

it("keeps every panel visible and revalidates the selected task first on reset", async () => {
  const cache = createDataCache();
  const boards = { ...resource("boards", vi.fn().mockResolvedValueOnce(1).mockResolvedValue(2)), kind: "boards" as const };
  const low = Array.from({ length: 5 }, (_, i) => resource(String(i), vi.fn().mockResolvedValue(1)));
  const task = { ...resource("task", vi.fn().mockResolvedValueOnce(3).mockResolvedValue(4)), kind: "task" as const };
  const panels = [boards, ...low, task];
  panels.forEach((panel) => cache.subscribe(panel, () => {}));
  await vi.advanceTimersByTimeAsync(0);
  cache.reset();
  expect(panels.every((panel) => cache.snapshot(panel).stale)).toBe(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(cache.snapshot(task)).toMatchObject({ data: 4, status: "success" });
  expect(cache.snapshot(task).stale).not.toBe(true);
  expect(cache.snapshot(boards)).toMatchObject({ data: 1, stale: true });
  await vi.advanceTimersByTimeAsync(1000);
  expect(cache.snapshot(boards).data).toBe(2);
  cache.dispose();
});

it("invalidates the board switcher with an overview frame", async () => {
  const cache = createDataCache();
  const load = vi.fn(async () => 1);
  cache.subscribe({ ...resource("boards", load), kind: "boards" }, () => {});
  await vi.advanceTimersByTimeAsync(0);
  cache.invalidate({ ...frame(20), kinds: ["overview"] });
  await vi.advanceTimersByTimeAsync(0);
  expect(load).toHaveBeenCalledTimes(2);
  cache.dispose();
});

it("refreshes the open thread promptly while still visiting dirty board lists", async () => {
  const cache = createDataCache();
  const calls: string[] = [];
  for (const key of ["ready", "claimed", "review", "done", "discussion"]) {
    const kind = key === "discussion" ? "thread" as const : "tasks" as const;
    cache.subscribe({ key, kind, taskId: kind === "thread" ? "T9" : undefined,
      load: async () => { calls.push(key); return 1; } }, () => {});
  }
  await vi.advanceTimersByTimeAsync(0);
  calls.length = 0;
  const change = (id: number) => cache.invalidate({ id: "e-" + id, board: "board", taskId: "T9", kinds: ["tasks", "thread"] });
  change(1);
  await vi.advanceTimersByTimeAsync(0);
  expect(calls).toEqual(["discussion"]);
  change(2);
  await vi.advanceTimersByTimeAsync(1000);
  expect(calls).toEqual(["discussion", "ready"]);
  cache.dispose();
});

it("says when the kept data was read, also after a failed refresh", async () => {
  vi.setSystemTime(new Date("2026-12-28T14:05:00Z"));
  const cache = createDataCache();
  const load = vi.fn().mockResolvedValueOnce(1).mockRejectedValue(new ApiError(503, "unavailable", "down"));
  const rows = resource("a", load);
  cache.subscribe(rows, () => {});
  await vi.advanceTimersByTimeAsync(0);
  const read = Date.now();
  expect(cache.snapshot(rows).updatedAt).toBe(read);
  await vi.advanceTimersByTimeAsync(60_000);
  cache.refresh("a");
  await vi.advanceTimersByTimeAsync(0);
  expect(cache.snapshot(rows)).toMatchObject({ status: "error", data: 1, updatedAt: read });
  cache.dispose();
});

it("a presence poll also reads what changes without an event, and nothing else", async () => {
  const cache = createDataCache();
  const [lane, tasks, presence] = [vi.fn(async () => 1), vi.fn(async () => 1), vi.fn(async () => 1)];
  cache.subscribe({ ...resource("lane", lane), polled: true }, () => {});
  cache.subscribe(resource("tasks", tasks), () => {});
  cache.subscribe({ ...resource("presence", presence), kind: "presence" as const }, () => {});
  await vi.advanceTimersByTimeAsync(0);
  cache.refresh(undefined, "presence");
  await vi.advanceTimersByTimeAsync(5000);
  expect([lane, tasks, presence].map((load) => load.mock.calls.length)).toEqual([2, 1, 2]);
  cache.dispose();
});

it("asks every read that found no server again as soon as one is answered, not after its own long wait", async () => {
  const cache = createDataCache();
  let up = false;
  const read = () => vi.fn(async () => { if (!up) throw new ApiError(0, "connection_error", "Offline."); return 1; });
  const first = read(), second = read();
  cache.subscribe(resource("a", first), () => {});
  cache.subscribe(resource("b", second), () => {});
  // Long enough for both to wait 30 seconds between two tries.
  await vi.advanceTimersByTimeAsync(120_000);
  up = true;
  const waits = [first, second].map((load) => load.mock.calls.length);
  while (cache.snapshot(resource("a", first)).status !== "success" && cache.snapshot(resource("b", second)).status !== "success") await vi.advanceTimersByTimeAsync(500);
  await vi.advanceTimersByTimeAsync(2000);
  expect(cache.snapshot(resource("a", first)).status).toBe("success");
  expect(cache.snapshot(resource("b", second)).status).toBe("success");
  expect([first, second].map((load) => load.mock.calls.length)).toEqual(waits.map((count) => count + 1));
  cache.dispose();
});
