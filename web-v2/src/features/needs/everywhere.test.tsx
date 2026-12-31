// @vitest-environment happy-dom
// The same number in every place: side list, phone tab, menu and Dashboard. And what stands where on the whole page.
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it } from "vitest";
import { App } from "../../app/app";
import { createFixtureAdapter, DataProvider, type EndingWake, type LaneView, type PresenceCount, type PresenceItem, type ReadAdapter, type TaskSummary, type UnreachableAgent } from "../../data";
import { needsOf } from "../lane/fixtures";
import { lost, paste, wakeEnd, withProblems } from "./fixtures";

let narrow = false;
beforeEach(() => {
  localStorage.clear();
  narrow = false;
  Element.prototype.scrollIntoView = () => undefined;
  window.matchMedia = (query: string) =>
    ({ matches: narrow && query.includes("max-width"), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList;
});
afterEach(cleanup);

const lane = () => within(document.querySelector("[data-column='lane']") as HTMLElement);
const content = () => within(document.querySelector("[data-column='content']") as HTMLElement);
const group = () => within(document.querySelector("section[data-key='needs_you']") as HTMLElement);
const merge = (n: number): TaskSummary => ({ id: `T${n}`, board: "lantern", title: `Ship part ${n}`, state: "passed_review", builder: "codex-fern", reviewer: null, latest_event_id: null, latest_event_at: null });

type Scene = { url: string; tasks?: number; requests?: string[]; unreachable?: UnreachableAgent[]; wakes?: EndingWake[]; capped?: boolean; harbor?: PresenceCount; more?: Record<string, PresenceCount>; alone?: boolean; agents?: PresenceItem[] };

/** Two projects, lantern with what the scene names. */
function open({ url, tasks = 0, requests = [], unreachable = [], wakes = [], capped = false, harbor = { count: 0, capped: false }, more = {}, alone = false, agents = [] }: Scene): void {
  const preview = Array.from({ length: Math.min(tasks, 5) }, (_, n) => merge(n + 40));
  const seed = needsOf([{ key: "needs_you", count: tasks, preview }]);
  const needs = withProblems({ ...seed, capped, count: seed.count + requests.length, wake_requests: needsOf([], requests).wake_requests }, { unreachable, wakes });
  const view: LaneView = { groups: [{ key: "needs_you", count: needs.count, preview }], needs_you: needs };
  const empty: LaneView = { groups: [{ key: "needs_you", count: harbor.count, preview: [] }], needs_you: { ...needsOf([]), ...harbor } };
  const board = (id: string, needs_you: PresenceCount) => ({ id, label: id, lead: id === "lantern" ? "claude-iris" : "codex-otto", needs_you });
  const boards = [...(alone ? [] : [board("harbor", harbor)]), board("lantern", { count: needs.count, capped }), ...Object.entries(more).map(([id, count]) => board(id, count))];
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = {
    ...base, boards: async () => ({ items: boards, next_cursor: null }),
    lane: async (query) => structuredClone(query?.board === "harbor" ? empty : view),
    overview: async (_board, signal) => base.overview("board", signal), presence: async () => ({ items: agents, next_cursor: null }),
  };
  window.history.replaceState(null, "", url);
  render(<DataProvider adapter={adapter}><App /></DataProvider>);
}
const dashboard = async () => within(await content().findByRole("region", { name: /^Needs you/ }));
const health = () => document.querySelector(".dashboard-where")?.textContent;

it("counts the same in the side list, the menu and the Dashboard, and problems come first", async () => {
  open({ url: "/dashboard?board=lantern", tasks: 1, requests: ["codex-otto"], unreachable: [lost("claude-juno"), lost("grok-pike", { state: "not_listening" })], wakes: [wakeEnd("codex-fern")] });
  await dashboard();
  expect(await content().findByRole("heading", { level: 2, name: "Needs you 5" })).toBeTruthy();
  expect(group().getByRole("heading").textContent).toContain("5");
  expect(health()).toBe("3 problems in lantern");
  // The Dashboard shows the list itself; beside every other page it stands in the side list.
  expect(group().queryAllByRole("listitem")).toEqual([]);
  await userEvent.click(lane().getByRole("link", { name: "Agents" }));
  const rows = group().getAllByRole("listitem");
  expect(rows.map((row) => row.querySelector(".ln-title")?.textContent)).toEqual([
    "T28 waits for claude-juno", "T28 waits for grok-pike", "Wake of codex-fern ran out", "Ship part 40", "Wake request from codex-otto",
  ]);
  expect(rows.map((row) => row.querySelector(".ln-stuck") !== null)).toEqual([true, true, true, false, false]);
  await userEvent.click(lane().getByRole("button", { name: /^Board: lantern/ }));
  expect(lane().getByRole("menuitemradio", { name: "lantern claude-iris 5 for you" })).toBeTruthy();
  expect(lane().getByRole("menuitemradio", { name: "harbor codex-otto" })).toBeTruthy();
});

it("gives a silent agent the same reason on the Dashboard and on the Agents page, not that of a task that waits for the merge", async () => {
  const silent: PresenceItem = {
    name: "codex-otto", kind: "codex", roles: [], team: null, status: "quiet", status_since: null, last_seen_at: null, claims: [], claims_more: false, reviews_owed: [], reviews_more: false,
    unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, wake: null, needs_you: true, fix: paste("Codex"),
    not_listening: { idle_seconds: 3600, oldest_event: "e-6", oldest_task: "T40", oldest_at: "2026-12-08T10:00:00Z", reason: "action" },
  };
  // T40 is ready to merge: `not_listening` still names it, the item does not.
  const scene = { tasks: 1, agents: [silent], unreachable: [lost("codex-otto", { state: "no_answer", work: "assignment", subject: { kind: "task", id: "T14", title: "Follow the last review" }, more: 3, fix: paste("Codex") })] };
  open({ url: "/agents?board=lantern", ...scene });
  await waitFor(() => expect(document.querySelector(".agent-alert")?.textContent).toMatch(/T14/));
  const reason = document.querySelector(".agent-alert")?.textContent;
  expect(content().queryByText("T40")).toBeNull();
  cleanup();
  open({ url: "/dashboard?board=lantern", ...scene });
  const item = (await dashboard()).getByText("codex-otto").closest("li");
  expect([...item!.querySelectorAll("p")].map((node) => node.textContent)).toEqual(["codex-otto · Open its Codex chat and paste:", reason]);
});

it("shows every problem in the side list, also when there are more than it holds of other things", async () => {
  open({ url: "/?board=lantern", tasks: 5, unreachable: Array.from({ length: 7 }, (_, n) => lost(`agent-${n}`)) });
  await lane().findAllByRole("link", { name: /waits for agent-/ });
  expect(document.querySelectorAll("section[data-key='needs_you'] .ln-stuck")).toHaveLength(7);
  expect(group().getByRole("heading").textContent).toContain("12");
});

it("a click on a problem leads to its item and marks it", async () => {
  for (const [name, id] of [[/Wake of codex-fern ran out/, "needs-wake-codex-fern"], [/T28 waits for claude-juno/, "needs-reach-claude-juno"]] as const) {
    open({ url: "/?board=lantern", unreachable: [lost("claude-juno")], wakes: [wakeEnd("codex-fern")] });
    await userEvent.click(await lane().findByRole("link", { name }));
    expect(window.location.hash).toBe(`#${id}`);
    await waitFor(() => expect(document.activeElement?.id).toBe(id));
    expect([...document.querySelectorAll("[data-marked]")].map((node) => node.id)).toEqual([id]);
    cleanup();
  }
});

it("all is well: one line, no number, no dot, no empty heading", async () => {
  open({ url: "/dashboard?board=lantern" });
  expect((await dashboard()).getByText("Nothing waits for you")).toBeTruthy();
  expect(health()).toBe("All is well in lantern");
  expect(content().getByRole("heading", { level: 2, name: "Needs you" }).querySelector("[data-clear]")).toBeTruthy();
  expect(content().queryAllByRole("heading", { level: 3 })).toEqual([]);
  expect(screen.queryByRole("img", { name: "another board needs you" })).toBeNull();
});

it("with one project the line needs no name", async () => {
  open({ url: "/dashboard", alone: true });
  await dashboard();
  expect(health()).toBe("All is well");
});

it("says what waits in another project, with its link, a dot beside the name and its number in the menu", async () => {
  open({ url: "/dashboard?board=harbor", tasks: 1, unreachable: [lost("claude-juno")], more: { pier: { count: 4, capped: true }, quay: { count: 0, capped: true } } });
  await waitFor(() => expect(health()).toBe("All is well in harbor2 need you in lanternat least 4 need you in pier"));
  expect(content().getByRole("link", { name: "2 need you in lantern" }).getAttribute("href")).toBe("/dashboard?board=lantern#needs-all");
  const button = lane().getByRole("button", { name: "Board: harbor, another board needs you" });
  expect(button.querySelector(".ln-elsewhere")).toBeTruthy();
  await userEvent.click(button);
  expect(lane().getAllByRole("menuitemradio").map((item) => item.querySelector(".ln-waits")?.firstChild?.textContent ?? "")).toEqual(["", "2", "4+", ""]);
  expect(lane().getByRole("menuitemradio", { name: "pier codex-otto at least 4 for you" })).toBeTruthy();
});

it("the link to another project moves the reader to its list, not to the top of the page", async () => {
  open({ url: "/dashboard?board=harbor", tasks: 1, unreachable: [lost("claude-juno")] });
  await userEvent.click(await content().findByRole("link", { name: "2 need you in lantern" }));
  await waitFor(() => expect(document.activeElement).toBe(content().getByRole("region", { name: /^Needs you/ })));
});

it("a project whose number is not known gives no dot and is not named", async () => {
  open({ url: "/dashboard?board=lantern", harbor: { count: 0, capped: true } });
  await dashboard();
  expect(health()).toBe("All is well in lantern");
  expect(document.querySelector(".ln-elsewhere")).toBeNull();
});

it("never says that all is well when the board could not check everything", async () => {
  open({ url: "/dashboard?board=lantern", capped: true });
  expect((await dashboard()).getByText("The board could not check everything. There may be more.")).toBeTruthy();
  expect(health()).toBe("lantern");
  expect(group().getByRole("heading").textContent).toBe("Needs you?View all");
  expect(document.body.textContent).not.toMatch(/all is well|nothing wait/i);
});

it("on a phone the tab has the same number, and More has the dot and the numbers of the projects", async () => {
  narrow = true;
  open({ url: "/dashboard?board=harbor#needs-you", harbor: { count: 0, capped: false }, tasks: 1, unreachable: [lost("claude-juno")] });
  const tabs = within(screen.getByRole("navigation", { name: "Tabs" }));
  const more = await tabs.findByRole("button", { name: "More, another board needs you" });
  await userEvent.click(more);
  await userEvent.click(tabs.getByRole("button", { name: "lantern claude-iris 2 for you" }));
  expect((await tabs.findByRole("link", { name: /Needs you/ })).textContent).toBe("Needs you2");
  await waitFor(() => expect(health()).toBe("1 problem in lantern"));
});

it("Workspace and All tasks say that things wait which are no tasks, and lead to them", async () => {
  open({ url: "/?board=lantern", unreachable: [lost("claude-juno")], requests: ["codex-otto"] });
  expect(await content().findByRole("heading", { level: 1, name: "2 things need you." })).toBeTruthy();
  expect(content().getByRole("link", { name: "Open the Dashboard" }).getAttribute("href")).toBe("/dashboard?board=lantern#needs-all");
  cleanup();
  open({ url: "/all?board=lantern&group=needs_you", tasks: 1, unreachable: [lost("claude-juno")] });
  const note = await content().findByText(/1 thing also needs you\./);
  expect(within(note).getByRole("link", { name: "Open the Dashboard" }).getAttribute("href")).toBe("/dashboard?board=lantern#needs-all");
});
