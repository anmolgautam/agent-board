// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ViewRoute } from "../../app/view-route";
import { DataProvider, type TaskSummary } from "../../data";
import { taskServer } from "./fixtures";
import { AllTasksView, type AllTasksViewProps } from "./view";

function task(n: number, extra: Partial<TaskSummary> = {}): TaskSummary {
  return {
    board: "web", id: `T${n}`, title: `Task ${n}`, state: "building", builder: "claude-builder", reviewer: null,
    latest_event_at: new Date(Date.UTC(2026, 11, 1) + n * 60_000).toISOString(), latest_event_id: `e-${n}`,
    task_group: null, merged_commit: null, owner_next: false, ...extra,
  };
}
/** T<count> first: with sort=updated, newer task numbers are newer updates. */
const board = (count: number) => Array.from({ length: count }, (_, i) => task(count - i));

function routeFor(search: string, navigate = vi.fn()): ViewRoute {
  return { params: {}, search: new URLSearchParams(search), hash: "", navigate };
}

function mount(rows: TaskSummary[], search = "", props: Partial<AllTasksViewProps> = {}) {
  const { server, adapter } = taskServer(rows);
  const navigate = vi.fn();
  const view = (s: string, extra: Partial<AllTasksViewProps> = {}): ReactElement => (
    <DataProvider adapter={adapter}>
      <AllTasksView board="web" route={routeFor(s, navigate)} {...props} {...extra} />
    </DataProvider>
  );
  const result = render(view(search));
  return { ...result, server, navigate, rerenderAt: (s: string, extra?: Partial<AllTasksViewProps>) => result.rerender(view(s, extra)) };
}

const ids = (): string[] => [...document.querySelectorAll("[data-nav-row] .at-id")].map((node) => node.textContent ?? "");
const footer = (): string => document.querySelector(".at-count")?.textContent ?? "";
const showMore = () => screen.getByRole("button", { name: "Show more" });

function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.replaceState(null, "", "/");
});

describe("the read", () => {
  it("asks for the URL's group, search and sort, 50 rows at a time", async () => {
    const { server } = mount(board(3), "group=in_motion&q=Task&sort=created");
    await waitFor(() => expect(ids()).toHaveLength(3));
    expect(server.calls[0]).toEqual({ board: "web", group: "in_motion", q: "Task", sort: "created", limit: 50 });
    expect(screen.getByRole("button", { name: /In motion/ }).getAttribute("aria-pressed")).toBe("true");
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("Task");
    expect((screen.getByRole("combobox", { name: "Sort" }) as HTMLSelectElement).value).toBe("created");
  });

  it("starts with exact open results, excluding parked and closed work before paging", async () => {
    const { server } = mount([
      ...board(55), task(56, { state: "done" }), task(57, { state: "backlog" }), task(58, { state: "cancelled" }),
    ]);
    await waitFor(() => expect(ids()).toHaveLength(50));
    expect(ids()[0]).toBe("T55");
    expect(footer()).toBe("50 of 55");
    expect(server.calls[0]).toEqual({ board: "web", group: "open", sort: "updated", limit: 50 });
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(55));
    expect(footer()).toBe("55 of 55");
    expect(server.calls.at(-1)).toMatchObject({ group: "open", before: expect.any(String) });
  });

  it("shows the chip counts and the group total from the read", async () => {
    mount([...board(60), task(70, { state: "stale" }), task(71, { state: "done", merged_commit: "abcdef1234" })]);
    await waitFor(() => expect(ids()).toHaveLength(50));
    expect(within(screen.getByRole("button", { name: /^All/ })).getByText("61")).toBeTruthy();
    expect(within(screen.getByRole("button", { name: /Stuck/ })).getByText("1")).toBeTruthy();
    expect(screen.getByRole("radio", { name: "Closed 1" })).toBeTruthy();
    expect(footer()).toBe("50 of 61");
  });

  it("reads exact closed, backlog and open discussion scopes from the URL", async () => {
    const { rerenderAt, server } = mount([
      task(4, { state: "cancelled" }),
      task(3, { state: "done", task_group: "discussion" }),
      task(2, { state: "backlog", task_group: "discussion" }),
      task(1, { state: "ready", task_group: "discussion" }),
    ], "group=closed");
    await waitFor(() => expect(ids()).toEqual(["T4", "T3"]));
    rerenderAt("filter=backlog");
    await waitFor(() => expect(ids()).toEqual(["T2"]));
    rerenderAt("scope=open&group=discussions");
    await waitFor(() => expect(ids()).toEqual(["T1"]));
    expect(server.calls.map(({ group }) => group)).toEqual(["closed", "backlog", "open_discussions"]);
  });

  it("reads the app URL itself when the shell gives no route", async () => {
    window.history.replaceState(null, "", "/all?group=stuck");
    const { server, adapter } = taskServer([task(1, { state: "stale" }), task(2)]);
    render(<DataProvider adapter={adapter}><AllTasksView board="web" /></DataProvider>);
    await waitFor(() => expect(ids()).toEqual(["T1"]));
    expect(server.calls[0]).toMatchObject({ group: "stuck", sort: "updated" });
  });

  it("without a route, never writes a filter change to another page", async () => {
    window.history.replaceState(null, "", "/all?board=web");
    const { adapter } = taskServer([task(1, { state: "stale" }), task(2)]);
    render(<DataProvider adapter={adapter}><AllTasksView board="web" /></DataProvider>);
    await waitFor(() => expect(ids()).toHaveLength(2));
    fireEvent.click(screen.getByRole("button", { name: /Stuck/ }));
    expect(window.location.pathname).toBe("/all");
    expect(new URLSearchParams(window.location.search).get("board")).toBe("web");
  });

  it("passes rows to the glyph slot, except discussions, which keep the speech mark", async () => {
    const glyph = vi.fn((row: TaskSummary) => <i data-glyph={row.id} />);
    mount([task(2), task(1, { task_group: "discussion" })], "", { glyph });
    await waitFor(() => expect(ids()).toEqual(["T2", "T1"]));
    expect(document.querySelector('[data-glyph="T2"]')).not.toBeNull();
    expect(document.querySelector('[data-glyph="T1"]')).toBeNull();
    expect(document.querySelector('[data-mark="discussion"]')).not.toBeNull();
  });
});

describe("the URL", () => {
  it("pushes a chip or sort change and replaces the entry for a search", async () => {
    const { navigate } = mount(board(2));
    await waitFor(() => expect(ids()).toHaveLength(2));
    fireEvent.click(screen.getByRole("button", { name: /Stuck/ }));
    expect(navigate).toHaveBeenLastCalledWith({ search: "group=stuck" }, { replace: false });
    fireEvent.change(screen.getByRole("combobox", { name: "Sort" }), { target: { value: "id" } });
    expect(navigate).toHaveBeenLastCalledWith({ search: "sort=id" }, { replace: false });
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "fold" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(navigate).toHaveBeenLastCalledWith({ search: "q=fold" }, { replace: true });
  });

  it("starts paging again for a new filter, keeping the last rows on screen until it answers", async () => {
    const { server, rerenderAt } = mount([...board(60), task(70, { state: "done" })]);
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(60));
    const release = server.hold();
    rerenderAt("group=done");
    await waitFor(() => expect(server.calls.at(-1)).toEqual({ board: "web", group: "done", sort: "updated", limit: 50 }));
    expect(ids()).toHaveLength(60);
    expect(screen.getByRole("list", { name: "Tasks" }).getAttribute("aria-busy")).toBe("true");
    expect(footer()).toBe("Loading…");
    act(() => release());
    await waitFor(() => expect(ids()).toEqual(["T70"]));
    expect(footer()).toBe("1 of 1");
  });

  it("clears the last board's rows and its pending search when the board changes", async () => {
    const rows = [task(1), task(2), task(3), task(11, { board: "other" }), task(12, { board: "other" })];
    const { server, navigate, rerenderAt } = mount(rows);
    await waitFor(() => expect(ids()).toEqual(["T3", "T2", "T1"]));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "old-board-draft" } });
    const release = server.hold();
    rerenderAt("", { board: "other" });
    await waitFor(() => expect(server.calls.at(-1)).toMatchObject({ board: "other" }));
    expect(ids()).toEqual([]);
    expect(document.querySelectorAll("[data-skeleton]").length).toBeGreaterThan(0);
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("");
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(navigate).not.toHaveBeenCalled();
    act(() => release());
    await waitFor(() => expect(ids()).toEqual(["T12", "T11"]));
  });

  it("starts again for another board", async () => {
    const { server, rerenderAt } = mount(board(3));
    await waitFor(() => expect(ids()).toHaveLength(3));
    rerenderAt("", { board: "other" });
    await waitFor(() => expect(server.calls.at(-1)).toEqual({ board: "other", group: "open", sort: "updated", limit: 50 }));
  });
});

describe("paging", () => {
  it("reads the next cursor on Show more and stops at the end", async () => {
    const { server } = mount(board(120));
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(100));
    expect(server.calls[1]).toMatchObject({ before: expect.any(String), sort: "updated", limit: 50 });
    expect(footer()).toBe("100 of 120");
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(120));
    expect(new Set(ids()).size).toBe(120);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("re-follows the cursor chain on a refresh, so a task added above a list read to its end skips nothing", async () => {
    const { server } = mount(board(100));
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(100));
    server.rows.unshift(task(101));
    act(() => {
      setVisibility("hidden");
      setVisibility("visible");
    });
    await waitFor(() => expect(ids()).toHaveLength(101), { timeout: 4000 });
    expect(new Set(ids()).size).toBe(101);
    expect(ids()[0]).toBe("T101");
    expect(ids()).toContain("T51");
    expect(ids().at(-1)).toBe("T1");
  });

  /** Every footer the list showed while `run` went on. A list read to its end must always show "N of N". */
  async function footersDuring(run: () => Promise<void>): Promise<string[]> {
    const seen: string[] = [];
    const observer = new MutationObserver(() => seen.push(`${ids().length}|${footer()}`));
    observer.observe(document.body, { subtree: true, childList: true, characterData: true });
    try {
      await run();
    } finally {
      observer.disconnect();
    }
    return seen;
  }
  const gaps = (seen: string[]) => seen.filter((entry) => {
    const [shown, label] = entry.split("|");
    const match = /^(\d+) of (\d+)$/.exec(label ?? "");
    return match !== null && (match[1] !== shown || match[1] !== match[2]);
  });
  const refreshAll = () => act(() => {
    setVisibility("hidden");
    setVisibility("visible");
  });

  it("keeps the whole list while an older page refreshes before the head: no task drops out", async () => {
    const { server } = mount(board(100));
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(100));
    const calls = server.calls.length;
    // T30 is updated: it moves out of the older page and to the top, but the head answers last.
    const moved = server.rows.find((row) => row.id === "T30")!;
    moved.latest_event_at = new Date(Date.UTC(2026, 11, 2)).toISOString();
    const release = server.hold("head");
    const seen = await footersDuring(async () => {
      refreshAll();
      await waitFor(() => expect(server.calls.slice(calls).some((call) => call.before !== undefined)).toBe(true), { timeout: 3000 });
      await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
      expect(ids()).toHaveLength(100);
      expect(ids()).toContain("T30");
      expect(footer()).toBe("100 of 100");
      act(() => release());
      await waitFor(() => expect(ids()[0]).toBe("T30"), { timeout: 4000 });
    });
    expect(gaps(seen)).toEqual([]);
    expect(new Set(ids()).size).toBe(100);
  });

  it("checks a list read to its end against the group total before showing it", async () => {
    const { server } = mount(board(100));
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(100));
    server.rows.unshift(task(101));
    // After the head answers with T101, T30 moves up just before the older page is read: that page misses it.
    server.onRead = (query) => {
      if (query.before === undefined) return;
      server.onRead = null;
      server.rows.find((row) => row.id === "T30")!.latest_event_at = new Date(Date.UTC(2026, 11, 2)).toISOString();
    };
    const seen = await footersDuring(async () => {
      refreshAll();
      await waitFor(() => expect(ids()[0]).toBe("T30"), { timeout: 4000 });
      await waitFor(() => expect(ids()).toHaveLength(101), { timeout: 4000 });
    });
    expect(gaps(seen)).toEqual([]);
    expect(new Set(ids()).size).toBe(101);
  });

  /** All but `except` are Ready; T`n` sorts by ID, newest number first. */
  const readyBoard = (count: number, except: number[] = []) =>
    Array.from({ length: count }, (_, i) => task(count - i, { state: except.includes(count - i) ? "building" : "ready" }));
  /** Let React and the cache run for `ms`, in short steps so renders and effects are not held back. */
  const pause = async (ms: number) => {
    for (let waited = 0; waited < ms; waited += 100) await act(() => new Promise((resolve) => setTimeout(resolve, 100)));
  };
  /** Reads made in a 2.5 s window after the repairs in progress have had 2.5 s to finish. */
  const settled = async (server: { calls: unknown[] }) => {
    await pause(2500);
    const before = server.calls.length;
    await pause(2500);
    return server.calls.length - before;
  };

  it("holds a list read to its end until it adds up when a task joins the group, then stops reading", async () => {
    const { server } = mount(readyBoard(101, [30]), "group=ready&sort=id");
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(footer()).toBe("100 of 100"));
    const seen = await footersDuring(async () => {
      server.rows.find((row) => row.id === "T30")!.state = "ready";
      refreshAll();
      await waitFor(() => expect(footer()).toBe("101 of 101"), { timeout: 4000 });
    });
    expect(gaps(seen)).toEqual([]);
    expect(ids()).toContain("T30");
    expect(await settled(server)).toBe(0);
  }, 20_000);

  it("re-reads the older pages when the newest head says a task left, then stops reading", async () => {
    const { server } = mount(readyBoard(100), "group=ready&sort=id");
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(footer()).toBe("100 of 100"));
    const release = server.hold("head");
    const seen = await footersDuring(async () => {
      const calls = server.calls.length;
      refreshAll();
      // The older page answers first; T30 is claimed before the head answers.
      await waitFor(() => expect(server.calls.slice(calls).some((call) => call.before !== undefined)).toBe(true), { timeout: 3000 });
      await pause(100);
      server.rows.find((row) => row.id === "T30")!.state = "building";
      act(() => release());
      await waitFor(() => expect(footer()).toBe("99 of 99"), { timeout: 4000 });
    });
    expect(gaps(seen)).toEqual([]);
    expect(ids()).not.toContain("T30");
    expect(await settled(server)).toBe(0);
  }, 20_000);

  it("shows a change on a deep page soon after the head answers, reading the pages back to back", async () => {
    const { server } = mount(readyBoard(300), "sort=id");
    await waitFor(() => expect(ids()).toHaveLength(50));
    for (let shown = 100; shown <= 300; shown += 50) {
      fireEvent.click(showMore());
      await waitFor(() => expect(ids()).toHaveLength(shown));
    }
    server.rows.find((row) => row.id === "T3")!.title = "Renamed deep task";
    await pause(1000);
    const calls = server.calls.length;
    // A fake clock, so the test counts queue slots rather than racing a busy machine. The shared cache refreshes
    // one read a second: under 1 s, it reads the head and at most one older page. One re-read behind the head
    // reads the five older pages back to back.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
    refreshAll();
    for (let step = 0; step < 18; step += 1) await act(() => vi.advanceTimersByTimeAsync(50));
    // The head, then each older page once: no page read twice, none dropped half way.
    expect(server.calls.slice(calls).map((call) => call.before ?? "head")).toHaveLength(6);
    expect(screen.getByText("Renamed deep task")).toBeTruthy();
    expect(ids()).toHaveLength(300);
  }, 15_000);

  it("says Could not refresh when the reads keep disagreeing, stops reading, and Retry reads again", async () => {
    const { server } = mount(readyBoard(100), "sort=id");
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(footer()).toBe("100 of 100"));
    server.skew = 1;
    server.rows.find((row) => row.id === "T7")!.title = "Not shown while the counts disagree";
    refreshAll();
    await waitFor(() => expect(footer()).toContain("Could not refresh."), { timeout: 5000 });
    expect(footer()).toContain("100 of 100");
    expect(screen.queryByText("Not shown while the counts disagree")).toBeNull();
    expect(await settled(server)).toBe(0);
    expect(footer()).toContain("Could not refresh.");
    server.skew = 0;
    fireEvent.click(within(screen.getByRole("status")).getByRole("button", { name: "Retry" }));
    await screen.findByText("Not shown while the counts disagree", undefined, { timeout: 4000 });
    expect(footer()).toBe("100 of 100");
  }, 20_000);

  it("says when the first page failed, and Retry reads it again", async () => {
    const { adapter, server } = taskServer(board(2));
    server.fail("head");
    render(<DataProvider adapter={adapter}><AllTasksView board="web" route={routeFor("")} /></DataProvider>);
    await screen.findByText(/Tasks did not load/);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(ids()).toEqual(["T2", "T1"]), { timeout: 3000 });
  });

  it("says when the next page failed, and Retry reads that cursor again", async () => {
    const { server } = mount(board(70));
    await waitFor(() => expect(ids()).toHaveLength(50));
    const cursorCall = server.calls.length;
    server.fail("next");
    fireEvent.click(showMore());
    await screen.findByText("More tasks did not load.");
    expect(server.calls.length).toBe(cursorCall + 1);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(ids()).toHaveLength(70), { timeout: 3000 });
    expect(screen.queryByText("More tasks did not load.")).toBeNull();
  });
});

describe("a failed refresh", () => {
  const refreshAll = () => act(() => {
    setVisibility("hidden");
    setVisibility("visible");
  });
  const status = () => screen.getByRole("status");

  it("keeps the rows of a head page that read before, says so, and Retry reads it again", async () => {
    const { server } = mount(board(3));
    await waitFor(() => expect(ids()).toHaveLength(3));
    server.fail("head");
    refreshAll();
    await waitFor(() => expect(status().textContent).toContain("Could not refresh."));
    expect(ids()).toHaveLength(3);
    expect(status().textContent).toContain("3 of 3");
    server.rows.unshift(task(4));
    fireEvent.click(within(status()).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(ids()).toEqual(["T4", "T3", "T2", "T1"]), { timeout: 3000 });
    expect(status().textContent).not.toContain("Could not refresh.");
  });

  it("does the same for an older page that read before", async () => {
    const { server } = mount(board(70));
    await waitFor(() => expect(ids()).toHaveLength(50));
    fireEvent.click(showMore());
    await waitFor(() => expect(ids()).toHaveLength(70));
    server.fail("next");
    refreshAll();
    await waitFor(() => expect(status().textContent).toContain("Could not refresh."), { timeout: 3000 });
    expect(ids()).toHaveLength(70);
    fireEvent.click(within(status()).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(status().textContent).not.toContain("Could not refresh."), { timeout: 3000 });
    expect(ids()).toHaveLength(70);
  });
});

describe("the clock", () => {
  it("moves row ages on once a minute", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    vi.setSystemTime(new Date(Date.UTC(2026, 11, 1) + 2 * 60_000 + 30_000));
    mount([task(2)]);
    await waitFor(() => expect(ids()).toEqual(["T2"]));
    expect(screen.getByText("now")).toBeTruthy();
    act(() => void vi.advanceTimersByTime(60_000));
    expect(screen.getByText("1m")).toBeTruthy();
  });
});
