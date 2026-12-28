// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Glyph } from "../lane/glyphs";
import { AllTasks, type AllTasksProps } from "./all-tasks";
import { FIXTURE_NOW, MOCK_COUNTS, MOCK_ROWS } from "./fixtures";
import { DEFAULT_QUERY } from "./query";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function setup(extra: Partial<AllTasksProps> = {}) {
  const onQueryChange = vi.fn();
  const onShowMore = vi.fn();
  const onRetry = vi.fn();
  const props: AllTasksProps = {
    query: DEFAULT_QUERY,
    onQueryChange,
    rows: MOCK_ROWS,
    counts: MOCK_COUNTS,
    status: "ready",
    now: FIXTURE_NOW,
    hasMore: true,
    more: "idle",
    onShowMore,
    onRetry,
    ...extra,
  };
  const view = render(<AllTasks {...props} />);
  return { ...view, props, onQueryChange, onShowMore, onRetry };
}

const rowLinks = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>("[data-nav-row]")];

it("shows a distinct glyph on a parked row", () => {
  setup({ query: { ...DEFAULT_QUERY, group: "backlog" }, rows: [{ ...MOCK_ROWS[0], state: "backlog" }] });
  const icon = rowLinks()[0]?.querySelector("svg.at-filter-icon");
  const { container } = render(<Glyph name="inbox" />);
  const inbox = container.querySelector("svg");
  expect(icon).toBeTruthy();
  expect(inbox).toBeTruthy();
  expect([...icon!.querySelectorAll("path")].map((path) => path.getAttribute("d")))
    .not.toEqual([...inbox!.querySelectorAll("path")].map((path) => path.getAttribute("d")));
});

describe("search", () => {
  it("is the / target, with the mock's placeholder", () => {
    setup();
    const input = screen.getByRole("searchbox", { name: "Filter tasks" });
    expect(input.hasAttribute("data-search-input")).toBe(true);
    expect(input.getAttribute("placeholder")).toBe("Filter by title, ID, agent or SHA");
    expect(input.getAttribute("maxlength")).toBe("256");
  });

  it("waits for typing to pause before searching, then replaces the URL entry", () => {
    vi.useFakeTimers();
    const { onQueryChange } = setup();
    const input = screen.getByRole("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "fo" } });
    act(() => void vi.advanceTimersByTime(100));
    fireEvent.change(input, { target: { value: "fold" } });
    act(() => void vi.advanceTimersByTime(249));
    expect(onQueryChange).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(1));
    expect(onQueryChange).toHaveBeenCalledTimes(1);
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, q: "fold" }, "replace");
  });

  it("searches at once on Enter", () => {
    vi.useFakeTimers();
    const { onQueryChange } = setup();
    const input = screen.getByRole("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "T251" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, q: "T251" }, "replace");
    act(() => void vi.advanceTimersByTime(500));
    expect(onQueryChange).toHaveBeenCalledTimes(1);
  });

  it("does not search again for the same words", () => {
    vi.useFakeTimers();
    const { onQueryChange } = setup({ query: { ...DEFAULT_QUERY, q: "fold" } });
    const input = screen.getByRole("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "fold " } });
    act(() => void vi.advanceTimersByTime(500));
    expect(onQueryChange).not.toHaveBeenCalled();
  });

  it("Escape clears the box and the search", () => {
    const { onQueryChange } = setup({ query: { ...DEFAULT_QUERY, q: "fold" } });
    const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Filter tasks" });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(input.value).toBe("");
    expect(onQueryChange).toHaveBeenCalledWith(DEFAULT_QUERY, "replace");
  });

  it("follows the URL when the search changes from outside (back, Clear filter)", () => {
    const { rerender, props } = setup({ query: { ...DEFAULT_QUERY, q: "fold" } });
    const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Filter tasks" });
    expect(input.value).toBe("fold");
    rerender(<AllTasks {...props} query={DEFAULT_QUERY} />);
    expect(input.value).toBe("");
  });

  it("drops a pending search when the URL changes from outside, so Back is not overwritten", () => {
    vi.useFakeTimers();
    const { rerender, props, onQueryChange } = setup();
    const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "draft" } });
    rerender(<AllTasks {...props} query={{ ...DEFAULT_QUERY, q: "restored" }} />);
    act(() => void vi.advanceTimersByTime(1000));
    expect(input.value).toBe("restored");
    expect(onQueryChange).not.toHaveBeenCalled();
  });

  it("drops a pending search when Back changes only the group, so the restored entry is not replaced", () => {
    vi.useFakeTimers();
    const { rerender, props, onQueryChange } = setup({ query: { ...DEFAULT_QUERY, group: "done" } });
    const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "draft" } });
    rerender(<AllTasks {...props} query={{ ...DEFAULT_QUERY, group: "ready" }} />);
    act(() => void vi.advanceTimersByTime(1000));
    expect(input.value).toBe("");
    expect(onQueryChange).not.toHaveBeenCalled();
  });

  it("keeps what the owner typed after a search commits, when that search comes back through the URL", () => {
    vi.useFakeTimers();
    const { rerender, props } = setup();
    const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Filter tasks" });
    fireEvent.change(input, { target: { value: "fold" } });
    act(() => void vi.advanceTimersByTime(250));
    fireEvent.change(input, { target: { value: "fold b" } });
    rerender(<AllTasks {...props} query={{ ...DEFAULT_QUERY, q: "fold" }} />);
    expect(input.value).toBe("fold b");
  });

  it("carries a pending search into a scope change instead of dropping it", () => {
    vi.useFakeTimers();
    const { onQueryChange } = setup();
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter tasks" }), { target: { value: " draft " } });
    fireEvent.click(screen.getByRole("radio", { name: /^Closed/ }));
    act(() => void vi.advanceTimersByTime(1000));
    expect(onQueryChange).toHaveBeenCalledTimes(1);
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, group: "closed", q: "draft" }, "push");
  });

  it("does not render the rows again while the owner types", () => {
    vi.useFakeTimers();
    const glyph = vi.fn(() => <i />);
    setup({ glyph });
    const calls = glyph.mock.calls.length;
    expect(calls).toBe(13);
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter tasks" }), { target: { value: "fol" } });
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter tasks" }), { target: { value: "fold" } });
    expect(glyph.mock.calls.length).toBe(calls);
  });
});

describe("scope and status filters", () => {
  it("shows the three accessible scopes without icons", () => {
    const { onQueryChange } = setup({ counts: { ...MOCK_COUNTS, open: 16, backlog: 3, closed: 82 } });
    const scopes = within(screen.getByRole("radiogroup", { name: "Task scope" }));
    expect(scopes.getAllByRole("radio").map((input) => input.closest("label")?.textContent)).toEqual([
      "Open16", "Backlog3", "Closed82",
    ]);
    expect(scopes.getByRole<HTMLInputElement>("radio", { name: "Open 16" }).checked).toBe(true);
    expect(scopes.getByRole("radio", { name: "Backlog 3" }).closest("label")?.querySelector("svg")).toBeNull();
    fireEvent.click(scopes.getByRole("radio", { name: "Backlog 3" }));
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, group: "backlog" }, "push");
  });

  it("shows only the selected scope's status filters", () => {
    const { rerender, props } = setup({ counts: { ...MOCK_COUNTS, open: 16, open_discussions: 1, closed: 82 } });
    const buttons = () => within(screen.getByRole("group", { name: "Status" })).getAllByRole("button");
    expect(buttons().map((chip) => chip.textContent)).toEqual([
      "All16", "Needs you2", "In motion6", "Stuck1", "Discussions1", "Ready9",
    ]);
    expect(screen.getByRole("button", { name: "Stuck 1" }).querySelector('svg.at-stuck-ico[aria-hidden="true"]')).toBeTruthy();
    rerender(<AllTasks {...props} query={{ ...DEFAULT_QUERY, group: "closed" }} />);
    expect(buttons().map((chip) => chip.textContent)).toEqual(["Done54", "Cancelled28"]);
    expect(screen.getByRole<HTMLInputElement>("radio", { name: "Closed 82" }).checked).toBe(true);
    rerender(<AllTasks {...props} query={{ ...DEFAULT_QUERY, group: "backlog" }} />);
    expect(screen.queryByRole("group", { name: "Status" })).toBeNull();
  });

  it("marks the current status filter and pushes a new one", () => {
    const { onQueryChange } = setup({ query: { ...DEFAULT_QUERY, q: "x", group: "stuck" } });
    const group = screen.getByRole("group", { name: "Status" });
    expect(within(group).getByRole("button", { name: /^Stuck/ }).getAttribute("aria-pressed")).toBe("true");
    expect(within(group).getByRole("button", { name: /^All/ }).getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(within(group).getByRole("button", { name: /^Ready/ }));
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, q: "x", group: "ready" }, "push");
  });

  it("leaves the counts out until they are known", () => {
    setup({ counts: null });
    expect(screen.getByRole("radio", { name: "Open" })).toBeTruthy();
    expect(within(screen.getByRole("group", { name: "Status" })).getAllByRole("button")[0]?.textContent).toBe("All");
  });

  it("does not push the group that is already on", () => {
    const { onQueryChange } = setup();
    fireEvent.click(within(screen.getByRole("group", { name: "Status" })).getByRole("button", { name: /^All/ }));
    expect(onQueryChange).not.toHaveBeenCalled();
  });
});

describe("sort", () => {
  it("shows the current sort and pushes a new one", () => {
    const { onQueryChange } = setup();
    const sort = screen.getAllByRole<HTMLSelectElement>("combobox", { name: "Sort" })[0];
    expect(sort?.value).toBe("updated");
    expect([...(sort?.options ?? [])].map((o) => o.textContent)).toEqual(["Updated", "Created", "ID"]);
    fireEvent.change(sort!, { target: { value: "created" } });
    expect(onQueryChange).toHaveBeenCalledWith({ ...DEFAULT_QUERY, sort: "created" }, "push");
  });
});

describe("rows", () => {
  it("links every row to its task and marks it for j/k", () => {
    setup();
    const links = rowLinks();
    expect(links).toHaveLength(14);
    expect(links[0]?.tagName).toBe("A");
    expect(links[0]?.getAttribute("href")).toBe("/tasks/T256");
  });

  it("shows T-number, title, state word, people, merge SHA and age", () => {
    setup();
    const merged = rowLinks()[7]!;
    expect(within(merged).getByText("T250")).toBeTruthy();
    expect(within(merged).getByText("Keyboard shortcuts in the search palette")).toBeTruthy();
    expect(merged.querySelector(".at-word")?.textContent).toBe("Merged");
    expect(within(merged).getByText("9b31e06")).toBeTruthy();
    expect(within(merged).getByText("Merged: commit 9b31e06c2f")).toBeTruthy();
    expect(within(merged).getByText("52m")).toBeTruthy();
    expect(within(merged).getByText("GB")).toBeTruthy();
    expect(within(merged).getByText("XC")).toBeTruthy();
    expect(within(merged).getByText("with grok-builder and codex-coordinator")).toBeTruthy();
  });

  it("gives the full names behind the marks on hover and on the row's focus, and Escape closes them", () => {
    setup({ rows: [{ ...MOCK_ROWS[0]!, builder: "claude-builder-31", reviewer: "codex-coordinator" }] });
    const row = rowLinks()[0]!;
    expect(row.querySelector(".name-tip")?.textContent).toBe("claude-builder-31, codex-coordinator");
    expect(row.querySelector(".name-tip")?.getAttribute("aria-hidden")).toBe("true");
    expect(within(row).getByText("with claude-builder-31 and codex-coordinator")).toBeTruthy();
    act(() => row.focus());
    const wrap = row.closest("[data-tip]");
    expect(wrap?.hasAttribute("data-dismissed")).toBe(false);
    fireEvent.keyDown(row, { key: "Escape" });
    expect(wrap?.hasAttribute("data-dismissed")).toBe(true);
  });

  it("says which commit an open task shows, and shows none for a task without one", () => {
    const commit = { sha: "410715bcafe0", kind: "under_review" } as const;
    setup({ rows: [{ ...MOCK_ROWS[0]!, commit }, { ...MOCK_ROWS[1]!, commit: null }] });
    const [open, none] = rowLinks();
    expect(within(open!).getByText("410715b")).toBeTruthy();
    expect(within(open!).getByText("Under review: commit 410715bcafe0")).toBeTruthy();
    expect(none!.querySelector(".at-commit")?.textContent).toBe("");
  });

  it("calls the builder and the reviewer agents, not people", () => {
    const { container } = setup();
    expect([...container.querySelectorAll(".at-head > span")].map((cell) => cell.textContent)).toEqual(["", "Task", "State", "Agents", "Commit"]);
  });

  it("gives the age its full time", () => {
    setup();
    const time = rowLinks()[0]!.querySelector("time");
    expect(time?.getAttribute("dateTime")).toBe(MOCK_ROWS[0]?.latest_event_at);
  });

  it("mutes done rows, strikes cancelled ones and colours only owner-next and stuck words", () => {
    setup();
    const links = rowLinks();
    expect(links[7]?.dataset.kind).toBe("done");
    expect(links[13]?.dataset.kind).toBe("cancelled");
    expect(links[0]?.dataset.kind).toBe("open");
    expect(within(links[1]!).getByText("Asks you").dataset.tone).toBe("owner");
    expect(within(links[10]!).getByText("Claim expired").closest("[data-tone]")?.getAttribute("data-tone")).toBe("stuck");
    expect(within(links[0]!).getByText("Build").dataset.tone).toBe("plain");
  });

  it("shows Asks you only for owner-next, and a neutral Blocked for a task blocked on someone else", () => {
    const blocked = { ...MOCK_ROWS[1]!, owner_next: false };
    setup({ rows: [blocked, MOCK_ROWS[2]!] });
    const [first, second] = rowLinks();
    expect(within(first!).getByText("Blocked").dataset.tone).toBe("plain");
    expect(within(first!).queryByText("Asks you")).toBeNull();
    expect(within(second!).getByText("Asks you").dataset.tone).toBe("owner");
  });

  it("shows the task ID as the title when the title is blank", () => {
    setup({ rows: [{ ...MOCK_ROWS[6]!, id: "T300", title: "  " }] });
    expect(rowLinks()[0]?.querySelector(".at-title")?.textContent).toBe("T300");
  });

  it("does not render unchanged rows again when only the footer changes", () => {
    const glyph = vi.fn(() => <i />);
    const { rerender, props } = setup({ glyph });
    const calls = glyph.mock.calls.length;
    rerender(<AllTasks {...props} glyph={glyph} more="loading" />);
    expect(glyph.mock.calls.length).toBe(calls);
  });

  it("draws the five-dot glyph through the slot, and the speech mark for a discussion", () => {
    const glyph = vi.fn((task: { id: string }) => <i data-testid={`glyph-${task.id}`} />);
    setup({ glyph });
    expect(screen.getByTestId("glyph-T256")).toBeTruthy();
    expect(screen.queryByTestId("glyph-T232")).toBeNull();
    expect(rowLinks()[4]?.querySelector("[data-mark='discussion']")).not.toBeNull();
    expect(within(rowLinks()[4]!).getByText("Discussion")).toBeTruthy();
  });
});

describe("paging", () => {
  it("shows how many of the group are listed and asks for more", () => {
    const { onShowMore } = setup();
    expect(screen.getByText("14 of 16")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(onShowMore).toHaveBeenCalledTimes(1);
  });

  it("counts against the selected group", () => {
    setup({ query: { ...DEFAULT_QUERY, group: "done" }, rows: MOCK_ROWS.filter((t) => t.state === "done"), hasMore: false });
    expect(screen.getByText("5 of 54")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("holds the button while a page loads", () => {
    const { onShowMore } = setup({ more: "loading" });
    const button = screen.getByRole("button", { name: "Loading…" });
    expect(button.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(button);
    expect(onShowMore).not.toHaveBeenCalled();
  });

  it("says when a page did not load, in a status region, and retries it", () => {
    const { onShowMore } = setup({ more: "error" });
    expect(screen.getByText("More tasks did not load.").closest("[role='status']")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onShowMore).toHaveBeenCalledTimes(1);
  });

  it("keeps focus on the same button through loading and a failed page", () => {
    const { rerender, props } = setup();
    const more = screen.getByRole("button", { name: "Show more" });
    more.focus();
    fireEvent.click(more);
    rerender(<AllTasks {...props} more="loading" />);
    rerender(<AllTasks {...props} more="error" />);
    expect(document.activeElement).toBe(more);
    expect(more.textContent).toBe("Retry");
  });

  it("moves focus to the first new row when the page lands", () => {
    const { rerender, props } = setup({ rows: MOCK_ROWS.slice(0, 10) });
    const more = screen.getByRole("button", { name: "Show more" });
    more.focus();
    fireEvent.click(more);
    rerender(<AllTasks {...props} rows={MOCK_ROWS.slice(0, 10)} more="loading" />);
    rerender(<AllTasks {...props} rows={MOCK_ROWS} more="idle" hasMore={false} />);
    expect(document.activeElement).toBe(rowLinks()[10]);
  });

  it("leaves focus alone when the owner moved on", () => {
    const { rerender, props } = setup({ rows: MOCK_ROWS.slice(0, 10) });
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    const input = screen.getByRole("searchbox", { name: "Filter tasks" });
    input.focus();
    rerender(<AllTasks {...props} rows={MOCK_ROWS} />);
    expect(document.activeElement).toBe(input);
  });
});

describe("states", () => {
  it("reports a temporarily empty prefix while a live repair finishes", () => {
    setup({ updating: true, rows: [], hasMore: false, counts: { all: 0, open: 0 } });
    expect(screen.queryByText("No tasks yet.")).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("0 of 0 · Updating…");
  });

  it("keeps the rows when a refresh fails, says so in the footer, and Retry asks again", () => {
    const { onRetry } = setup({ refreshFailed: true, updatedAt: new Date().setHours(9, 5) });
    expect(rowLinks()).toHaveLength(14);
    const status = screen.getByRole("status");
    expect(status.textContent).toContain("14 of 16");
    expect(status.textContent).toContain("Could not refresh. Last updated 09:05.");
    fireEvent.click(within(status).getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows the load error when a refresh fails with no rows on screen", () => {
    setup({ refreshFailed: true, rows: [], hasMore: false });
    expect(screen.getByRole("alert").textContent).toContain("Tasks did not load.");
    expect(screen.queryByText("No tasks yet.")).toBeNull();
  });

  it("keeps the last rows on screen at full contrast while a new search or filter loads, and says it is loading", () => {
    setup({ refreshing: true, query: { ...DEFAULT_QUERY, group: "stuck" } });
    const list = screen.getByRole("list", { name: "Tasks" });
    expect(list.getAttribute("aria-busy")).toBe("true");
    expect(list.hasAttribute("data-refreshing")).toBe(false);
    expect(rowLinks()).toHaveLength(14);
    expect(document.querySelectorAll("[data-skeleton]")).toHaveLength(0);
    expect(screen.queryByText("14 of 1")).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("Loading…");
  });

  it("does not say no tasks match before the new result arrives", () => {
    setup({ refreshing: true, rows: [], hasMore: false, query: { ...DEFAULT_QUERY, q: "zzz" } });
    expect(screen.queryByText("No tasks match.")).toBeNull();
    expect(document.querySelectorAll("[data-skeleton]").length).toBeGreaterThan(5);
  });

  it("asks the owner to narrow the search at the page cap", () => {
    setup({ hasMore: false, capped: true });
    expect(screen.getByText("Search to narrow the list.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("shows skeleton rows while the first page loads, without a spinner", () => {
    setup({ status: "loading", rows: [], counts: null });
    const table = screen.getByRole("list", { name: "Tasks" });
    expect(table.getAttribute("aria-busy")).toBe("true");
    expect(document.querySelectorAll("[data-skeleton]").length).toBeGreaterThan(5);
    expect(rowLinks()).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("says what failed and offers Retry", () => {
    const { onRetry } = setup({ status: "error", rows: [] });
    expect(screen.getByText("Tasks did not load.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("says no tasks match a filter and clears it, keeping the sort", () => {
    const { onQueryChange } = setup({ rows: [], hasMore: false, query: { group: "stuck", q: "zzz", sort: "id" } });
    expect(screen.getByText("No tasks match.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear filter" }));
    expect(onQueryChange).toHaveBeenCalledWith({ group: "all", q: "", sort: "id" }, "push");
    expect(document.activeElement).toBe(screen.getByRole("searchbox", { name: "Filter tasks" }));
  });

  it("says the board has no tasks yet when nothing is filtered", () => {
    setup({ rows: [], hasMore: false, counts: { all: 0, open: 0 } });
    expect(screen.getByText("No tasks yet.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Clear filter" })).toBeNull();
    expect(screen.queryByText(/of 0/)).toBeNull();
  });
});
