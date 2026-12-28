// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { createFixtureAdapter, DataProvider, useLane, useTasks } from "./index";

const live = vi.hoisted(() => ({ poll: undefined as undefined | ((scope: "all" | "presence") => void) }));
vi.mock("./live", async (original) => ({
  ...await original<typeof import("./live")>(),
  startLiveClient: (options: { poll: (scope: "all" | "presence") => void }) => {
    live.poll = options.poll;
    return () => undefined;
  },
}));

afterEach(cleanup);

it("reads Needs you again with every presence poll, because a wake request comes without an event", async () => {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  const adapter = createFixtureAdapter();
  const lane = vi.spyOn(adapter, "lane");
  const tasks = vi.spyOn(adapter, "tasks");
  const wrapper = ({ children }: { children: ReactNode }) => <DataProvider adapter={adapter} live>{children}</DataProvider>;
  const { result } = renderHook(() => ({ lane: useLane("board"), tasks: useTasks({ board: "board" }) }), { wrapper });
  await waitFor(() => expect(result.current.tasks.status).toBe("success"));
  const [lanes, lists] = [lane.mock.calls.length, tasks.mock.calls.length];
  act(() => live.poll?.("presence"));
  await waitFor(() => expect(lane.mock.calls.length).toBe(lanes + 1), { timeout: 3000 });
  expect(tasks.mock.calls.length).toBe(lists);
});
