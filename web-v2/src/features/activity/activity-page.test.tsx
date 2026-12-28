// @vitest-environment happy-dom
import { act, cleanup, configure, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, createFixtureAdapter, DataProvider, type EventPage, type ReadAdapter, type ScopeQuery } from "../../data";
import { ActivityView } from "./index";
import { ev, withFacts } from "./fixtures";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

// A busy machine can need more than the library's one second to read and draw several pages. This limit only catches a hang.
configure({ asyncUtilTimeout: 30_000 });
const WAIT = { timeout: 30_000 };

type Gate = (query: ScopeQuery) => Promise<void> | undefined;

/**
 * An activity read over events e-1..e-N, newest first, with keyset cursors as the API pages: a page before `c:<n>`
 * holds events numbered below n. Each event is its own task unless `sameTask`, so every event is a row on screen.
 */
function server(count: number, { sameTask = false, pageSize = Infinity } = {}) {
  let newest = 0;
  const calls: ScopeQuery[] = [];
  let gate: Gate = () => undefined;
  let fail: ((query: ScopeQuery) => boolean) = () => false;
  let failure = new ApiError(400, "invalid_input", "The read request failed.");
  const base = Date.now() - 50 * 60_000;
  const event = (n: number) => {
    const task = sameTask ? "T1" : `T${n}`;
    return withFacts(
      ev("claim", task, new Date(base + n * 100), {}, "codex-builder", `e-${n}`),
      { id: task, title: `Task ${task}`, state: "building", owner_next: false },
    );
  };
  const add = (n: number) => { newest += n; };
  add(count);
  const activity = async (query: ScopeQuery = {}): Promise<EventPage> => {
    calls.push(query);
    await gate(query);
    // A 400 is not retried by the cache on its own, so only the reader's Retry can read the page again.
    if (fail(query)) throw failure;
    const below = query.before === undefined ? newest + 1 : Number(query.before.slice(2));
    // The API's byte budget can return a short page with a valid cursor; `pageSize` stands in for it.
    const limit = Math.min(query.limit ?? 20, pageSize);
    const top = Math.min(below - 1, newest);
    const items = [];
    for (let n = top; n >= 1 && items.length < limit; n -= 1) items.push(event(n));
    const last = items.at(-1);
    const more = last !== undefined && Number(last.id.slice(2)) > 1;
    return { items, next_cursor: more && last !== undefined ? `c:${last.id.slice(2)}` : null };
  };
  const adapter: ReadAdapter = { ...createFixtureAdapter(), activity };
  return {
    adapter, calls, add,
    pageSize: (size: number) => { pageSize = size; },
    gate: (next: Gate) => { gate = next; },
    fail: (next: (query: ScopeQuery) => boolean, error?: ApiError) => {
      fail = next;
      if (error !== undefined) failure = error;
    },
  };
}

function heldPage() {
  let release!: () => void;
  const promise = new Promise<void>((resolve) => { release = resolve; });
  return { promise, release };
}

function mount(adapter: ReadAdapter, board = "agent-board") {
  const tree = (id: string) => <DataProvider adapter={adapter}><ActivityView board={id} /></DataProvider>;
  const view = render(tree(board));
  return { ...view, switchTo: (id: string) => view.rerender(tree(id)) };
}

/** The event ids on screen, top to bottom. */
const shown = () => [...document.querySelectorAll<HTMLElement>("[data-anchor]")].map((row) => Number(row.dataset.anchor?.slice(2)));
const range = (from: number, to: number) => Array.from({ length: from - to + 1 }, (_, i) => from - i);

/** Make every cached read dirty, as a tab returning to the foreground does. */
function refreshAll(): void {
  const set = (value: "hidden" | "visible") => Object.defineProperty(document, "visibilityState", { configurable: true, get: () => value });
  act(() => { set("hidden"); document.dispatchEvent(new Event("visibilitychange")); });
  act(() => { set("visible"); document.dispatchEvent(new Event("visibilitychange")); });
}

const loadOlder = () => userEvent.click(screen.getByRole("button", { name: "Load older activity" }));

describe("ActivityView over the activity read", () => {
  it("reads the newest 50 events of its board and shows them with titles from their facts", async () => {
    const api = server(100);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toEqual(range(100, 51)));
    expect(api.calls).toEqual([{ board: "agent-board", before: undefined, limit: 50 }]);
    expect(screen.getByRole("link", { name: "Task T100" }).getAttribute("href")).toContain("/tasks/T100");
  });

  it("asks for nothing older until the reader does", async () => {
    const api = server(100);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(api.calls).toHaveLength(1);
  });

  it("reads the next 50 by the page's cursor, then says there is nothing older", async () => {
    const api = server(100);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toEqual(range(100, 1)));
    expect(api.calls.at(-1)).toEqual({ board: "agent-board", before: "c:51", limit: 50 });
    expect(screen.getByText("No older activity.")).toBeTruthy();
  });

  it("loses nothing when one event arrives after an older page loaded", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toEqual(range(120, 21)));
    api.add(1);
    refreshAll();
    await waitFor(() => expect(shown()[0]).toBe(121), WAIT);
    expect(shown()).toEqual(range(121, 22));
  });

  it("loses nothing when a burst of more than 50 arrives between refreshes", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toHaveLength(100));
    api.add(60);
    refreshAll();
    await waitFor(() => expect(shown()[0]).toBe(180), WAIT);
    expect(shown()).toEqual(range(180, 81));
  });

  it.each([61, 100])("publishes the full window when a %i-event burst overtakes Load older", async (burst) => {
    const api = server(220);
    const { container } = mount(api.adapter);
    await screen.findByRole("button", { name: "Load older activity" });
    await loadOlder();
    const original = range(220, 121);
    await waitFor(() => expect(shown()).toEqual(original));

    const oldPage = heldPage();
    const newPage = heldPage();
    const head = 220 + burst;
    const lastCursor = `c:${head - 99}`;
    api.gate(({ before }) => {
      if (before === "c:121") return oldPage.promise;
      if (before === lastCursor) return newPage.promise;
      return undefined;
    });
    const snapshots: number[][] = [];
    const observer = new MutationObserver(() => snapshots.push(shown()));
    observer.observe(container, { childList: true, subtree: true });
    try {
      await loadOlder();
      await waitFor(() => expect(api.calls.at(-1)?.before).toBe("c:121"));
      api.add(burst);
      refreshAll();
      await waitFor(() => expect(api.calls.some(({ before }) => before === lastCursor)).toBe(true), WAIT);
      expect(shown()).toEqual(original);
      const replacement = range(head, head - 149);
      await act(async () => newPage.release());
      await waitFor(() => expect(shown()).toEqual(replacement));
      await act(async () => oldPage.release());
      expect(shown()).toEqual(replacement);
      for (const snapshot of snapshots) expect(snapshot).toEqual(snapshot[0] === head ? replacement : original);
    } finally {
      observer.disconnect();
      oldPage.release();
      newPage.release();
    }
  }, 15_000);

  it.each([61, 100])("honors Load older and Show more during a pending %i-event refresh", async (burst) => {
    const api = server(220, { sameTask: true });
    mount(api.adapter);
    await screen.findByRole("button", { name: "Load older activity" });
    await loadOlder();
    await userEvent.click(await screen.findByRole("button", { name: "100 updates" }));
    const head = 220 + burst;
    const cursor = `c:${head - 49}`;
    const page = heldPage();
    api.gate(({ before }) => before === cursor ? page.promise : undefined);
    api.add(burst);
    refreshAll();
    await waitFor(() => expect(api.calls.some(({ before }) => before === cursor)).toBe(true), WAIT);
    await loadOlder();
    await userEvent.click(screen.getByRole("button", { name: "Show 50 more" }));
    expect(shown()).toEqual(range(220, 121));
    await act(async () => page.release());
    await waitFor(() => expect(shown()).toEqual(range(head, head - 149)));
    expect(screen.getByRole("button", { name: "150 updates" }).getAttribute("aria-expanded")).toBe("true");
  }, 15_000);

  it("keeps the shown events, with no loading line, until every page of the new chain is in", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toHaveLength(100));
    let open: () => void = () => undefined;
    const held = new Promise<void>((resolve) => { open = resolve; });
    api.gate((query) => (query.before === "c:72" ? held : undefined));
    api.add(1);
    refreshAll();
    await waitFor(() => expect(api.calls.some((query) => query.before === "c:72")).toBe(true), WAIT);
    expect(shown()).toEqual(range(120, 21));
    expect(screen.queryByText("Loading older activity…")).toBeNull();
    act(() => open());
    await waitFor(() => expect(shown()).toEqual(range(121, 22)));
  });

  it("says when an older page failed, and reads the same page again on Retry", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    api.fail((query) => query.before === "c:71");
    await loadOlder();
    await waitFor(() => expect(screen.getByText("Older activity did not load.")).toBeTruthy());
    expect(shown()).toEqual(range(120, 71));
    api.fail(() => false);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(120, 21)), WAIT);
    expect(api.calls.filter((query) => query.before === "c:71").length).toBeGreaterThanOrEqual(2);
  });

  it("says what went wrong when the first page fails, and retries on request", async () => {
    const api = server(10);
    api.fail(() => true);
    mount(api.adapter);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Activity did not load."));
    api.fail(() => false);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(10, 1)), WAIT);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("stops at 1,000 events and says so", async () => {
    const api = server(1100, { sameTask: true });
    mount(api.adapter);
    await waitFor(() => expect(document.querySelector("[data-anchor]")).not.toBeNull());
    for (let page = 1; page < 20; page += 1) {
      await loadOlder();
      await waitFor(() => expect(screen.getByRole("button", { name: /updates/ }).textContent).toContain(`${(page + 1) * 50} updates`));
    }
    expect(screen.getByText("Showing the newest 1,000 events.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Load older activity" })).toBeNull();
    expect(api.calls).toHaveLength(20);
  }, 20_000);

  it("starts again from the newest page when the board changes", async () => {
    const api = server(100);
    const view = mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toHaveLength(100));
    view.switchTo("web");
    await waitFor(() => expect(api.calls.at(-1)).toEqual({ board: "web", before: undefined, limit: 50 }));
    await waitFor(() => expect(shown()).toHaveLength(50));
    expect(api.calls.filter((query) => query.board === "web")).toHaveLength(1);
  });

  it("is not left loading when a refreshed chain ends before the events asked for", async () => {
    const one = (id: string) => ev("claim", "T1", new Date(Date.now() - 60_000), {}, "codex-builder", id);
    let head: EventPage = { items: [one("e-2")], next_cursor: "c:2" };
    const adapter: ReadAdapter = {
      ...createFixtureAdapter(),
      activity: async (query) => (query?.before === undefined ? head : { items: [one("e-1")], next_cursor: null }),
    };
    mount(adapter);
    await waitFor(() => expect(screen.getByText("No older activity.")).toBeTruthy());
    head = { items: [one("e-3")], next_cursor: null };
    refreshAll();
    await waitFor(() => expect(shown()).toEqual([3]), WAIT);
    expect(screen.queryByRole("button", { name: /updates/ })).toBeNull();
    expect(screen.queryByText("Loading older activity…")).toBeNull();
    expect(screen.getByText("No older activity.")).toBeTruthy();
  }, 15_000);

  it("stops showing a board's events when the cache withdraws them (a refresh answers 404)", async () => {
    const api = server(60);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    api.fail(() => true, new ApiError(404, "not_found", "Board not found."));
    refreshAll();
    await waitFor(() => expect(shown()).toEqual([]), WAIT);
    expect(screen.getByRole("alert").textContent).toContain("Activity did not load.");
  }, 15_000);

  it("counts the 1,000 cap in events, so short pages keep the feed going", async () => {
    const api = server(1200, { sameTask: true, pageSize: 25 });
    mount(api.adapter);
    await waitFor(() => expect(document.querySelector("[data-anchor]")).not.toBeNull());
    for (let loaded = 50; loaded < 1000; loaded += 50) {
      await loadOlder();
      await waitFor(() => expect(screen.getByRole("button", { name: /updates/ }).textContent).toContain(`${loaded + 50} updates`));
    }
    expect(screen.getByText("Showing the newest 1,000 events.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Load older activity" })).toBeNull();
  }, 30_000);

  it("says when a refresh failed behind the shown list, with the last update time and Retry", async () => {
    const api = server(60);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    api.fail((query) => query.before === undefined);
    refreshAll();
    const notice = await screen.findByText(/Activity could not refresh\./, {}, WAIT);
    expect(notice.textContent).toMatch(/Last updated \d{2}:\d{2}\./);
    expect(shown()).toEqual(range(60, 11));
    api.fail(() => false);
    api.add(1);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()[0]).toBe(61), WAIT);
    expect(screen.queryByText(/Activity could not refresh/)).toBeNull();
  }, 15_000);

  it("announces the outcome when Retry repairs a page of an existing chain", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toHaveLength(100));
    api.fail((query) => query.before === "c:72");
    api.add(1);
    refreshAll();
    await screen.findByText("Older activity did not load.", {}, WAIT);
    api.fail(() => false);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(121, 22)), WAIT);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Older activity loaded."));
  }, 15_000);

  it("reaches 1,000 events however short the server's pages are (7 events a page)", async () => {
    const api = server(1200, { sameTask: true, pageSize: 7 });
    mount(api.adapter);
    const updates = () => screen.getByRole("button", { name: /updates/ }).textContent ?? "";
    await waitFor(() => expect(updates()).toContain("updates"));
    for (let clicks = 0; clicks < 30 && screen.queryByRole("button", { name: "Load older activity" }) !== null; clicks += 1) {
      const before = updates();
      await loadOlder();
      await waitFor(() => expect(updates()).not.toBe(before));
    }
    expect(updates()).toContain("1000 updates");
    expect(screen.getByText("Showing the newest 1,000 events.")).toBeTruthy();
  }, 60_000);

  it("shows exactly the requested window across short pages and larger replacement pages", async () => {
    const api = server(200, { pageSize: 7 });
    mount(api.adapter);
    await waitFor(() => expect(shown()).toEqual(range(200, 151)));
    expect(api.calls).toHaveLength(8);
    await loadOlder();
    await waitFor(() => expect(shown()).toEqual(range(200, 101)));
    expect(api.calls).toHaveLength(15);

    api.pageSize(50);
    api.add(120);
    api.gate((query) => query.before === "c:221" ? new Promise(() => undefined) : undefined);
    refreshAll();
    await waitFor(() => expect(shown()[0]).toBe(320));
    expect(shown()).toEqual(range(320, 221));
    expect(api.calls.some((query) => query.before === "c:221")).toBe(false);
  });

  it("reveals the surplus on a final short page without another read", async () => {
    const api = server(53, { pageSize: 7 });
    mount(api.adapter);
    await waitFor(() => expect(shown()).toEqual(range(53, 4)));
    await loadOlder();
    await waitFor(() => expect(shown()).toEqual(range(53, 1)));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Older activity loaded."), WAIT);
    expect(screen.getByText("No older activity.")).toBeTruthy();
    expect(api.calls).toHaveLength(8);
  });

  it("swaps in a refresh as soon as the new pages cover the shown window, without reading past it", async () => {
    const api = server(1200, { sameTask: true, pageSize: 25 });
    mount(api.adapter);
    const updates = () => screen.getByRole("button", { name: /updates/ }).textContent ?? "";
    await waitFor(() => expect(updates()).toContain("50 updates"));
    while (screen.queryByRole("button", { name: "Load older activity" }) !== null) {
      const before = updates();
      await loadOlder();
      await waitFor(() => expect(updates()).not.toBe(before));
    }
    expect(updates()).toContain("1000 updates");
    api.pageSize(50);
    api.add(1100);
    api.gate((query) => (query.before === "c:1301" ? new Promise(() => undefined) : undefined));
    refreshAll();
    await waitFor(() => expect(shown()[0]).toBe(2300), WAIT);
    expect(updates()).toContain("1000 updates");
    expect(api.calls.some((query) => query.before === "c:1301")).toBe(false);
  }, 60_000);

  it("starts a restored board from its newest page, not the depth read before the data was withdrawn", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    await loadOlder();
    await waitFor(() => expect(shown()).toHaveLength(100));
    api.fail(() => true, new ApiError(404, "not_found", "Board not found."));
    refreshAll();
    await waitFor(() => expect(shown()).toEqual([]), WAIT);
    api.fail((query) => query.before !== undefined);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(120, 71)), WAIT);
    expect(screen.getByRole("region", { name: "Activity" }).getAttribute("aria-busy")).toBe("false");
  }, 15_000);

  it("says what went wrong, with Retry, when no complete list exists because an older page failed", async () => {
    const api = server(200, { pageSize: 7 });
    api.fail((query) => query.before === "c:194");
    mount(api.adapter);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Activity did not load."), WAIT);
    api.fail(() => false);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(200, 151)), WAIT);
  }, 15_000);

  it("keeps keyboard focus in Activity when a successful Retry clears the stale line", async () => {
    const api = server(60);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    api.fail((query) => query.before === undefined);
    refreshAll();
    await screen.findByText(/Activity could not refresh\./, {}, WAIT);
    api.fail(() => false);
    const retry = screen.getByRole("button", { name: "Retry" });
    retry.focus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(screen.queryByText(/Activity could not refresh/)).toBeNull(), WAIT);
    expect(document.activeElement).toBe(screen.getAllByRole("article")[0]?.querySelector("a.a-title, [data-anchor]"));
  }, 15_000);

  it("settles a Retry that fails again with the same error, and lets the reader retry once more", async () => {
    const api = server(120);
    mount(api.adapter);
    await waitFor(() => expect(shown()).toHaveLength(50));
    api.fail((query) => query.before === "c:71");
    await loadOlder();
    await screen.findByText("Older activity did not load.", {}, WAIT);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.calls.filter((query) => query.before === "c:71")).toHaveLength(2), WAIT);
    await waitFor(() => expect(screen.getByRole("button", { name: "Retry" }).getAttribute("aria-disabled")).toBeNull());
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Could not load older activity."));
    api.fail(() => false);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(shown()).toEqual(range(120, 21)), WAIT);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Older activity loaded."));
  }, 15_000);

  it("ends the chain at a repeated cursor or a page with no new event, instead of reading forever", async () => {
    const one = (id: string) => ev("claim", "T1", new Date(Date.now() - 60_000), {}, "codex-builder", id);
    const calls: (string | undefined)[] = [];
    const adapter: ReadAdapter = {
      ...createFixtureAdapter(),
      activity: async (query) => {
        calls.push(query?.before);
        if (query?.before === undefined) return { items: [one("e-9")], next_cursor: "c:a" };
        if (query.before === "c:a") return { items: [one("e-8")], next_cursor: "c:b" };
        if (query.before === "c:b") return { items: [one("e-8")], next_cursor: "c:c" };
        return { items: [one("e-7")], next_cursor: "c:a" };
      },
    };
    mount(adapter);
    await waitFor(() => expect(screen.getByText("No older activity.")).toBeTruthy(), WAIT);
    expect(shown().length).toBeGreaterThan(0);
    expect(calls).toEqual([undefined, "c:a", "c:b"]);
  });

  it("settles a synchronous repeated failure and sends the third read on Retry", async () => {
    const api = server(120);
    const failure = new ApiError(400, "invalid_input", "The read request failed.");
    let attempts = 0;
    mount({
      ...api.adapter,
      activity: (query, signal) => {
        if (query?.before === "c:71" && ++attempts <= 2) throw failure;
        return api.adapter.activity(query, signal);
      },
    });
    await screen.findByRole("button", { name: "Load older activity" });
    await loadOlder();
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(attempts).toBe(2), WAIT);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Could not load older activity."), WAIT);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(attempts).toBe(3), WAIT);
    await waitFor(() => expect(shown()).toEqual(range(120, 21)));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Older activity loaded."), WAIT);
  }, 15_000);

  it.each([false, true])("keeps keyboard focus through first-window Retry (reader moves away: %s)", async (moveAway) => {
    const api = server(80, { pageSize: 25 });
    api.fail((query) => query.before !== undefined);
    const { container } = mount(api.adapter);
    const retry = await screen.findByRole("button", { name: "Retry" });
    const page = heldPage();
    api.fail(() => false);
    api.gate(() => page.promise);
    retry.focus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    const outside = document.createElement("p");
    container.after(outside);
    try {
      if (moveAway) await userEvent.click(outside);
      await act(async () => page.release());
      await waitFor(() => expect(shown()).toEqual(range(80, 31)));
      expect(document.activeElement).toBe(moveAway ? document.body : screen.getAllByRole("article")[0]?.querySelector("a.a-title, [data-anchor]"));
    } finally {
      outside.remove();
    }
  });

  it("ends a cursor cycle that reaches exactly the requested count", async () => {
    const api = server(100, { pageSize: 25 });
    mount({
      ...api.adapter,
      activity: async (query, signal) => {
        const page = await api.adapter.activity(query, signal);
        return query?.before ? { ...page, next_cursor: query.before } : page;
      },
    });
    await waitFor(() => expect(shown()).toEqual(range(100, 51)));
    expect(screen.queryByRole("button", { name: "Load older activity" })).toBeNull();
    expect(screen.getByText("No older activity.")).toBeTruthy();
    expect(api.calls.map((query) => query.before)).toEqual([undefined, "c:76"]);
  });

  it("ends at an empty head even when it has a cursor", async () => {
    const activity = vi.fn<ReadAdapter["activity"]>((query) => query?.before
      ? new Promise(() => undefined)
      : Promise.resolve({ items: [], next_cursor: "older" }));
    mount({ ...createFixtureAdapter(), activity });
    await screen.findByText("No activity yet.");
    expect(screen.getByRole("region", { name: "Activity" }).getAttribute("aria-busy")).toBe("false");
    expect(activity).toHaveBeenCalledTimes(1);
  });

  it("updates the date label at midnight without changing the clock time", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    const start = new Date(2026, 11, 13, 23, 59).getTime();
    vi.setSystemTime(start);
    const page: EventPage = { items: [ev("claim", "T1", new Date(start - 2 * 60_000), {}, "codex-builder", "e-1")], next_cursor: null };
    const adapter: ReadAdapter = { ...createFixtureAdapter(), activity: async () => page };
    mount(adapter);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    expect(screen.getByText("23:57")).toBeTruthy();
    act(() => { vi.advanceTimersByTime(60_000); });
    expect(screen.getByText("Yesterday 23:57")).toBeTruthy();
  });
});
