// @vitest-environment happy-dom
// The cache marks kept data `stale` after a stream reset while it revalidates; the shell must say so.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const refresh = vi.fn();
vi.mock("../data", async (load) => {
  const actual = await load<typeof import("../data")>();
  return {
    ...actual,
    useLane: (board?: string) => {
      const real = actual.useLane(board);
      return real.data === undefined ? real : { ...real, stale: true, refresh };
    },
  };
});

const { createFixtureAdapter, DataProvider } = await import("../data");
const { App } = await import("./app");

beforeEach(() => {
  window.history.replaceState(null, "", "/tasks/T71");
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined }) as MediaQueryList;
});
afterEach(cleanup);

it("kept lane data the cache marked stale shows a catching-up notice with Refresh", async () => {
  render(
    <DataProvider adapter={createFixtureAdapter()}>
      <App />
    </DataProvider>,
  );
  const content = document.querySelector("[data-column='content']") as HTMLElement;
  const note = await within(content).findByText("Catching up with the board.");
  await userEvent.click(within(note.closest("[role='status']") as HTMLElement).getByRole("button", { name: "Refresh" }));
  expect(refresh).toHaveBeenCalled();
  expect(screen.getAllByText("Catching up with the board.")).toHaveLength(1);
});
