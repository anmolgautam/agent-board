// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it } from "vitest";
import { App } from "../../app/app";
import { DataProvider } from "../../data";

function start(url: string): void {
  window.history.replaceState(null, "", url);
}

function mount(): void {
  render(
    <DataProvider>
      <App />
    </DataProvider>,
  );
}

const here = (): string => `${window.location.pathname}${window.location.search}`;

beforeEach(() => {
  localStorage.clear();
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined }) as MediaQueryList;
  start("/");
});
afterEach(cleanup);

/** T90 lives on web. The picker is on board, the first board and the one in the URL. */
async function openForeignTask(url: string): Promise<void> {
  start(url);
  mount();
  await screen.findByRole("heading", { level: 2, name: /Build the workspace shell/ });
  const crumb = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(within(crumb).getByText("Web v2")).toBeTruthy();
  expect(within(crumb).queryByText("Agent Board")).toBeNull();
  expect(within(crumb).getByText("T90")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Board: Agent Board/ })).toBeTruthy();
}

it("opening a task directly names that task's channel, not the picker's", async () => {
  await openForeignTask("/tasks/T90");
  cleanup();
  await openForeignTask("/tasks/T90?board=board");
});

it("switching channel closes a task that belongs to another channel", async () => {
  const user = userEvent.setup();
  start("/tasks/T71?board=board");
  mount();
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  await user.click(screen.getByRole("button", { name: /Board: Agent Board/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Web v2/ }));
  expect(here()).toBe("/?board=web");
  expect(screen.queryByRole("heading", { level: 2, name: /Bind the window/ })).toBeNull();
  const crumb = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(within(crumb).queryByText("T71")).toBeNull();
  expect(within(crumb).getByText("Web v2")).toBeTruthy();
  expect(screen.getByText(/Select a task/)).toBeTruthy();
});
