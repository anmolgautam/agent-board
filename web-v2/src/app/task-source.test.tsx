// @vitest-environment happy-dom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BoardEvent, TaskSnapshot } from "../features/task/types";
import { ApiError, createFixtureAdapter, DataProvider, type PublicEvent, type ReadAdapter } from "../data";
import { TaskData, type TaskState } from "./task-source";

afterEach(cleanup);

const down = (status: number) => new ApiError(status, status === 401 ? "unauthorized" : status === 404 ? "not_found" : "unavailable", "The read request failed.");

/** Mounts TaskData and exposes the latest state it handed to its children. */
function mount(adapter: ReadAdapter, taskId: string, onUnauthorized?: () => void) {
  const box: { state: TaskState | null; mounted: number } = { state: null, mounted: 0 };
  const tree = (id: string): ReactNode =>
    createElement(DataProvider, {
      adapter,
      onUnauthorized,
      children: createElement(TaskData, { taskId: id, children: (state: TaskState) => { box.state = state; return null; } }),
    });
  const view = render(tree(taskId));
  return { box, rerender: (id: string) => view.rerender(tree(id)) };
}

/** Make every cached read dirty, as a tab returning to the foreground does. */
function refreshAll(): void {
  const set = (value: "hidden" | "visible") => Object.defineProperty(document, "visibilityState", { configurable: true, get: () => value });
  act(() => { set("hidden"); document.dispatchEvent(new Event("visibilitychange")); });
  act(() => { set("visible"); document.dispatchEvent(new Event("visibilitychange")); });
}

describe("task data over the data layer", () => {
  it("is ready with the detail and every event, oldest first, in the story's shape", async () => {
    const adapter = createFixtureAdapter();
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    const snapshot = await box.state?.source.load("T71");
    expect(snapshot?.detail).toMatchObject({ id: "T71", state: "passed_review" });
    expect(snapshot?.task).toMatchObject({ id: "T71", title: "Bind the window after an ordinary join" });
    expect(snapshot?.events.map((event) => event.id)).toEqual(["e-2", "e-3", "e-4", "e-5", "e-6", "e-7", "e-8", "e-9", "e-10", "e-11", "e-12"]);
    expect(snapshot?.events[0]).toMatchObject({ type: "created", author: "observer" });
    expect(snapshot?.signals).toEqual([]);
  });

  it("notices when a history is longer than the page cap", async () => {
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = {
      ...base,
      thread: async (id, query, signal) => base.thread(id, { ...query, limit: 1 }, signal),
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"), { timeout: 8000 });
    expect(box.state?.truncated).toBe(true);
    expect(screen.getByText(/older events aren't shown/i)).toBeTruthy();
    const snapshot = await box.state?.source.load("T71");
    expect(snapshot?.events).toHaveLength(10);
  });

  it("does not claim a truncation when the whole history fits", async () => {
    const { box } = mount(createFixtureAdapter(), "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    expect(box.state?.truncated).toBe(false);
    expect(screen.queryByText(/older events aren't shown/i)).toBeNull();
  });

  it("follows older pages through the same cached reads until the history ends", async () => {
    const base = createFixtureAdapter();
    const detailCalls: string[] = [];
    const adapter: ReadAdapter = {
      ...base,
      taskDetail: async (id, signal) => { detailCalls.push(id); return base.taskDetail(id, signal); },
      thread: async (id, query, signal) => base.thread(id, { ...query, limit: 4 }, signal),
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"), { timeout: 8000 });
    const snapshot = await box.state?.source.load("T71");
    expect(snapshot?.events).toHaveLength(11);
    expect(snapshot?.events[0]?.id).toBe("e-2");
    expect(detailCalls).toEqual(["T71"]);
  });

  it("only the detail endpoint's 404 means the task is missing", async () => {
    const base = createFixtureAdapter();
    const missing = mount(base, "T404");
    await waitFor(() => expect(missing.box.state?.phase).toBe("missing"));
    cleanup();
    const adapter: ReadAdapter = { ...base, thread: async () => { throw down(404); } };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("error"));
    expect(box.state?.error?.status).toBe(404);
  });

  it("a failed first history page is an error, and Retry repeats only that read", async () => {
    const base = createFixtureAdapter();
    let fail = true;
    const calls = { detail: 0, thread: 0 };
    const adapter: ReadAdapter = {
      ...base,
      taskDetail: async (id, signal) => { calls.detail += 1; return base.taskDetail(id, signal); },
      thread: async (id, query, signal) => { calls.thread += 1; if (fail) throw down(503); return base.thread(id, query, signal); },
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("error"));
    expect(box.state?.error?.status).toBe(503);
    expect(calls.detail).toBe(1);
    const threadBefore = calls.thread;
    fail = false;
    act(() => box.state?.retry());
    await waitFor(() => expect(box.state?.phase).toBe("ready"), { timeout: 6000 });
    expect(calls.detail).toBe(1);
    expect(calls.thread).toBe(threadBefore + 1);
  });

  it("a failure on an older page is an error, and a 401 there goes to the provider's sign-in path", async () => {
    const base = createFixtureAdapter();
    const older = (status: number): ReadAdapter => ({
      ...base,
      thread: async (id, query, signal) => {
        if (query?.before !== undefined) throw down(status);
        return base.thread(id, { ...query, limit: 4 }, signal);
      },
    });
    const first = mount(older(503), "T71");
    await waitFor(() => expect(first.box.state?.phase).toBe("error"));
    cleanup();
    const unauthorized = vi.fn();
    const second = mount(older(401), "T71", unauthorized);
    await waitFor(() => expect(unauthorized).toHaveBeenCalled());
    await waitFor(() => expect(second.box.state?.phase).toBe("unauthorized"));
  });

  it("a late failure of an abandoned task never replaces the newer success", async () => {
    const base = createFixtureAdapter();
    let calls = 0;
    let rejectFirst: (error: ApiError) => void = () => undefined;
    const adapter: ReadAdapter = {
      ...base,
      thread: (id, query, signal) => {
        if (id === "T71" && ++calls === 1) return new Promise((_resolve, reject) => { rejectFirst = reject; });
        return base.thread(id, query, signal);
      },
    };
    const { box, rerender } = mount(adapter, "T71");
    rerender("T91");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    rerender("T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    await act(async () => { rejectFirst(down(503)); });
    expect(box.state?.phase).toBe("ready");
    expect(box.state?.error).toBeNull();
  });

  it("delivers a new event and a fresh detail to a subscriber after a refresh", async () => {
    const base = createFixtureAdapter();
    const extra: PublicEvent = { id: "e-99", created_at: "2026-08-01T00:01:00Z", board: "board", task_id: "T71", author: "codex-a", cause_id: null, type: "post", payload: { text: "One more thing." } };
    let more = false;
    const adapter: ReadAdapter = {
      ...base,
      thread: async (id, query, signal) => {
        const page = await base.thread(id, query, signal);
        return more && query?.before === undefined ? { ...page, items: [...page.items, extra] } : page;
      },
      taskDetail: async (id, signal) => ({ ...(await base.taskDetail(id, signal)), latest_event_id: more ? "e-99" : "e-12" }),
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    const updates: { events?: BoardEvent[]; detailEvent?: string | null }[] = [];
    const stop = box.state!.source.subscribe("T71", (update) => updates.push({ events: update.events, detailEvent: update.detail?.latest_event_id }));
    more = true;
    refreshAll();
    await waitFor(() => expect(updates.some((update) => update.events?.some((event) => event.id === "e-99"))).toBe(true), { timeout: 5000 });
    expect(updates.some((update) => update.detailEvent === "e-99")).toBe(true);
    stop();
  });

  it("a failed refresh keeps the story and shows a visible error", async () => {
    const base = createFixtureAdapter();
    let fail = false;
    const adapter: ReadAdapter = { ...base, thread: async (id, query, signal) => { if (fail) throw down(503); return base.thread(id, query, signal); } };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    expect(box.state?.refreshError).toBeNull();
    fail = true;
    refreshAll();
    await waitFor(() => expect(box.state?.refreshError?.status).toBe(503), { timeout: 5000 });
    expect(box.state?.phase).toBe("ready");
    const snapshot = await box.state?.source.load("T71");
    expect(snapshot?.events).toHaveLength(11);
  });

  it("a failed refresh of an older page keeps the story, reports it, and Retry repeats only the failed reads", async () => {
    const base = createFixtureAdapter();
    let fail = false;
    const calls = { detail: 0, newest: 0, older: 0 };
    const adapter: ReadAdapter = {
      ...base,
      taskDetail: async (id, signal) => { calls.detail += 1; return base.taskDetail(id, signal); },
      thread: async (id, query, signal) => {
        if (query?.before === undefined) calls.newest += 1;
        else { calls.older += 1; if (fail) throw down(503); }
        return base.thread(id, { ...query, limit: 4 }, signal);
      },
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"), { timeout: 8000 });
    fail = true;
    refreshAll();
    await waitFor(() => expect(box.state?.refreshError?.status).toBe(503), { timeout: 5000 });
    expect(box.state?.phase).toBe("ready");
    expect((await box.state?.source.load("T71"))?.events).toHaveLength(11);
    fail = false;
    const before = { ...calls };
    act(() => box.state?.retry());
    await waitFor(() => expect(box.state?.refreshError).toBeNull(), { timeout: 8000 });
    expect(calls.detail).toBe(before.detail);
    expect(calls.newest).toBe(before.newest);
    expect(calls.older).toBe(before.older + 2);
  }, 20000);

  it("a second Retry while the first is in flight asks for nothing more, and says it is retrying", async () => {
    const base = createFixtureAdapter();
    let mode: "ok" | "fail" | "hold" = "ok";
    let release: () => void = () => undefined;
    let newest = 0;
    const adapter: ReadAdapter = {
      ...base,
      thread: async (id, query, signal) => {
        newest += 1;
        if (mode === "fail") throw down(503);
        if (mode === "hold") await new Promise<void>((resolve) => { release = resolve; });
        return base.thread(id, query, signal);
      },
    };
    const { box } = mount(adapter, "T71");
    await waitFor(() => expect(box.state?.phase).toBe("ready"));
    mode = "fail";
    refreshAll();
    await waitFor(() => expect(box.state?.refreshError?.status).toBe(503), { timeout: 5000 });
    mode = "hold";
    const before = newest;
    act(() => box.state?.retry());
    expect(box.state?.retrying).toBe(true);
    await waitFor(() => expect(newest).toBe(before + 1), { timeout: 5000 });
    act(() => box.state?.retry());
    mode = "ok";
    await act(async () => { release(); });
    await waitFor(() => expect(box.state?.refreshError).toBeNull());
    expect(box.state?.retrying).toBe(false);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1500)); });
    expect(newest).toBe(before + 1);
  }, 20000);

  it("is never ready with a gap while the newest page's cursor moves, and the story ends with every event", async () => {
    const { adapter, add } = keysetThread(createFixtureAdapter(), 10);
    const published: Promise<TaskSnapshot | null>[] = [];
    const story: string[] = [];
    const gaps: string[][] = [];
    const check = (ids: string[]) => { if (!contiguous(ids)) gaps.push([...ids]); };
    let subscribed = false;
    const left: string[] = [];
    const box: { state: TaskState | null } = { state: null };
    render(createElement(DataProvider, {
      adapter,
      children: createElement(TaskData, {
        taskId: "T71",
        children: (state: TaskState) => {
          if (box.state?.phase === "ready" && state.phase !== "ready") left.push(state.phase);
          box.state = state;
          if (state.phase === "ready") published.push(state.source.load("T71"));
          return null;
        },
      }),
    }));
    await waitFor(() => expect(box.state?.phase).toBe("ready"), { timeout: 8000 });
    const first = await box.state!.source.load("T71");
    story.push(...(first?.events.map((event) => event.id) ?? []));
    box.state!.source.subscribe("T71", (update) => {
      for (const event of update.events ?? []) if (!story.includes(event.id)) story.push(event.id);
      check(story);
    });
    subscribed = true;
    for (const count of [1, 6]) {
      const target = add(count);
      refreshAll();
      await waitFor(() => expect(story.at(-1)).toBe(target), { timeout: 8000 });
    }
    expect(subscribed).toBe(true);
    for (const snapshot of await Promise.all(published)) check(snapshot?.events.map((event) => event.id) ?? []);
    expect(gaps).toEqual([]);
    expect(left).toEqual([]);
    expect(story).toEqual(Array.from({ length: 17 }, (_, index) => `e-${index + 1}`));
  }, 20000);
});

/** True when the ids are e-1, e-2, … with nothing missing. */
function contiguous(ids: string[]): boolean {
  return ids.every((id, index) => id === `e-${index + 1}`);
}

/**
 * A thread with keyset cursors, as the real API pages it: a page is the four events before a cursor, so the
 * newest page and every cursor behind it move when an event arrives. `add` appends events and returns the newest id.
 */
function keysetThread(base: ReadAdapter, initial: number) {
  const events: PublicEvent[] = [];
  const add = (count: number): string => {
    for (let index = 0; index < count; index++) {
      const n = events.length + 1;
      events.push({ id: `e-${n}`, created_at: new Date(Date.UTC(2026, 7, 1, 0, n)).toISOString(), board: "board", task_id: "T71", author: "codex-a", cause_id: null, type: "post", payload: { text: `Event ${n}.` } });
    }
    return `e-${events.length}`;
  };
  add(initial);
  const adapter: ReadAdapter = {
    ...base,
    taskDetail: async (id, signal) => ({ ...(await base.taskDetail(id, signal)), latest_event_id: `e-${events.length}` }),
    thread: async (_id, query) => {
      const before = query?.before === undefined ? Infinity : Number(query.before.slice("before:".length));
      const older = events.filter((_event, index) => index + 1 < before);
      const items = older.slice(-4);
      const oldest = Number(items[0]?.id.slice(2));
      return { items: structuredClone(items), next_cursor: older.length > items.length ? `before:${oldest}` : null };
    },
  };
  return { adapter, add };
}
