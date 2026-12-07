// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import fixture from "./fixture/t71.json";
import { createFixtureSource } from "./source";
import type { BoardEvent, TaskSnapshot } from "./types";
import { useTask } from "./use-task";

afterEach(cleanup);

const snapshot = fixture as TaskSnapshot;
const live: BoardEvent = { id: "e-2200", type: "post", at: "2026-12-04T01:00:00Z", author: "codex-a", text: "Merged the fix." };

it("loads history without marking any of it live", async () => {
  const source = createFixtureSource(snapshot);
  const { result } = renderHook(() => useTask(source, "T71"));
  expect(result.current.status).toBe("loading");
  await waitFor(() => expect(result.current.status).toBe("ready"));
  expect(result.current.events.length).toBe(snapshot.events.length);
  expect(result.current.liveIds.size).toBe(0);
});

it("marks only events that arrive after the first load as live", async () => {
  const source = createFixtureSource(snapshot);
  const { result } = renderHook(() => useTask(source, "T71"));
  await waitFor(() => expect(result.current.status).toBe("ready"));
  act(() => source.push("T71", { events: [live] }));
  expect([...result.current.liveIds]).toEqual(["e-2200"]);
  expect(result.current.events.at(-1)?.id).toBe("e-2200");
});

it("does not double count an event pushed twice", async () => {
  const source = createFixtureSource(snapshot);
  const { result } = renderHook(() => useTask(source, "T71"));
  await waitFor(() => expect(result.current.status).toBe("ready"));
  act(() => source.push("T71", { events: [live] }));
  act(() => source.push("T71", { events: [live] }));
  expect(result.current.events.filter((item) => item.id === "e-2200")).toHaveLength(1);
});

it("reports a task the source does not know as missing", async () => {
  const source = createFixtureSource(snapshot);
  const { result } = renderHook(() => useTask(source, "T999"));
  await waitFor(() => expect(result.current.status).toBe("missing"));
});

it("stops listening on unmount", async () => {
  const source = createFixtureSource(snapshot);
  const { result, unmount } = renderHook(() => useTask(source, "T71"));
  await waitFor(() => expect(result.current.status).toBe("ready"));
  unmount();
  expect(source.listenerCount("T71")).toBe(0);
});

it("keeps the new task's history quiet when the id changes", async () => {
  const source = createFixtureSource(snapshot, { ...snapshot, task: { ...snapshot.task, id: "T72", title: "Other" } });
  const { result, rerender } = renderHook(({ id }) => useTask(source, id), { initialProps: { id: "T71" } });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  rerender({ id: "T72" });
  await waitFor(() => expect(result.current.task?.id).toBe("T72"));
  expect(result.current.liveIds.size).toBe(0);
});
