// @vitest-environment happy-dom
// What a click on "Needs you" does: it leads to the item on the Dashboard, marks it and takes the reader there.
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "../../app/app";
import { createFixtureAdapter, DataProvider, type LaneView, type ReadAdapter } from "../../data";
import { needsOf } from "../lane/fixtures";
import { needsAnchor } from "./anchors";

const scrolled = vi.fn<(this: Element) => void>();
let narrow = false;
beforeEach(() => {
  localStorage.clear();
  narrow = false;
  scrolled.mockReset();
  Element.prototype.scrollIntoView = scrolled;
  window.matchMedia = (query: string) =>
    ({ matches: narrow && query.includes("max-width"), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList;
});
afterEach(cleanup);

const here = (): string => `${window.location.pathname}${window.location.search}${window.location.hash}`;
const lane = () => within(document.querySelector("[data-column='lane']") as HTMLElement);
const content = () => document.querySelector("[data-column='content']") as HTMLElement;
const marked = () => [...document.querySelectorAll("[data-marked]")].map((node) => node.id);

/** The sample board with a wake request from each of two agents, and nothing else for the owner. */
function open(url: string): void {
  const base = createFixtureAdapter();
  const groups: LaneView["groups"] = [{ key: "needs_you", count: 2, preview: [] }];
  const adapter: ReadAdapter = { ...base, lane: async () => ({ groups, needs_you: needsOf(groups, ["codex-fern", "claude-juno"], "2026-08-01T00:00:12Z") }) };
  window.history.replaceState(null, "", url);
  render(<DataProvider adapter={adapter}><App /></DataProvider>);
}

it("a click on a row opens the Dashboard with its item marked, on the screen and with the focus", async () => {
  open("/activity?board=board");
  await userEvent.click(await lane().findByRole("link", { name: /Needs you/ }));
  await userEvent.click(await lane().findByRole("link", { name: /Wake request from claude-juno/ }));
  expect(here()).toBe("/dashboard?board=board#needs-request-claude-juno");
  const item = document.getElementById("needs-request-claude-juno")!;
  expect(marked()).toEqual([item.id]);
  expect(item.textContent).toContain("board wake approve claude-juno");
  expect(item.getAttribute("aria-current")).toBe("true");
  expect(document.activeElement).toBe(item);
  expect(scrolled.mock.contexts).toContain(item);
  // The next stop of the keyboard is the item's own button.
  await userEvent.tab();
  expect(document.activeElement).toBe(within(item).getByRole("button", { name: /Copy/ }));
});

it("a second click on the same row leads there again", async () => {
  open("/dashboard?board=board");
  const row = await lane().findByRole("link", { name: /Wake request from codex-fern/ });
  await userEvent.click(row);
  const item = document.getElementById("needs-request-codex-fern")!;
  await waitFor(() => expect(document.activeElement).toBe(item));
  row.focus();
  scrolled.mockClear();
  await userEvent.click(row);
  expect(document.activeElement).toBe(item);
  expect(scrolled.mock.contexts).toEqual([item]);
});

it("opening an address with an item marks it once the list has come", async () => {
  open("/dashboard?board=board#needs-request-codex-fern");
  await waitFor(() => expect(marked()).toEqual(["needs-request-codex-fern"]));
  expect(document.activeElement?.id).toBe("needs-request-codex-fern");
});

it("\"View all\" leads to the start of the list and marks its frame, also a second time", async () => {
  open("/dashboard?board=board");
  const all = await lane().findByRole("link", { name: "View all Needs you" });
  for (const _ of [1, 2]) {
    scrolled.mockClear();
    await userEvent.click(all);
    expect(here()).toBe("/dashboard?board=board#needs-all");
    const list = within(content()).getByRole("region", { name: /Needs you/ });
    expect(marked()).toEqual([list.id]);
    expect(document.activeElement).toBe(list);
    expect(scrolled.mock.contexts).toContain(within(list).getByRole("heading", { level: 2 }));
  }
});

it("an address with an item that is gone marks nothing and moves nothing", async () => {
  open("/dashboard?board=board#needs-request-grok-pike");
  await within(content()).findByText(/board wake approve codex-fern/);
  expect(marked()).toEqual([]);
  expect(scrolled).not.toHaveBeenCalled();
  expect(document.activeElement).toBe(document.body);
});

it("on a phone the page that \"Needs you\" opens has that name; the Dashboard under More keeps its own", async () => {
  narrow = true;
  open("/dashboard?board=board");
  const title = () => content().querySelector(".ab-ctx b")?.textContent;
  await within(content()).findByText(/board wake approve codex-fern/);
  expect(title()).toBe("Dashboard");
  expect(within(content()).getByRole("heading", { level: 1 }).textContent).toBe("Dashboard");
  const tabs = within(screen.getByRole("navigation", { name: "Tabs" }));
  expect(tabs.getByRole("button", { name: "More" }).getAttribute("aria-current")).toBe("page");
  await userEvent.click(tabs.getByRole("link", { name: /Needs you/ }));
  expect(here()).toBe("/dashboard?board=board#needs-you");
  expect(title()).toBe("Needs you");
  expect(within(content()).getByRole("heading", { level: 1 }).textContent).toBe("Needs you");
  expect(tabs.getByRole("link", { name: /Needs you/ }).getAttribute("aria-current")).toBe("page");
  expect(tabs.getByRole("button", { name: "More" }).getAttribute("aria-current")).toBeNull();
  // The tab opens the list; it points to no single thing in it.
  expect(marked()).toEqual([]);
});

it("on a desktop the page stays the Dashboard, whatever is marked", async () => {
  open("/dashboard?board=board#needs-all");
  await within(content()).findByText(/board wake approve codex-fern/);
  expect(content().querySelector(".ab-ctx b")?.textContent).toBe("Dashboard");
});

it("gives two items of one agent, and two names that look alike, an address each", () => {
  const anchors = [needsAnchor("request", "codex-fern"), needsAnchor("wake", "codex-fern"), needsAnchor("wake", "codex.fern"), needsAnchor("wake", "codex fern")];
  expect(new Set(anchors).size).toBe(4);
  for (const anchor of anchors) expect(new URL(`http://x.invalid/#${anchor}`).hash).toBe(`#${anchor}`);
});
