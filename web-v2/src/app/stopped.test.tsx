// @vitest-environment happy-dom
// The board stops while the page is open: one line says so and what to do, and nothing claims to be current.
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, createFixtureAdapter, DataProvider, type LaneView, type ReadAdapter } from "../data";
import { needsOf } from "../features/lane/fixtures";
import { App } from "./app";

const LINE = "The board does not answer. Start it in your terminal:";
const writeText = vi.fn(async (_: string) => undefined);

beforeEach(() => {
  localStorage.clear();
  writeText.mockClear();
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  window.matchMedia = (query: string) => ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList;
});
afterEach(cleanup);

const lane = () => document.querySelector("[data-column='lane']") as HTMLElement;
const content = () => document.querySelector("[data-column='content']") as HTMLElement;
const seen = (value: "hidden" | "visible") => {
  Object.defineProperty(document, "visibilityState", { configurable: true, value });
  document.dispatchEvent(new Event("visibilitychange"));
};

const WORK = { agent: "codex-a", phrase: "running the suite", source: "slot", freshness: "active", since: null } as const;
const QUIET: LaneView["groups"] = [
  { key: "needs_you", count: 0, preview: [] },
  { key: "in_motion", count: 1, preview: [{ id: "T73", board: "board", title: "Group results", state: "building", builder: "codex-a", reviewer: null, latest_event_id: null, latest_event_at: "2026-08-01T00:00:12Z", activity: [WORK] }] },
];

/** The sample board, which can stop answering: then every read fails as the browser reports it. */
function open(url: string, up = true) {
  const live = { up };
  const base: ReadAdapter = { ...createFixtureAdapter(), lane: async () => structuredClone({ groups: QUIET, needs_you: needsOf(QUIET) }) };
  const adapter = Object.fromEntries(Object.entries(base).map(([name, read]) => [name, async (...args: unknown[]) => {
    if (!live.up) throw new ApiError(0, "connection_error", "The server could not be reached.");
    return (read as (...args: unknown[]) => unknown)(...args);
  }])) as unknown as ReadAdapter;
  window.history.replaceState(null, "", url);
  render(<DataProvider adapter={adapter}><App /></DataProvider>);
  return live;
}

/** Stops the board and lets every read of the page find out. */
async function stop(live: { up: boolean }): Promise<HTMLElement> {
  live.up = false;
  act(() => { seen("hidden"); seen("visible"); });
  const line = await within(content()).findByText(LINE, {}, { timeout: 9000 });
  return line.closest(".ab-stale") as HTMLElement;
}

it("says it once, with the command to copy and the time of what is shown", async () => {
  const live = open("/dashboard?board=board");
  expect(await within(content()).findByText("Nothing waits for you")).toBeTruthy();
  expect(await within(lane()).findByLabelText("codex-a: running the suite")).toBeTruthy();
  const line = await stop(live);
  expect(screen.getAllByText(LINE)).toHaveLength(1);
  expect(within(line).getByText("board up").tagName).toBe("CODE");
  expect(line.textContent).toMatch(/This page is from \d\d:\d\d\./);
  await userEvent.click(within(line).getByRole("button", { name: "Copy the command" }));
  expect(writeText).toHaveBeenCalledWith("board up");
  expect(within(line).getByRole("button", { name: "Copy the command" }).textContent).toBe("Copied");
  expect(within(line).getAllByRole("status").map((node) => node.textContent)).toEqual([LINE, "Copied"]);
}, 15_000);

it("puts what it keeps in the past, and nobody works or is reachable now", async () => {
  const live = open("/agents?board=board");
  await within(content()).findByRole("heading", { level: 3, name: "codex-a" });
  await stop(live);
  expect(within(lane()).getByText(/^Nothing was waiting at \d\d:\d\d$/)).toBeTruthy();
  expect(within(lane()).queryByText("Nothing waiting")).toBeNull();
  expect(document.querySelector(".live-pill")).toBeNull();
  expect(within(lane()).getByRole("contentinfo").textContent).not.toMatch(/working/i);
  const reach = [...content().querySelectorAll(".agent-status")];
  expect(reach.length).toBeGreaterThan(0);
  for (const row of reach) expect(row.textContent).toMatch(/ at \d\d:\d\d/);
}, 15_000);

it.each([["the Dashboard", "/dashboard"], ["Agents", "/agents"], ["Activity", "/activity"], ["All tasks", "/all"], ["a task", "/tasks/T71"]])(
  "%s shows no other failure text beside the line", async (_, path) => {
    const live = open(`${path}?board=board`);
    await waitFor(() => expect(content().querySelector("[data-skeleton]")).toBeNull());
    await within(lane()).findByText("Needs you");
    await within(lane()).findByText("1 working");
    await stop(live);
    // Every read of the page has failed by now: they go out one a second.
    await act(() => new Promise((resolve) => setTimeout(resolve, 4500)));
    expect(screen.getAllByText(LINE)).toHaveLength(1);
    expect(document.body.textContent).not.toMatch(/could not (refresh|load|be reached)|unavailable\.|working unknown|not current/i);
    expect(within(content()).getAllByRole("button", { name: /^Retry/ })).toHaveLength(1);
  }, 20_000,
);

it("comes back by itself when the board is back", async () => {
  const live = open("/dashboard?board=board");
  await within(content()).findByText("Nothing waits for you");
  await stop(live);
  live.up = true;
  await waitFor(() => expect(screen.queryByText(LINE)).toBeNull(), { timeout: 12_000 });
  expect(within(content()).getByText("Nothing waits for you")).toBeTruthy();
}, 25_000);

it("a page opened while the board is stopped is the error page, with the same command and no second line", async () => {
  open("/?board=board", false);
  const page = await within(content()).findByRole("alert");
  expect(within(page).getByRole("heading", { level: 1, name: "Board unreachable" })).toBeTruthy();
  expect(within(page).getByText("board up").tagName).toBe("CODE");
  expect(screen.getAllByText("board up")).toHaveLength(1);
  expect(within(lane()).getByText("Could not load tasks.")).toBeTruthy();
});
