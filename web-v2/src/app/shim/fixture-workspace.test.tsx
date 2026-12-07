// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useWorkspace } from "./fixture-workspace";

const group = (data: ReturnType<typeof useWorkspace>["data"], key: string) => data.groups.find((item) => item.key === key);

describe("workspace shim", () => {
  it("counts come from the totals, not from the rows that are loaded", () => {
    const { result } = renderHook(() => useWorkspace("board", "all"));
    const building = group(result.current.data, "building");
    expect(building?.count).toBe(9);
    expect(building?.items.length).toBe(5);
    expect(building?.hasMore).toBe(true);
  });

  it("loading more rows keeps the exact count and ends when the rows run out", () => {
    const { result } = renderHook(() => useWorkspace("board", "all"));
    act(() => result.current.loadMore("building"));
    const building = group(result.current.data, "building");
    expect(building?.count).toBe(9);
    expect(building?.items.length).toBe(9);
    expect(building?.hasMore).toBe(false);
  });

  it("narrows rows, counts, bursts and open totals to a space", () => {
    const { result } = renderHook(() => useWorkspace("board", "web-v2"));
    const { data } = result.current;
    expect(group(data, "building")?.count).toBe(4);
    expect(group(data, "ready")?.count).toBe(2);
    expect(group(data, "passed_review")).toBeUndefined();
    expect(data.bursts.every((burst) => burst.space === "web-v2")).toBe(true);
    expect(data.spaces.find((space) => space.id === "web-v2")?.open).toBe(8);
    // The rail keeps every space visible with its own open count while one is selected.
    expect(data.spaces.map((space) => space.id)).toEqual(["all", "general", "0.9", "web-v2"]);
    expect(data.spaces.find((space) => space.id === "all")?.open).toBe(18);
  });

  it("marks a count the server stopped at its bound", () => {
    const { result } = renderHook(() => useWorkspace("board", "all"));
    expect(group(result.current.data, "stale")).toMatchObject({ count: 1, capped: true });
    expect(group(result.current.data, "building")?.capped).toBe(false);
  });

  it("Done and Cancelled are groups: board totals at all spaces, no number under a space filter", () => {
    const all = renderHook(() => useWorkspace("board", "all")).result.current.data;
    expect(group(all, "done")).toMatchObject({ count: 41, collapsedByDefault: true });
    expect(group(all, "cancelled")).toMatchObject({ count: 5, collapsedByDefault: true });
    const scoped = renderHook(() => useWorkspace("board", "web-v2")).result.current.data;
    expect(group(scoped, "done")?.count).toBeNull();
    expect(group(scoped, "done")?.items.every((task) => task.space === "web-v2")).toBe(true);
    expect(group(scoped, "done")?.items.length).toBeGreaterThan(0);
  });

  it("pages Done from the newest task backwards with a cursor, never repeating a row", () => {
    const { result } = renderHook(() => useWorkspace("board", "all"));
    const first = group(result.current.data, "done")?.items.map((task) => task.id) ?? [];
    expect(first).toEqual(["T50", "T49", "T48", "T47", "T46"]);
    act(() => result.current.loadMore("done"));
    const second = group(result.current.data, "done")?.items.map((task) => task.id) ?? [];
    expect(second.slice(0, 5)).toEqual(first);
    expect(new Set(second).size).toBe(second.length);
    expect(second.length).toBe(10);
    act(() => result.current.loadMore("done"));
    expect(group(result.current.data, "done")?.items).toHaveLength(12);
    expect(group(result.current.data, "done")?.hasMore).toBe(false);
  });

  it("every fixture task id is unique", () => {
    const ids = renderHook(() => useWorkspace("board", "all")).result.current.data.tasks.map((task) => task.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("terminal states do not count as open", () => {
    const { data } = renderHook(() => useWorkspace("board", "all")).result.current;
    expect(data.spaces.find((space) => space.id === "all")?.open).toBe(18);
  });

  it("a space whose open total includes a capped state is a lower bound", () => {
    const { data } = renderHook(() => useWorkspace("board", "general")).result.current;
    expect(data.spaces.find((space) => space.id === "general")).toMatchObject({ open: 4, capped: true });
    expect(data.spaces.find((space) => space.id === "0.9")?.capped).toBe(false);
  });

  it("lower-priority groups start collapsed", () => {
    const { data } = renderHook(() => useWorkspace("board", "all")).result.current;
    expect(group(data, "building")?.collapsedByDefault).toBe(false);
    expect(group(data, "ready")?.collapsedByDefault).toBe(true);
    expect(group(data, "stale")?.collapsedByDefault).toBe(true);
  });

  it("an unknown board has no rows and no crash", () => {
    const { result } = renderHook(() => useWorkspace("nope", "all"));
    expect(result.current.data.board.id).toBe("board");
  });

  it("switches board", () => {
    const { result } = renderHook(() => useWorkspace("claude-dev", "all"));
    expect(result.current.data.board.id).toBe("claude-dev");
    expect(result.current.data.groups.every((item) => item.count === 0)).toBe(true);
  });
});
