// @vitest-environment happy-dom
// Which project opens when the address names none, and that the address then says it.
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createFixtureAdapter, DataProvider, type BoardItem } from "../data";
import { App } from "./app";
import { pickBoard } from "./home-board";

const board = (id: string, count: number, capped = false): BoardItem => ({ id, label: id, lead: null, needs_you: { count, capped } });

it.each([
  ["the last used one, when something waits there", [board("harbor", 1), board("lantern", 3)], "harbor", "harbor"],
  ["the last used one, when nothing waits anywhere", [board("harbor", 0), board("lantern", 0)], "lantern", "lantern"],
  ["the one with the most, when nothing waits in the last used one", [board("harbor", 0), board("lantern", 1), board("pier", 3)], "harbor", "pier"],
  ["the one with the most, when none was used", [board("harbor", 1), board("lantern", 3)], null, "lantern"],
  ["the first of two with the same number", [board("harbor", 2), board("lantern", 2)], null, "harbor"],
  ["the first one, when nothing waits and the last used one is gone", [board("harbor", 0), board("lantern", 0)], "pier", "harbor"],
  ["the last used one, when no count is known", [board("harbor", 0, true), board("lantern", 0, true)], "lantern", "lantern"],
  ["the last used one, when no other count is known to be more than zero", [board("harbor", 0), board("lantern", 0, true)], "harbor", "harbor"],
  ["none, when there is none", [], "harbor", undefined],
])("opens %s", (_, boards, last, chosen) => {
  expect(pickBoard(boards, last)).toBe(chosen);
});

beforeEach(() => {
  localStorage.clear();
  window.matchMedia = (query: string) => ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList;
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const here = (): string => `${window.location.pathname}${window.location.search}${window.location.hash}`;
const shown = (name: string) => screen.findByRole("button", { name: `Board: ${name}` });

function open(url: string, boards: BoardItem[] = [board("board", 0), board("web", 3)]) {
  window.history.replaceState(null, "", url);
  const live = { boards };
  const adapter = { ...createFixtureAdapter(), boards: vi.fn(async () => ({ items: live.boards, next_cursor: null })) };
  return { live, adapter, ...render(<DataProvider adapter={adapter}><App /></DataProvider>) };
}

it("writes the project it chose into the address, so that a reload stays there, and Back does not stop at the bare one", async () => {
  const before = window.history.length;
  const { unmount } = open("/activity");
  await shown("web");
  expect(here()).toBe("/activity?board=web");
  expect(window.history.length).toBe(before);
  // The reload: by now the other project is the one that needs the owner.
  unmount();
  open(here(), [board("board", 5), board("web", 0)]);
  await shown("web");
  expect(here()).toBe("/activity?board=web");
});

it("keeps what else the address says", async () => {
  open("/all?group=stuck#x");
  await waitFor(() => expect(here()).toBe("/all?board=web&group=stuck#x"));
});

it("never changes an address that names a project, and remembers that project as the last used one", async () => {
  const { unmount } = open("/activity?board=web", [board("board", 4), board("web", 0)]);
  await shown("web");
  expect(here()).toBe("/activity?board=web");
  unmount();
  open("/activity", [board("board", 0), board("web", 0)]);
  await shown("web");
});

it("never moves to another project by itself when the numbers change", async () => {
  const { live, adapter } = open("/activity", [board("board", 1), board("web", 0)]);
  await shown("board");
  live.boards = [board("board", 0), board("web", 7)];
  const asked = adapter.boards.mock.calls.length;
  act(() => { Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" }); document.dispatchEvent(new Event("visibilitychange")); });
  act(() => { Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" }); document.dispatchEvent(new Event("visibilitychange")); });
  await waitFor(() => expect(adapter.boards.mock.calls.length).toBeGreaterThan(asked), { timeout: 4000 });
  await shown("board, another board needs you");
  expect(here()).toBe("/activity?board=board");
});

it("leaves the address short when there is one project", async () => {
  open("/activity", [board("web", 2)]);
  await shown("web");
  expect(here()).toBe("/activity");
});

it("leaves a task's address alone when the task is in the project that would open anyway", async () => {
  open("/tasks/T90");
  await shown("web");
  expect(here()).toBe("/tasks/T90");
  await userEvent.click(within(document.querySelector("[data-column='lane']") as HTMLElement).getByRole("link", { name: "Activity" }));
  await waitFor(() => expect(here()).toBe("/activity?board=web"));
});

it("shows the choice of another project in the address, and Back returns", async () => {
  open("/activity");
  await userEvent.click(await shown("web"));
  await userEvent.click(screen.getByRole("menuitemradio", { name: /^board/ }));
  expect(here()).toBe("/activity?board=board");
  act(() => window.history.back());
  await waitFor(() => expect(here()).toBe("/activity?board=web"));
  await shown("web");
});
