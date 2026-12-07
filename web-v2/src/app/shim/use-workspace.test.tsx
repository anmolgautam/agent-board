// @vitest-environment happy-dom
import { renderHook, waitFor, act } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { ApiError, createFixtureAdapter, DataProvider, useOverview, type ReadAdapter, type TaskPage, type TaskSummary } from "../../data";
import { useWorkspace } from "./use-workspace";

function wrap(adapter: ReadAdapter, onUnauthorized?: () => void) {
  return ({ children }: { children: ReactNode }) => createElement(DataProvider, { adapter, onUnauthorized, children });
}

const group = (data: ReturnType<typeof useWorkspace>["data"], key: string) => data.groups.find((item) => item.key === key);

async function ready(adapter: ReadAdapter, board: string | null, space = "all", onUnauthorized?: () => void) {
  const hook = renderHook(() => useWorkspace(board, space), { wrapper: wrap(adapter, onUnauthorized) });
  await waitFor(() => expect(hook.result.current.status).toBe("ready"));
  return hook;
}

function row(n: number, state: TaskSummary["state"] = "building"): TaskSummary {
  return { id: `T${n}`, board: "board", title: `Task ${n}`, state, builder: "b", reviewer: null, latest_event_id: null, latest_event_at: null };
}

/** A board with `total` building tasks: counts say `total`, the list serves pages of the requested limit. */
function bigBoard(total: number, capped = false): ReadAdapter {
  const base = createFixtureAdapter();
  const all = Array.from({ length: total }, (_, i) => row(total - i));
  return {
    ...base,
    overview: async (board) => {
      const result = await base.overview(board);
      return { ...result, counts: { ...result.counts, building: { count: total, capped } } };
    },
    tasks: async (query) => {
      if (query?.state !== "building") return { items: [], next_cursor: null };
      const limit = query.limit ?? 20;
      const page: TaskPage = { items: all.slice(0, limit), next_cursor: limit < total ? "more" : null };
      return page;
    },
  };
}

describe("useWorkspace over the data layer", () => {
  it("reports loading with an empty workspace before the first read", () => {
    const hook = renderHook(() => useWorkspace("web", "all"), { wrapper: wrap(createFixtureAdapter()) });
    expect(hook.result.current.status).toBe("loading");
    expect(hook.result.current.data.groups).toEqual([]);
  });

  it("opens the first board when none is chosen, and lists every board", async () => {
    const { result } = await ready(createFixtureAdapter(), null);
    expect(result.current.data.board).toEqual({ id: "board", label: "Agent Board", lead: "observer" });
    expect(result.current.data.boards.map((board) => board.id)).toEqual(["board", "web"]);
  });

  it("groups come from the board's states with exact counts and their rows", async () => {
    const { result } = await ready(createFixtureAdapter(), "web");
    const { data } = result.current;
    expect(group(data, "building")).toMatchObject({ count: 1, capped: false, hasMore: false });
    expect(group(data, "building")?.items.map((task) => task.id)).toEqual(["T91"]);
    expect(group(data, "blocked_owner")?.label).toBe("Needs you");
    expect(group(data, "passed_review")).toBeUndefined();
    expect(data.tasks.map((task) => task.id).sort()).toEqual(["T90", "T91"]);
  });

  it("counts come from the board totals, not from the rows that are loaded", async () => {
    const { result } = await ready(bigBoard(9), "board");
    const building = group(result.current.data, "building");
    expect(building?.count).toBe(9);
    expect(building?.items).toHaveLength(5);
    expect(building?.hasMore).toBe(true);
  });

  it("loading more rows keeps the exact count and ends when the rows run out", async () => {
    const { result } = await ready(bigBoard(9), "board");
    act(() => result.current.loadMore("building"));
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(9));
    expect(group(result.current.data, "building")).toMatchObject({ count: 9, hasMore: false });
  });

  it("marks a count the server stopped at its bound, and the open total as a lower bound", async () => {
    const { result } = await ready(bigBoard(9, true), "board");
    expect(group(result.current.data, "building")?.capped).toBe(true);
    expect(result.current.data.spaces[0]).toMatchObject({ id: "all", open: 10, capped: true });
  });

  it("the only space is All spaces, and terminal states do not count as open", async () => {
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = {
      ...base,
      overview: async (board) => {
        const result = await base.overview(board);
        return { ...result, counts: { ...result.counts, done: { count: 40, capped: false } } };
      },
    };
    const { result } = await ready(adapter, "web");
    expect(result.current.data.spaces).toEqual([{ id: "all", name: "All spaces", open: 2, capped: false, unread: false }]);
    expect(group(result.current.data, "done")).toMatchObject({ count: 40, collapsedByDefault: true });
  });

  it("a space the server does not know shows no rows instead of the whole board", async () => {
    const { result } = await ready(createFixtureAdapter(), "web", "web-v2");
    expect(result.current.data.groups).toEqual([]);
    expect(result.current.data.bursts).toEqual([]);
  });

  it("lower-priority groups start collapsed", async () => {
    const { result } = await ready(createFixtureAdapter(), "board");
    expect(group(result.current.data, "passed_review")?.collapsedByDefault).toBe(false);
  });

  it("maps presence to who, quiet, inactive and the active count", async () => {
    const base = createFixtureAdapter();
    const seed = (await base.presence({ board: "board" })).items;
    const at = (name: string, status: (typeof seed)[number]["status"]) => ({ ...seed[0]!, name, status, roles: name === "lead-1" ? ["lead" as const] : [] });
    const adapter: ReadAdapter = {
      ...base,
      presence: async () => ({
        items: [at("lead-1", "waiting"), at("builder-1", "active"), at("quiet-1", "quiet"), at("gone-1", "ended"), at("never-1", "not seen")],
        next_cursor: null,
      }),
    };
    const { result } = await ready(adapter, "board");
    const { data } = result.current;
    expect(data.who.map((entry) => [entry.name, entry.live, entry.waiting, entry.lead])).toEqual([
      ["lead-1", false, true, true],
      ["builder-1", true, false, false],
    ]);
    expect(data.quiet.map((entry) => entry.name)).toEqual(["quiet-1"]);
    expect(data.inactive).toBe(2);
    expect(data.activeCount).toBe(2);
    expect(data.agents.map((agent) => agent.name)).toContain("gone-1");
    expect(data.who[0]?.slot).toBeGreaterThanOrEqual(0);
  });

  it("the needs-you card is the first pending question on a task", async () => {
    const { result } = await ready(createFixtureAdapter(), "web");
    expect(result.current.data.needsYou).toMatchObject({ taskId: "T90", title: "Which board should open first in the workspace?" });
    const none = await ready(createFixtureAdapter(), "board");
    expect(none.result.current.data.needsYou).toBeNull();
  });

  it("folds consecutive activity on one task into a burst, newest first", async () => {
    const { result } = await ready(createFixtureAdapter(), "board");
    const bursts = result.current.data.bursts;
    expect(bursts.map((burst) => [burst.task, burst.events])).toEqual([["T71", 11]]);
    expect(bursts[0]).toMatchObject({ title: "Bind the window after an ordinary join", last: "reviewer-claude-1", kind: "pass", milestone: "Passed" });
    const web = await ready(createFixtureAdapter(), "web");
    expect(web.result.current.data.bursts.map((burst) => [burst.task, burst.events])).toEqual([["T91", 1], ["T90", 2]]);
  });

  it("reports an error when the board cannot be read, and recovers on retry", async () => {
    let fail = true;
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = {
      ...base,
      overview: async (board, signal) => {
        if (fail) throw new ApiError(500, "internal_error", "The read request failed.");
        return base.overview(board, signal);
      },
    };
    const hook = renderHook(() => useWorkspace("web", "all"), { wrapper: wrap(adapter) });
    await waitFor(() => expect(hook.result.current.status).toBe("error"));
    expect(hook.result.current.error?.status).toBe(500);
    fail = false;
    act(() => hook.result.current.retry());
    await waitFor(() => expect(hook.result.current.status).toBe("ready"), { timeout: 4000 });
  });

  it("a failed group read is an unavailable group, never an empty one, and Retry reloads it", async () => {
    let down = true;
    const base = bigBoard(3);
    const adapter: ReadAdapter = {
      ...base,
      tasks: async (query, signal) => (down && query?.state === "building" ? Promise.reject(new ApiError(503, "unavailable", "The read request failed.")) : base.tasks(query, signal)),
    };
    const { result } = await ready(adapter, "board");
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Building", status: "error" })));
    expect(group(result.current.data, "building")).toBeUndefined();
    down = false;
    act(() => result.current.issues.find((issue) => issue.key === "building")?.retry());
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(3), { timeout: 5000 });
    expect(result.current.issues).toEqual([]);
  });

  it("a group read still in flight is reported as loading, not as an empty group", async () => {
    const base = bigBoard(3);
    const adapter: ReadAdapter = { ...base, tasks: () => new Promise<TaskPage>(() => undefined) };
    const { result } = await ready(adapter, "board");
    expect(group(result.current.data, "building")).toBeUndefined();
    expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Building", status: "loading" }));
  });

  it("reports activity, who is here and needs-you reads that fail or are pending", async () => {
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = {
      ...base,
      activity: async () => { throw new ApiError(503, "unavailable", "The read request failed."); },
      presence: () => new Promise(() => undefined),
    };
    const { result } = await ready(adapter, "web");
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Activity", status: "error" })));
    expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Who is here", status: "loading" }));
    expect(result.current.issues.map((issue) => issue.label)).not.toContain("Needs you");
  });

  it("keeps the rows already shown while a larger page loads", async () => {
    const base = bigBoard(9);
    const gate: { open: () => void } = { open: () => undefined };
    const wait = new Promise<void>((resolve) => { gate.open = resolve; });
    const adapter: ReadAdapter = { ...base, tasks: async (query, signal) => { if ((query?.limit ?? 0) > 5) await wait; return base.tasks(query, signal); } };
    const { result } = await ready(adapter, "board");
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(5));
    act(() => result.current.loadMore("building"));
    expect(group(result.current.data, "building")?.items).toHaveLength(5);
    gate.open();
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(9));
  });

  it("a failed group read shows its error even when the overview count is zero", async () => {
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = { ...base, tasks: async (query, signal) => (query?.state === "fixing" ? Promise.reject(new ApiError(503, "unavailable", "x")) : base.tasks(query, signal)) };
    const { result } = await ready(adapter, "board");
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Fixing", status: "error" })));
  });

  it("a failed larger page keeps the rows already shown and adds an error", async () => {
    const base = bigBoard(9);
    const adapter: ReadAdapter = { ...base, tasks: async (query, signal) => ((query?.limit ?? 0) > 5 ? Promise.reject(new ApiError(503, "unavailable", "x")) : base.tasks(query, signal)) };
    const { result } = await ready(adapter, "board");
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(5));
    act(() => result.current.loadMore("building"));
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ label: "Building", status: "error" })));
    expect(group(result.current.data, "building")?.items).toHaveLength(5);
  });

  it("retained rows are dropped when sign-in is lost", async () => {
    const base = bigBoard(9);
    const unauthorized = vi.fn();
    const adapter: ReadAdapter = { ...base, tasks: async (query, signal) => ((query?.limit ?? 0) > 5 ? Promise.reject(new ApiError(401, "unauthorized", "x")) : base.tasks(query, signal)) };
    const { result } = await ready(adapter, "board", "all", unauthorized);
    await waitFor(() => expect(group(result.current.data, "building")?.items).toHaveLength(5));
    act(() => result.current.loadMore("building"));
    await waitFor(() => expect(unauthorized).toHaveBeenCalled());
    await waitFor(() => expect(group(result.current.data, "building")).toBeUndefined());
  });

  it("Retry repeats only the reads that failed", async () => {
    const base = createFixtureAdapter();
    let down = true;
    const calls = { overview: 0, presence: 0, activity: 0 };
    const adapter: ReadAdapter = {
      ...base,
      overview: async (board, signal) => { calls.overview += 1; return base.overview(board, signal); },
      presence: async (query, signal) => { calls.presence += 1; return base.presence(query, signal); },
      activity: async (query, signal) => { calls.activity += 1; if (down) throw new ApiError(503, "unavailable", "x"); return base.activity(query, signal); },
    };
    const { result } = await ready(adapter, "web");
    await waitFor(() => expect(result.current.issues.map((issue) => issue.label)).toEqual(["Activity"]));
    const before = { ...calls };
    down = false;
    act(() => result.current.issues.find((issue) => issue.key === "activity")?.retry());
    await waitFor(() => expect(result.current.issues).toEqual([]), { timeout: 6000 });
    expect(calls.overview).toBe(before.overview);
    expect(calls.presence).toBe(before.presence);
    expect(calls.activity).toBe(before.activity + 1);
  });

  it("names which column shows each unavailable read", async () => {
    const base = createFixtureAdapter();
    const adapter: ReadAdapter = { ...base, presence: () => new Promise(() => undefined), activity: () => new Promise(() => undefined) };
    const { result } = await ready(adapter, "web");
    const scope = (label: string) => result.current.issues.find((issue) => issue.label === label)?.scope;
    expect(scope("Who is here")).toBe("rail");
    expect(scope("Activity")).toBe("centre");
  });

  it("a failed overview refresh keeps the counts and is reported as a stale read with its own Retry", async () => {
    const base = createFixtureAdapter();
    let down = false;
    let overviews = 0;
    const adapter: ReadAdapter = {
      ...base,
      overview: async (board, signal) => { overviews += 1; if (down) throw new ApiError(422, "invalid_input", "x"); return base.overview(board, signal); },
    };
    const { result } = renderHook(() => ({
      ...useWorkspace("web", "all"),
      refreshOverview: useOverview("web").refresh,
    }), { wrapper: wrap(adapter) });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    down = true;
    act(() => result.current.refreshOverview());
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ key: "overview", status: "error", stale: true, scope: "centre" })));
    expect(result.current.status).toBe("ready");
    expect(group(result.current.data, "building")?.count).toBe(1);
    const before = overviews;
    down = false;
    act(() => result.current.issues.find((issue) => issue.key === "overview")?.retry());
    expect(result.current.issues.find((issue) => issue.key === "overview")?.retrying).toBe(true);
    act(() => result.current.issues.find((issue) => issue.key === "overview")?.retry());
    await waitFor(() => expect(result.current.issues).toEqual([]), { timeout: 4000 });
    expect(overviews).toBe(before + 1);
  });

  it("a failed board-list refresh is reported even when the URL names no board", async () => {
    const base = createFixtureAdapter();
    let down = false;
    const adapter: ReadAdapter = { ...base, boards: async (query, signal) => { if (down) throw new ApiError(422, "invalid_input", "x"); return base.boards(query, signal); } };
    const { result } = await ready(adapter, null);
    down = true;
    refreshAll();
    await waitFor(() => expect(result.current.issues).toContainEqual(expect.objectContaining({ key: "boards", status: "error", stale: true, scope: "rail" })));
    expect(result.current.data.board.id).toBe("board");
  });

  it("the board-level Retry repeats only the board list and the overview", { timeout: 10000 }, async () => {
    const base = createFixtureAdapter();
    let down = true;
    const calls = { overview: 0, activity: 0 };
    const adapter: ReadAdapter = {
      ...base,
      overview: async (board, signal) => { calls.overview += 1; if (down) throw new ApiError(422, "invalid_input", "x"); return base.overview(board, signal); },
      activity: async () => { calls.activity += 1; throw new ApiError(422, "invalid_input", "x"); },
    };
    const hook = renderHook(() => useWorkspace("web", "all"), { wrapper: wrap(adapter) });
    await waitFor(() => expect(hook.result.current.status).toBe("error"));
    await waitFor(() => expect(calls.activity).toBeGreaterThan(0));
    const before = { ...calls };
    down = false;
    act(() => hook.result.current.retry());
    await waitFor(() => expect(hook.result.current.status).toBe("ready"));
    // The cache starts at most one refresh a second: give a wrongly queued read time to run.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1500)); });
    expect(calls.overview).toBe(before.overview + 1);
    expect(calls.activity).toBe(before.activity);
  });
});

/** Make every cached read dirty, as a tab returning to the foreground does. */
function refreshAll(): void {
  const set = (value: "hidden" | "visible") => Object.defineProperty(document, "visibilityState", { configurable: true, get: () => value });
  act(() => { set("hidden"); document.dispatchEvent(new Event("visibilitychange")); });
  act(() => { set("visible"); document.dispatchEvent(new Event("visibilitychange")); });
}
