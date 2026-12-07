// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { TaskGroup } from "../../app/shim/types";
import { TaskGroups } from "./task-groups";

const row = (id: string, title: string, extra: Partial<TaskGroup["items"][number]> = {}): TaskGroup["items"][number] => ({
  id,
  title,
  space: "web-v2",
  builder: { name: "codex-a", slot: 14 },
  reviewer: { name: "reviewer-claude-1", slot: 13 },
  owner: null,
  ...extra,
});

const GROUPS: TaskGroup[] = [
  { key: "building", label: "Building", icon: "hammer", tone: "muted", count: 42, capped: false, collapsedByDefault: false, items: [row("T1", "First"), row("T2", "Second")], hasMore: true },
  { key: "passed", label: "Passed review", icon: "check", tone: "pass", count: 1, capped: false, collapsedByDefault: false, items: [row("T71", "Bind the window", { owner: "PR open, needs your merge" })], hasMore: false },
  { key: "ready", label: "Ready", icon: "circle", tone: "muted", count: 0, capped: false, collapsedByDefault: false, items: [], hasMore: false },
];

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

it("shows the exact count from the data, not the number of rows on the page", () => {
  render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={() => undefined} />);
  const header = screen.getByRole("button", { name: /^Building/ });
  expect(within(header).getByText("42")).toBeTruthy();
  expect(screen.getByText("Showing 2 of 42")).toBeTruthy();
});

it("shows N+ when the count is capped", () => {
  render(<TaskGroups groups={[{ ...GROUPS[0]!, count: 500, capped: true }]} selectedId={null} onLoadMore={() => undefined} />);
  expect(within(screen.getByRole("button", { name: /^Building/ })).getByText("500+")).toBeTruthy();
  expect(screen.getByText("Showing 2 of 500+")).toBeTruthy();
});

it("shows no number, with a reason, when the API has no count for this scope", () => {
  render(<TaskGroups groups={[{ ...GROUPS[0]!, label: "Done", key: "done", count: null }]} selectedId={null} onLoadMore={() => undefined} />);
  const header = screen.getByRole("button", { name: /^Done/ });
  expect(header.textContent).not.toMatch(/\d/);
  expect(within(header).getByTitle("Count not available per space")).toBeTruthy();
  expect(screen.getByText("Showing 2")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Show more Done tasks" })).toBeTruthy();
});

it("starts a lower-priority group closed, and a saved choice wins", async () => {
  const user = userEvent.setup();
  const closed = [{ ...GROUPS[0]!, collapsedByDefault: true }];
  const { unmount } = render(<TaskGroups groups={closed} selectedId={null} onLoadMore={() => undefined} />);
  const header = () => screen.getByRole("button", { name: /^Building/ });
  expect(header().getAttribute("aria-expanded")).toBe("false");
  await user.click(header());
  expect(header().getAttribute("aria-expanded")).toBe("true");
  unmount();
  render(<TaskGroups groups={closed} selectedId={null} onLoadMore={() => undefined} />);
  expect(header().getAttribute("aria-expanded")).toBe("true");
});

it("offers more rows whenever the list has a continuation, even if the loaded rows reach the count", () => {
  render(<TaskGroups groups={[{ ...GROUPS[0]!, count: 2, capped: true, hasMore: true }]} selectedId={null} onLoadMore={() => undefined} />);
  expect(screen.getByRole("button", { name: "Show more Building tasks" })).toBeTruthy();
});

it("asks for more rows from the group that has them", async () => {
  const onLoadMore = vi.fn();
  render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={onLoadMore} />);
  await userEvent.click(screen.getByRole("button", { name: "Show more Building tasks" }));
  expect(onLoadMore).toHaveBeenCalledWith("building");
  expect(screen.queryByRole("button", { name: "Show more Passed review tasks" })).toBeNull();
});

it("collapses a group, keeps its count and ids, and remembers the choice", async () => {
  const user = userEvent.setup();
  const { unmount } = render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={() => undefined} />);
  const header = screen.getByRole("button", { name: /^Building/ });
  expect(header.getAttribute("aria-expanded")).toBe("true");
  await user.click(header);
  expect(header.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("link", { name: /First/ })).toBeNull();
  expect(within(header).getByText("42")).toBeTruthy();
  expect(header.textContent).toContain("T1, T2");
  expect(header.querySelectorAll("span.task-link")).toHaveLength(2);
  unmount();
  render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={() => undefined} />);
  expect(screen.getByRole("button", { name: /^Building/ }).getAttribute("aria-expanded")).toBe("false");
});

it("links every row to its task, marks the selected one and shows what needs the owner", () => {
  render(<TaskGroups groups={GROUPS} selectedId="T71" onLoadMore={() => undefined} />);
  const link = screen.getByRole("link", { name: /Bind the window/ });
  expect(link.getAttribute("href")).toBe("/tasks/T71");
  expect(link.getAttribute("aria-current")).toBe("true");
  expect(link.textContent).toContain("PR open, needs your merge");
  expect(screen.getByRole("link", { name: /First/ }).getAttribute("aria-current")).toBeNull();
});

it("renders task text as text, never as markup", () => {
  render(<TaskGroups groups={[{ ...GROUPS[1]!, items: [row("T9", "<img src=x onerror=alert(1)>")] }]} selectedId={null} onLoadMore={() => undefined} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
});

it("says so when a group is empty in this space", () => {
  render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={() => undefined} />);
  const ready = screen.getByRole("button", { name: /Ready/ });
  expect(within(ready).getByText("0")).toBeTruthy();
  expect(screen.getByText("None in this space.")).toBeTruthy();
});

it("keeps a plain click inside the page", () => {
  render(<TaskGroups groups={GROUPS} selectedId={null} onLoadMore={() => undefined} />);
  fireEvent.click(screen.getByRole("link", { name: /Second/ }));
  expect(window.location.pathname).toBe("/tasks/T2");
});
