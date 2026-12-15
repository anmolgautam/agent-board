// @vitest-environment happy-dom
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, expectTypeOf, it, vi } from "vitest";
import {
  ApiError, createFixtureAdapter, DataProvider, useLane, useOverview, useTasks, useTaskDetail, useThread,
  type PublicEvent, type TaskSummary,
} from "./index";

afterEach(cleanup);

it("provides fixture data and skips task resources without a selection", async () => {
  const { result, rerender } = renderHook(({ taskId }: { taskId?: string }) => ({
    detail: useTaskDetail(taskId),
    thread: useThread(taskId),
  }), { initialProps: { taskId: undefined as string | undefined } });
  expect(result.current.detail.status).toBe("idle");
  expect(result.current.thread.status).toBe("idle");
  rerender({ taskId: "T71" });
  await waitFor(() => expect(result.current.thread.status).toBe("success"));
  expect(result.current.detail.data?.id).toBe("T71");
  expect(result.current.thread.data?.items[0]?.type).toBe("task.create");
});

it("shares a read within the provider and clears other scope data when authorization expires", async () => {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  const adapter = createFixtureAdapter();
  const overview = vi.spyOn(adapter, "overview");
  adapter.taskDetail = vi.fn().mockRejectedValue(new ApiError(401, "unauthorized", "Sign in."));
  const onUnauthorized = vi.fn();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <DataProvider adapter={adapter} onUnauthorized={onUnauthorized}>{children}</DataProvider>
  );
  const { result, rerender } = renderHook(({ taskId }: { taskId?: string }) => ({
    one: useOverview("board"),
    two: useOverview("board"),
    detail: useTaskDetail(taskId),
  }), { initialProps: { taskId: undefined as string | undefined }, wrapper });
  await waitFor(() => expect(result.current.one.status).toBe("success"));
  expect(result.current.two.data).toBe(result.current.one.data);
  expect(overview).toHaveBeenCalledTimes(1);
  rerender({ taskId: "T71" });
  await waitFor(() => expect(result.current.one.error?.status).toBe(401));
  expect(result.current.one.data).toBeUndefined();
  expect(result.current.two.data).toBeUndefined();
  expect(onUnauthorized).toHaveBeenCalledTimes(1);
});

it("keys task reads by search and sort and keeps lane reads scoped to the board and local zone", async () => {
  const adapter = createFixtureAdapter();
  const tasks = vi.spyOn(adapter, "tasks");
  const lane = vi.spyOn(adapter, "lane");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <DataProvider adapter={adapter}>{children}</DataProvider>
  );
  const { result } = renderHook(() => ({
    current: useTasks({ board: "board", q: "wake", sort: "updated" }),
    historical: useTasks({ board: "board", q: "handoff", sort: "created", group: "done" }),
    lane: useLane("board"),
  }), { wrapper });
  await waitFor(() => expect(result.current.lane.status).toBe("success"));
  expect(lane).toHaveBeenCalledWith(
    { board: "board", tz: Intl.DateTimeFormat().resolvedOptions().timeZone }, expect.any(AbortSignal),
  );
  expect(tasks).toHaveBeenCalledWith(
    expect.objectContaining({ q: "wake", sort: "updated" }), expect.any(AbortSignal),
  );
  expect(tasks).toHaveBeenCalledWith(
    expect.objectContaining({ q: "handoff", sort: "created", group: "done" }), expect.any(AbortSignal),
  );
});

it.each([
  [" 3C ", ["T90"]],
  ["ace", ["T91", "T90"]],
  ["410715", []],
  ["410715b", ["T71"]],
] as const)("applies the SHA length minimum only to commit matches for %j", async (q, expected) => {
  const page = await createFixtureAdapter().tasks({ q });
  expect(page.items.map(({ id }) => id)).toEqual(expected);
});

it("allows owner-next facts on task summaries and nullable activity rows", () => {
  expectTypeOf<TaskSummary["owner_next"]>().toEqualTypeOf<boolean | undefined>();
  expectTypeOf<PublicEvent["owner_next"]>().toEqualTypeOf<boolean | null | undefined>();
});
