// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, createFixtureAdapter, DataProvider, useLane, type LaneView, type ReadAdapter, type TaskSummary } from "../data";
import { needsOf } from "../features/lane/fixtures";
import { App } from "./app";
import type { ViewRoute } from "./view-route";

function start(url: string): void {
  window.history.replaceState(null, "", url);
}

const here = (): string => `${window.location.pathname}${window.location.search}`;
const back = (url: string) =>
  act(() => {
    window.history.replaceState(null, "", url);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });

/** The sample adapter the data layer ships: board "board" holds T71; board "web" holds T91 and T90. */
function mount(adapter: ReadAdapter = createFixtureAdapter(), onUnauthorized?: () => void) {
  return render(
    <DataProvider adapter={adapter} onUnauthorized={onUnauthorized}>
      <App />
    </DataProvider>,
  );
}
function mountViews(views: Parameters<typeof App>[0]["views"], adapter: ReadAdapter = createFixtureAdapter()) {
  return render(
    <DataProvider adapter={adapter}>
      <App views={views} />
    </DataProvider>,
  );
}
const fail = (status: number): ApiError => new ApiError(status, status === 401 ? "unauthorized" : status === 0 ? "connection_error" : "internal_error", "The read request failed.");
const taskTitle = (name: RegExp) => screen.findByRole("heading", { level: 2, name });
const lane = () => document.querySelector("[data-column='lane']") as HTMLElement;
/** The real Activity view's first group, once its read answers. */
const activityGroup = () => within(document.querySelector("[data-column='content']") as HTMLElement).findAllByRole("article", {}, { timeout: 3000 }).then(([first]) => first);
const content = () => document.querySelector("[data-column='content']") as HTMLElement;
const group = (name: string) => within(lane()).getByRole("region", { name });

it("builds an All tasks link for the agent name in the current board", async () => {
  start("/agents?board=web");
  mountViews({ AgentsTab: ({ agentHref }) => <a href={agentHref?.("codex-coordinator")}>Agent tasks</a> });
  const link = await screen.findByRole("link", { name: "Agent tasks" });
  const target = new URL(link.getAttribute("href") ?? "", window.location.origin);
  expect(target.pathname).toBe("/all");
  expect([...target.searchParams]).toEqual(expect.arrayContaining([["q", "codex-coordinator"], ["board", "web"]]));
  expect(target.searchParams.has("group")).toBe(false);
});

const summary = (id: string, title: string, extra: Partial<TaskSummary> = {}): TaskSummary => ({
  id, board: "board", title, state: "building", builder: null, reviewer: null, latest_event_id: null, latest_event_at: "2026-08-01T00:00:12Z", ...extra,
});
/** The fixture adapter with a lane of our choosing for the board "board". */
function withLane(groups: LaneView["groups"], base: ReadAdapter = createFixtureAdapter(), requests: string[] = []): ReadAdapter {
  const view = (): LaneView => structuredClone({ groups, needs_you: needsOf(groups, requests, "2026-08-01T00:00:12Z") });
  return { ...base, lane: async (query, signal) => (query?.board === "board" ? view() : base.lane(query, signal)) };
}
const ASKED: LaneView["groups"] = [
  { key: "needs_you", count: 2, preview: [summary("T71", "Bind the window after an ordinary join", { owner_next: true }), summary("T72", "Pick the idle timeout", { owner_next: true })] },
  { key: "in_motion", count: 1, preview: [summary("T73", "Group results in the palette", { builder: "codex-a" })] },
];

/** Nothing waits for the owner, one task is in motion. */
const QUIET: LaneView["groups"] = [
  { key: "needs_you", count: 0, preview: [] },
  { key: "in_motion", count: 1, preview: [summary("T73", "Group results in the palette", { builder: "codex-a" })] },
];

let narrow = false;
beforeEach(() => {
  localStorage.clear();
  narrow = false;
  window.matchMedia = (query: string) =>
    ({ matches: narrow && query.includes("max-width"), media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined }) as MediaQueryList;
  start("/");
});
afterEach(cleanup);

it("is two columns, the lane and the content, with no rail, task list column or top bar", async () => {
  mount();
  await within(lane()).findByRole("region", { name: "In motion" });
  expect(document.querySelector(".ab-shell")).not.toBeNull();
  expect(document.querySelector(".layout, [data-pane]")).toBeNull();
  expect(screen.queryByRole("navigation", { name: "Switch view" })).toBeNull();
  expect(within(lane()).getByRole("navigation", { name: "Views" })).toBeTruthy();
  expect(screen.getByRole("navigation", { name: "Tabs" })).toBeTruthy();
});

it("opens the task from the URL on live reads, marks its lane row, and names it in the header", async () => {
  start("/tasks/T71");
  mount();
  expect(await taskTitle(/Bind the window after an ordinary join/)).toBeTruthy();
  const row = await within(lane()).findByRole("link", { name: /Bind the window after an ordinary join/ });
  expect(row.getAttribute("aria-current")).toBe("true");
  expect(row.getAttribute("href")).toBe("/tasks/T71");
  expect(content().querySelector(".ab-ctx")?.textContent).toContain("T71");
  expect(document.querySelector("[data-stub]")).toBeNull();
});

it("a lane row click opens its task with a new history entry, and Back returns", async () => {
  const user = userEvent.setup();
  start("/tasks/T90?board=web");
  mount();
  await taskTitle(/Build the workspace shell/);
  const before = window.history.length;
  await user.click(await within(lane()).findByRole("link", { name: /Build the task workspace/ }));
  expect(here()).toBe("/tasks/T91?board=web");
  expect(window.history.length).toBe(before + 1);
  expect(await taskTitle(/Build the task workspace/)).toBeTruthy();
});

it("rows read from the lane read: exact counts, owner rows that ask you, and View all into the filter", async () => {
  start("/tasks/T73");
  mount(withLane(ASKED));
  const needs = await within(lane()).findByRole("region", { name: "Needs you" });
  await within(needs).findByRole("link", { name: /Pick the idle timeout/ });
  expect(within(needs).getByText("2")).toBeTruthy();
  expect(within(needs).getByRole("link", { name: /Pick the idle timeout/ }).textContent).toContain("Asks you");
  expect(within(needs).getByRole("link", { name: "View all Needs you" }).getAttribute("href")).toBe("/dashboard#needs-all");
  expect(within(group("In motion")).getByRole("link", { name: /Group results/ }).textContent).toContain("codex-a building");
});

it("Workspace with nothing waiting is the all-clear page with today's merges counted", async () => {
  mount(withLane(QUIET));
  expect(await within(content()).findByRole("heading", { level: 1, name: "You're caught up." })).toBeTruthy();
  expect(within(content()).getByText(/No merges yet today/)).toBeTruthy();
  expect(here()).toBe("/?board=board");
});

it("Workspace on a desktop opens the first task that needs you, replacing the bare entry", async () => {
  const before = window.history.length;
  mount(withLane(ASKED));
  await vi.waitFor(() => expect(here()).toBe("/tasks/T71?board=board"));
  expect(window.history.length).toBe(before);
  expect(await taskTitle(/Bind the window/)).toBeTruthy();
});

it("Workspace on a phone lists the lane groups as the page, and stays on it", async () => {
  narrow = true;
  mount(withLane(ASKED));
  const page = await vi.waitFor(() => {
    const node = content().querySelector(".ab-phone-lane");
    if (node === null) throw new Error("no phone lane yet");
    return node as HTMLElement;
  });
  expect(within(page).getByRole("region", { name: "Needs you" })).toBeTruthy();
  expect(here()).toBe("/?board=board");
  // The search lives in the header on a phone, not in the hidden lane.
  expect(within(lane()).queryByRole("button", { name: /Search/ })).toBeNull();
  expect(within(content()).getByRole("button", { name: /Search/ })).toBeTruthy();
});

it("the phone tab bar badges the Needs you count", async () => {
  mount(withLane(ASKED));
  const tabs = screen.getByRole("navigation", { name: "Tabs" });
  const needs = within(tabs).getByRole("link", { name: /Needs you/ });
  await vi.waitFor(() => expect(needs.textContent).toContain("2"));
  expect(needs.getAttribute("href")).toBe("/dashboard?board=board#needs-you");
});

it("the header arrows walk the lane order and replace the history entry", async () => {
  const user = userEvent.setup();
  start("/tasks/T72");
  mount(withLane(ASKED));
  await within(lane()).findByRole("link", { name: /Pick the idle timeout/ });
  const before = window.history.length;
  await user.click(screen.getByRole("button", { name: /Next task/ }));
  expect(here()).toBe("/tasks/T73");
  expect((screen.getByRole("button", { name: /Next task/ }) as HTMLButtonElement).disabled).toBe(true);
  await user.click(screen.getByRole("button", { name: /Previous task/ }));
  await user.click(screen.getByRole("button", { name: /Previous task/ }));
  expect(here()).toBe("/tasks/T71");
  expect((screen.getByRole("button", { name: /Previous task/ }) as HTMLButtonElement).disabled).toBe(true);
  expect(window.history.length).toBe(before);
});

it("a task outside the lane previews shows no arrows", async () => {
  start("/tasks/T99");
  mount(withLane(ASKED));
  await within(lane()).findByRole("link", { name: /Pick the idle timeout/ });
  expect(screen.queryByRole("button", { name: /Next task/ })).toBeNull();
});

it("j and k move focus along the lane rows from the open task, and Enter opens the focused one", async () => {
  const user = userEvent.setup();
  start("/tasks/T71");
  mount(withLane(ASKED));
  await within(lane()).findByRole("link", { name: /Pick the idle timeout/ });
  await user.keyboard("j");
  expect(document.activeElement?.textContent).toContain("Pick the idle timeout");
  await user.keyboard("j");
  expect(document.activeElement?.textContent).toContain("Group results");
  await user.keyboard("k");
  expect(document.activeElement?.textContent).toContain("Pick the idle timeout");
  expect(here()).toBe("/tasks/T71");
  await user.keyboard("{Enter}");
  expect(here()).toBe("/tasks/T72");
});

it("/ opens the search when the view has no search field of its own", async () => {
  const user = userEvent.setup();
  mount();
  await within(lane()).findByRole("region", { name: "In motion" });
  await user.keyboard("/");
  expect(screen.getByRole("dialog")).toBeTruthy();
});

it("Command-K finds tasks from the lane and agents from presence, and navigates to the choice", async () => {
  const user = userEvent.setup();
  mount();
  await within(lane()).findByRole("link", { name: /Bind the window/ });
  await user.keyboard("{Meta>}k{/Meta}");
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "T71");
  await user.keyboard("{Enter}");
  expect(here()).toBe("/tasks/T71?board=board");
  await user.keyboard("{Meta>}k{/Meta}");
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "codex-a");
  expect(screen.getByRole("option", { name: /agent/ })).toBeTruthy();
  await user.keyboard("{Enter}");
  expect(here()).toBe("/agents/codex-a?board=board");
});

it("the lane counts All tasks from the overview and its footer says who is working", async () => {
  start("/?board=web");
  mount();
  const views = within(lane()).getByRole("navigation", { name: "Views" });
  await vi.waitFor(() => expect(within(views).getByRole("link", { name: /All tasks/ }).textContent).toContain("2"));
  const foot = within(lane()).getByRole("contentinfo");
  await vi.waitFor(() => expect(foot.textContent).toContain("1 working"));
});

it("each view has its own URL, and Dashboard and Agents are the real screens with the resolved board", async () => {
  const user = userEvent.setup();
  start("/?board=web");
  mount();
  const views = within(lane()).getByRole("navigation", { name: "Views" });
  await user.click(within(views).getByRole("link", { name: "Dashboard" }));
  expect(here()).toBe("/dashboard?board=web");
  expect(within(views).getByRole("link", { name: "Dashboard" }).getAttribute("aria-current")).toBe("page");
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
  await user.click(within(views).getByRole("link", { name: "Agents" }));
  expect(here()).toBe("/agents?board=web");
  expect(await screen.findByRole("heading", { level: 1, name: "Agents" })).toBeTruthy();
  expect((await screen.findAllByText("builder-sonnet-s3b")).length).toBeGreaterThan(0);
  back("/dashboard?board=web");
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
});

it("hands the tabs the resolved board and a task link builder", async () => {
  const seen: { board?: string; href?: string }[] = [];
  const DashboardTab = (props: { board?: string; taskHref?: (id: string) => string }): ReactElement => {
    seen.push({ board: props.board, href: props.taskHref?.("T1") });
    return <p>dashboard</p>;
  };
  start("/dashboard?board=web");
  render(<App views={{ DashboardTab }} />);
  await screen.findByText("dashboard");
  expect(seen.at(-1)).toEqual({ board: "web", href: "/tasks/T1?board=web" });
});

it("mounts Activity at /activity and All tasks at /all with the resolved board, and folds the lane", async () => {
  const seen: Record<string, unknown>[] = [];
  const ActivityView = ({ board }: { board: string }): ReactElement => {
    seen.push({ activity: board });
    return <p>activity view</p>;
  };
  const AllTasksView = ({ board, route }: { board: string; route: ViewRoute }): ReactElement => {
    seen.push({ all: board, group: route.search.get("group") });
    return <p>all tasks view</p>;
  };
  start("/activity");
  const { unmount } = mountViews({ ActivityView, AllTasksView });
  await screen.findByText("activity view");
  expect(seen.at(-1)).toEqual({ activity: "board" });
  const folded = await within(lane()).findByRole("navigation", { name: "Task groups" });
  expect(within(lane()).queryByRole("region", { name: "In motion" })).toBeNull();
  expect(within(folded).getByRole("link", { name: /In motion/ }).getAttribute("href")).toBe("/all?board=board&group=in_motion");
  unmount();
  start("/all?board=board&group=stuck");
  mountViews({ ActivityView, AllTasksView });
  await screen.findByText("all tasks view");
  expect(seen.at(-1)).toEqual({ all: "board", group: "stuck" });
  expect(content().querySelector(".ab-ctx")?.textContent).toContain("All tasks");
});

it("passes the story glyph slot to the lane rows", async () => {
  const glyph = vi.fn((task: TaskSummary) => <i data-glyph={task.id} />);
  mountViews({ glyph });
  await vi.waitFor(() => expect(document.querySelector("[data-glyph='T71']")).not.toBeNull());
});

it("switches board from the lane menu, drops the open task, and Back brings it back", async () => {
  const user = userEvent.setup();
  start("/tasks/T71?board=board");
  mount();
  await taskTitle(/Bind the window/);
  await user.click(await within(lane()).findByRole("button", { name: "Board: Agent Board" }));
  await user.click(screen.getByRole("menuitemradio", { name: /Web v2/ }));
  expect(here()).toBe("/?board=web");
  expect(await within(lane()).findByRole("link", { name: /Build the task workspace/ })).toBeTruthy();
  back("/tasks/T71?board=board");
  expect(await taskTitle(/Bind the window/)).toBeTruthy();
});

it("choosing the board you are already on keeps the selection", async () => {
  const user = userEvent.setup();
  start("/tasks/T71?board=board");
  mount();
  await taskTitle(/Bind the window/);
  await user.click(await within(lane()).findByRole("button", { name: "Board: Agent Board" }));
  await user.click(screen.getByRole("menuitemradio", { name: /Agent Board/ }));
  expect(here()).toBe("/tasks/T71?board=board");
  expect(screen.queryByRole("menu")).toBeNull();
});

it("a task the server does not show says so in the content", async () => {
  start("/tasks/T404");
  mount();
  const missing = await within(content()).findByRole("alert");
  expect(missing.textContent).toContain("Task T404 was not found");
});

it("keeps direct Docs routes and their query intact, and has no Docs link", () => {
  mount();
  expect(screen.queryAllByRole("link", { name: "Docs", hidden: true })).toHaveLength(0);
  back("/docs");
  expect(here()).toBe("/docs");
  expect(document.querySelector("[data-stub='the Docs tab']")).not.toBeNull();
  back("/docs/architecture?v=3&diff=2");
  expect(screen.getByText("Doc: architecture")).toBeTruthy();
});

it("hands the mounted task view its id and route, and the docs tab its route", async () => {
  const seen: Record<string, unknown>[] = [];
  const TaskView = (props: { taskId: string; route: ViewRoute }): ReactElement => {
    seen.push({ task: props.taskId, hash: props.route.hash });
    return <p>task view</p>;
  };
  const DocsTab = ({ route }: { route: ViewRoute }): ReactElement => {
    seen.push({ docs: route.params, search: route.search.toString(), hash: route.hash });
    return <p>docs tab</p>;
  };
  start("/tasks/T71#m-pass");
  const { unmount } = render(<App views={{ TaskView, DocsTab }} />);
  await screen.findByText("task view");
  expect(seen.at(-1)).toEqual({ task: "T71", hash: "m-pass" });
  unmount();
  start("/docs/DOC-1?diff=1..2&v=2#overview");
  render(<App views={{ TaskView, DocsTab }} />);
  expect(seen.at(-1)).toEqual({ docs: { id: "DOC-1" }, search: "diff=1..2&v=2", hash: "overview" });
  back("/docs/DOC-7");
  expect(seen.at(-1)).toEqual({ docs: { id: "DOC-7" }, search: "", hash: "" });
});

it("never reads task text as markup", async () => {
  start("/tasks/T71");
  mount();
  await taskTitle(/Bind the window/);
  expect(document.querySelector("script, img, iframe")).toBeNull();
  fireEvent.keyDown(window, { key: "x" });
});

it("while the lane loads: skeleton rows in the lane and the content, never a zero or the all-clear", async () => {
  const base = createFixtureAdapter();
  mount({ ...base, lane: () => new Promise<LaneView>(() => undefined) });
  await vi.waitFor(() => expect(within(lane()).getByRole("status", { name: "Loading tasks" })).toBeTruthy());
  expect(within(content()).getByRole("status", { name: "Loading" })).toBeTruthy();
  expect(screen.queryByText("You're caught up.")).toBeNull();
  expect(screen.queryByText("Nothing waiting")).toBeNull();
});

it("a lane that cannot be read says what happened and what to do, with Retry, and recovers", async () => {
  const user = userEvent.setup();
  const base = withLane(QUIET);
  let down = true;
  mount({ ...base, lane: async (query, signal) => (down ? Promise.reject(fail(500)) : base.lane(query, signal)) });
  const page = await within(content()).findByRole("alert");
  expect(within(page).getByRole("heading", { level: 1, name: "Could not load the board" })).toBeTruthy();
  expect(within(lane()).getByText("Could not load tasks.")).toBeTruthy();
  expect(within(lane()).queryByRole("status", { name: "Loading tasks" })).toBeNull();
  down = false;
  await user.click(within(page).getByRole("button", { name: "Retry" }));
  expect(await within(content()).findByRole("heading", { level: 1, name: "You're caught up." }, { timeout: 4000 })).toBeTruthy();
});

it("a board that did not answer the first time is named unreachable, with the command that starts it", async () => {
  const base = createFixtureAdapter();
  mount({ ...base, lane: async () => Promise.reject(fail(0)) });
  expect(await within(content()).findByRole("heading", { level: 1, name: "Board unreachable" })).toBeTruthy();
  expect(within(content()).getByText("board up")).toBeTruthy();
  expect(within(lane()).getByText("Could not load tasks.")).toBeTruthy();
});

it("a lane refresh that fails keeps the lane, says when it last updated, and retries only the lane", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = false;
  // A 4xx the cache does not retry by itself, so only the Retry button can repeat the read.
  const lanes = vi.fn((query: Parameters<ReadAdapter["lane"]>[0], signal?: AbortSignal) => (down ? Promise.reject(fail(400)) : base.lane(query, signal)));
  const overviews = vi.fn(base.overview);
  let refresh = () => undefined as void;
  function Watch() {
    refresh = useLane("board").refresh;
    return null;
  }
  render(
    <DataProvider adapter={{ ...base, lane: lanes, overview: overviews }}>
      <App />
      <Watch />
    </DataProvider>,
  );
  await within(lane()).findByRole("link", { name: /Bind the window/ });
  down = true;
  act(() => refresh());
  const note = await within(content()).findByText("Could not refresh.");
  const stale = note.closest("[role='status']") as HTMLElement;
  expect(within(stale).getByText(/^Updated \d\d:\d\d$/)).toBeTruthy();
  expect(within(lane()).getByRole("link", { name: /Bind the window/ })).toBeTruthy();
  down = false;
  const calls = lanes.mock.calls.length;
  const others = overviews.mock.calls.length;
  await user.click(within(stale).getByRole("button", { name: "Retry" }));
  await vi.waitFor(() => expect(within(content()).queryByText("Could not refresh.")).toBeNull(), { timeout: 3000 });
  expect(lanes.mock.calls.length).toBe(calls + 1);
  expect(overviews.mock.calls.length).toBe(others);
});

it("a board with no tasks shows the command that opens the first one", async () => {
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = {
    ...base,
    boards: async () => ({ items: [{ id: "new", label: "New board", lead: null, needs_you: { count: 0, capped: false } }], next_cursor: null }),
    overview: async () => {
      const seed = await base.overview("web");
      const none = { items: [], next_cursor: null };
      const counts = Object.fromEntries(Object.keys(seed.counts).map((state) => [state, { count: 0, capped: false }])) as typeof seed.counts;
      return { ...seed, board: "new", counts, tasks: none, activity: none, pending: none };
    },
    lane: async () => ({ groups: ["needs_you", "stuck", "in_motion", "discussions", "ready", "merged_today"].map((key) => ({ key: key as LaneView["groups"][number]["key"], count: 0, preview: [] })), needs_you: needsOf([]) }),
    presence: async () => ({ items: [], next_cursor: null }),
  };
  mount(adapter);
  expect(await within(content()).findByRole("heading", { level: 1, name: "Open your first task" })).toBeTruthy();
  // The instruction names the board's id, not its display label.
  expect(within(content()).getByText(/Join channel new as lead/)).toBeTruthy();
});

it("a board list that cannot be read, with no board in the URL, is an error page with Retry", async () => {
  const base = createFixtureAdapter();
  mount({ ...base, boards: async () => Promise.reject(fail(500)) });
  expect(await within(content()).findByRole("alert")).toBeTruthy();
  expect(within(content()).getByRole("button", { name: "Retry" })).toBeTruthy();
});

it("a 401 from the read API hands over to the sign-in redirect", async () => {
  const unauthorized = vi.fn();
  const base = createFixtureAdapter();
  mount({ ...base, lane: async () => Promise.reject(fail(401)) }, unauthorized);
  await vi.waitFor(() => expect(unauthorized).toHaveBeenCalled());
});

it("a task that fails to load shows the failure with Retry instead of loading forever", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const adapter: ReadAdapter = { ...base, taskDetail: async (id, signal) => (down ? Promise.reject(fail(500)) : base.taskDetail(id, signal)) };
  start("/tasks/T71");
  mount(adapter);
  const alert = await screen.findByText((_, el) => el?.tagName === "P" && !!el.textContent?.includes("Could not load T71"));
  down = false;
  await user.click(within(alert.parentElement as HTMLElement).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("heading", { level: 2, name: /Bind the window/ }, { timeout: 5000 })).toBeTruthy();
});

it("a task whose history cannot be read shows the failure with Retry instead of loading forever", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const adapter: ReadAdapter = { ...base, thread: async (id, query, signal) => (down ? Promise.reject(fail(503)) : base.thread(id, query, signal)) };
  start("/tasks/T71");
  mount(adapter);
  const alert = await screen.findByText((_, el) => el?.tagName === "P" && !!el.textContent?.includes("Could not load T71"));
  down = false;
  await user.click(within(alert.parentElement as HTMLElement).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("heading", { level: 2, name: /Bind the window/ }, { timeout: 5000 })).toBeTruthy();
});

it("every same-task link in the story is fragment-only, so board, space and query survive every native action", async () => {
  const scoped = "/tasks/T71?space=web-v2&board=board&mode=compact&&v=%2f";
  start(scoped);
  mount();
  await taskTitle(/Bind the window/);
  const sameTask = [
    ...(await screen.findAllByRole("link", { name: /^Fix round/ })),
    ...screen.getAllByRole("link", { name: /^(Passed on|Findings on)/ }),
    ...screen.getAllByRole("link", { name: /^Link to / }),
  ];
  expect(sameTask.length).toBeGreaterThanOrEqual(3);
  for (const link of sameTask) {
    expect(link.getAttribute("href")).toMatch(/^#m-[a-z]+(-\d+)?$/);
    const resolved = new URL((link as HTMLAnchorElement).href);
    expect(`${resolved.pathname}${resolved.search}`).toBe(scoped);
  }
});

it("the task story opens the milestone named by the shell route's hash", async () => {
  start("/tasks/T71#m-brief");
  mount();
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  expect(document.getElementById("m-brief")?.getAttribute("data-target")).toBe("true");
});

// ---- Boards, phone reach and partial reads ----

it("no visible boards: says so with a Refresh, and reads nothing for a board", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let boards: Awaited<ReturnType<ReadAdapter["boards"]>>["items"] = [];
  const scoped = vi.fn();
  const adapter: ReadAdapter = {
    ...base,
    boards: async () => ({ items: boards, next_cursor: null }),
    lane: async (query, signal) => (scoped("lane", query?.board), base.lane(query, signal)),
    overview: async (board, signal) => (scoped("overview", board), base.overview(board, signal)),
    presence: async (query, signal) => (scoped("presence", query?.board), base.presence(query, signal)),
  };
  mount(adapter);
  expect(await within(content()).findByRole("heading", { level: 1, name: "No project yet" })).toBeTruthy();
  expect(within(lane()).queryByRole("status", { name: "Loading tasks" })).toBeNull();
  expect(within(lane()).getByText("No boards")).toBeTruthy();
  expect(scoped).not.toHaveBeenCalled();
  boards = [{ id: "web", label: "Web v2", lead: null, needs_you: { count: 0, capped: false } }];
  await user.click(within(content()).getByRole("button", { name: "Refresh" }));
  expect(await within(lane()).findByRole("link", { name: /Build the task workspace/ }, { timeout: 4000 })).toBeTruthy();
});

it("while the board list loads, no lane, overview or presence read goes out unscoped", async () => {
  const base = createFixtureAdapter();
  let release = () => undefined as void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const boardsSeen: (string | undefined)[] = [];
  const adapter: ReadAdapter = {
    ...base,
    boards: async (query, signal) => (await gate, base.boards(query, signal)),
    lane: async (query, signal) => (boardsSeen.push(query?.board), base.lane(query, signal)),
    overview: async (board, signal) => (boardsSeen.push(board), base.overview(board, signal)),
    presence: async (query, signal) => (boardsSeen.push(query?.board), base.presence(query, signal)),
  };
  mount(adapter);
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(boardsSeen).toEqual([]);
  release();
  await within(lane()).findByRole("link", { name: /Bind the window/ });
  expect(boardsSeen.length).toBeGreaterThan(0);
  expect(boardsSeen.every((board) => board === "board")).toBe(true);
});

it("a task link with no board opens in the task's own board and keeps it for what follows", async () => {
  const base = createFixtureAdapter();
  const lanes: (string | undefined)[] = [];
  start("/tasks/T90");
  mount({ ...base, lane: async (query, signal) => (lanes.push(query?.board), base.lane(query, signal)) });
  await vi.waitFor(() => expect(here()).toBe("/tasks/T90?board=web"));
  expect(await within(lane()).findByRole("button", { name: "Board: Web v2" })).toBeTruthy();
  const row = await within(lane()).findByRole("link", { name: /Build the task workspace/ });
  expect(row.getAttribute("href")).toBe("/tasks/T91?board=web");
  expect(lanes).not.toContain("board");
});

it("on a phone, More holds the board choices: switching boards pushes a new entry and keeps the view", async () => {
  narrow = true;
  const user = userEvent.setup();
  start("/activity");
  mount();
  await activityGroup();
  const before = window.history.length;
  await user.click(within(screen.getByRole("navigation", { name: "Tabs" })).getByRole("button", { name: "More" }));
  const choices = screen.getByRole("group", { name: "Boards" });
  expect(within(choices).getByRole("button", { name: /Agent Board/ }).getAttribute("aria-pressed")).toBe("true");
  await user.click(within(choices).getByRole("button", { name: /Web v2/ }));
  expect(here()).toBe("/activity?board=web");
  expect(window.history.length).toBe(before + 1);
  expect(screen.queryByRole("group", { name: "Boards" })).toBeNull();
  back("/activity?board=board");
  expect(here()).toBe("/activity?board=board");
});

it("on a phone, a first lane failure shows its Retry in the content, even on a task", async () => {
  narrow = true;
  const base = createFixtureAdapter();
  start("/tasks/T71");
  mount({ ...base, lane: async () => Promise.reject(fail(500)) });
  await taskTitle(/Bind the window/);
  const note = await within(content()).findByText("Could not load tasks.");
  expect(within(note.closest("[role='status']") as HTMLElement).getByRole("button", { name: "Retry" })).toBeTruthy();
});

it("puts two board notices in one box, and leaves the wake note outside it", async () => {
  narrow = true;
  const base = withLane(ASKED, createFixtureAdapter(), ["codex-builder"]);
  start("/all?group=needs_you");
  mount({
    ...base,
    lane: async () => Promise.reject(fail(500)),
    overview: async () => Promise.reject(fail(500)),
  });
  const tasks = await within(content()).findByText("Could not load tasks.");
  const count = await within(content()).findByText("Could not load the board's task count.");
  const box = tasks.closest(".ab-notices");
  expect(box).not.toBeNull();
  expect(count.closest(".ab-notices")).toBe(box);
});

it("the wake note on All tasks is not a board notice", async () => {
  start("/all?group=needs_you");
  mount(withLane(ASKED, createFixtureAdapter(), ["codex-builder"]));
  const note = await within(content()).findByText(/1 wake request also needs you/);
  expect(note.closest(".ab-notices")).toBeNull();
});

it("a presence read that fails never says no one is working, and retries that read", async () => {
  const base = createFixtureAdapter();
  let down = true;
  const presence = vi.fn(async (query: Parameters<ReadAdapter["presence"]>[0], signal?: AbortSignal) => (down ? Promise.reject(fail(400)) : base.presence(query, signal)));
  mount({ ...base, presence });
  const foot = within(lane()).getByRole("contentinfo");
  await vi.waitFor(() => expect(foot.textContent).toContain("Working unknown"));
  expect(foot.textContent).not.toContain("No one working");
  down = false;
  await userEvent.setup().click(within(foot).getByRole("button", { name: "Retry" }));
  await vi.waitFor(() => expect(foot.textContent).toContain("1 working"));
});

it("one theme control per layout: the lane on a desktop, More on a phone", async () => {
  const user = userEvent.setup();
  const { unmount } = mount();
  await within(lane()).findByRole("region", { name: "In motion" });
  expect(screen.getAllByRole("group", { name: "Theme" })).toHaveLength(1);
  unmount();
  narrow = true;
  mount();
  await user.click(within(screen.getByRole("navigation", { name: "Tabs" })).getByRole("button", { name: "More" }));
  expect(screen.getAllByRole("group", { name: "Theme" })).toHaveLength(1);
  expect(within(lane()).queryByRole("group", { name: "Theme" })).toBeNull();
});

it("opening a task on the board already shown keeps the lane and repeats no board read", async () => {
  const base = createFixtureAdapter();
  const calls = { lane: 0, overview: 0, presence: 0 };
  let release = () => undefined as void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  const asked = withLane(ASKED, base);
  mount({
    ...base,
    // With one project the address never names it.
    boards: async () => ({ items: [{ id: "board", label: "Agent Board", lead: "observer", needs_you: { count: 0, capped: false } }], next_cursor: null }),
    lane: async (query, signal) => ((calls.lane += 1), asked.lane(query, signal)),
    overview: async (board, signal) => ((calls.overview += 1), base.overview(board, signal)),
    presence: async (query, signal) => ((calls.presence += 1), base.presence(query, signal)),
    taskDetail: async (id, signal) => (await held, base.taskDetail(id, signal)),
  });
  // A desktop opens the first Needs you task itself, with no board in the URL.
  await vi.waitFor(() => expect(here()).toBe("/tasks/T71"));
  await within(lane()).findByRole("region", { name: "Needs you" });
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(within(lane()).queryByRole("status", { name: "Loading tasks" })).toBeNull();
  expect(within(lane()).getByRole("region", { name: "Needs you" })).toBeTruthy();
  expect(calls).toEqual({ lane: 1, overview: 1, presence: 1 });
  release();
  await taskTitle(/Bind the window/);
  expect(calls).toEqual({ lane: 1, overview: 1, presence: 1 });
});

it("a failed Refresh on No boards says so and offers Retry", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = false;
  mount({ ...base, boards: async () => (down ? Promise.reject(fail(400)) : { items: [], next_cursor: null }) });
  await within(content()).findByRole("heading", { level: 1, name: "No project yet" });
  down = true;
  await user.click(within(content()).getByRole("button", { name: "Refresh" }));
  const note = await within(content()).findByText("Could not refresh the board list.");
  expect(within(note.closest("[role='status']") as HTMLElement).getByRole("button", { name: "Retry" })).toBeTruthy();
});

it("a slow task count does not hold back an all-clear the lane already proves", async () => {
  const base = createFixtureAdapter();
  mount({ ...withLane(QUIET, base), overview: () => new Promise(() => undefined) });
  expect(await within(content()).findByRole("heading", { level: 1, name: "You're caught up." })).toBeTruthy();
});

it("a board id longer than 64 characters stays in the URL for the next view", async () => {
  const user = userEvent.setup();
  const id = "b".repeat(65);
  const base = createFixtureAdapter();
  const lanes: (string | undefined)[] = [];
  start(`/activity?board=${id}`);
  mount({ ...base, lane: async (query, signal) => (lanes.push(query?.board), base.lane({ ...query, board: "board" }, signal)) });
  // No activity on this made-up board: wait for the lane's views instead of a group.
  await within(lane()).findByRole("navigation", { name: "Views" });
  await user.click(within(screen.getByRole("navigation", { name: "Views" })).getByRole("link", { name: /All tasks/ }));
  expect(here()).toBe(`/all?board=${id}`);
  expect(lanes.every((board) => board === id)).toBe(true);
});

// ---- The mounted Activity and All tasks views ----

it("/activity and /all mount the real views in the shell, scoped to the resolved board", async () => {
  start("/activity?board=board");
  const { unmount } = mount();
  expect(await activityGroup()).toBeTruthy();
  expect(content().querySelector(".act")).not.toBeNull();
  expect(content().querySelector("[data-stub]")).toBeNull();
  unmount();
  start("/all?board=web");
  mount();
  const page = await within(content()).findByRole("region", { name: "All tasks" });
  expect(await within(page).findByText(/Build the task workspace/)).toBeTruthy();
  expect(content().querySelector("[data-stub]")).toBeNull();
});

it("says what Activity lists beside its title, as the mock's header does", async () => {
  start("/activity?board=board");
  mount();
  expect(await activityGroup()).toBeTruthy();
  expect(content().querySelector(".ab-ctx .ab-detail")?.textContent).toBe("All tasks, newest first");
});

it("keeps every page title at the left, as on the desktop; a task keeps its back arrow in front", async () => {
  start("/activity?board=board");
  const { unmount } = mount();
  expect(await activityGroup()).toBeTruthy();
  expect(content().querySelector(".ab-ctx")?.hasAttribute("data-centred")).toBe(false);
  expect(content().querySelector(".ab-ctx")?.hasAttribute("data-feed-list")).toBe(true);
  unmount();
  start("/all?board=web");
  const all = mount();
  await within(content()).findByRole("region", { name: "All tasks" });
  expect(content().querySelector(".ab-ctx")?.hasAttribute("data-centred")).toBe(false);
  expect(content().querySelector(".ab-ctx")?.hasAttribute("data-feed-list")).toBe(true);
  all.unmount();
  start("/?board=web");
  const home = mount();
  await within(lane()).findByRole("region", { name: "In motion" });
  expect(document.querySelector(".ab-ctx")?.hasAttribute("data-centred")).toBe(false);
  expect(document.querySelector(".ab-ctx")?.hasAttribute("data-feed-list")).toBe(false);
  home.unmount();
  start("/tasks/T71?board=board");
  mount();
  expect(await screen.findByRole("link", { name: "Back to Workspace" })).toBeTruthy();
  expect(document.querySelector(".ab-ctx")?.hasAttribute("data-centred")).toBe(false);
});

it("draws the story glyph on Activity rows, a merged task's line complete as in All tasks", async () => {
  const base = createFixtureAdapter();
  const merged: ReadAdapter = {
    ...base,
    activity: async (query, signal) => {
      const page = await base.activity(query, signal);
      return { ...page, items: page.items.map((event) => (event.task_id === null ? event : { ...event, task_title: "Merged task", task_state: "done", owner_next: false })) };
    },
  };
  start("/activity?board=board");
  mount(merged);
  expect(await activityGroup()).toBeTruthy();
  await vi.waitFor(() => expect(content().querySelector(".a-lead .story-glyph")).not.toBeNull());
  expect(content().querySelector(".a-lead .story-glyph")?.getAttribute("data-tone")).toBe("complete");
  expect(content().querySelector(".a-blank")).toBeNull();
});

it("All tasks writes its filter to /all through the shell: board kept, one entry pushed, Back restores it", async () => {
  const user = userEvent.setup();
  start("/all?board=web");
  mount();
  const chips = await within(content()).findByRole("group", { name: "Status" });
  const before = window.history.length;
  await user.click(within(chips).getByRole("button", { name: /Stuck/ }));
  expect(window.location.pathname).toBe("/all");
  expect(new URLSearchParams(window.location.search).get("board")).toBe("web");
  expect(new URLSearchParams(window.location.search).get("group")).toBe("stuck");
  expect(window.history.length).toBe(before + 1);
  expect(within(chips).getByRole("button", { name: /Stuck/ }).getAttribute("aria-pressed")).toBe("true");
  back("/all?board=web");
  expect(here()).toBe("/all?board=web");
  expect(within(within(content()).getByRole("group", { name: "Status" })).getByRole("button", { name: /^All/ }).getAttribute("aria-pressed")).toBe("true");
});

it("lane rows and All tasks rows draw U4's story glyph by default", async () => {
  mount();
  await vi.waitFor(() => expect(lane().querySelector(".story-glyph")).not.toBeNull());
  cleanup();
  start("/all?board=web");
  mount();
  const page = await within(content()).findByRole("region", { name: "All tasks" });
  await vi.waitFor(() => expect(page.querySelector(".story-glyph")).not.toBeNull());
});

it("hands All tasks the same glyph on every render, so its rows are not drawn again", async () => {
  const seen: unknown[] = [];
  function AllTasksView({ glyph }: { board: string; route: ViewRoute; glyph?: unknown }): ReactElement {
    seen.push(glyph);
    return <p>all tasks view</p>;
  }
  start("/all?board=board");
  mountViews({ AllTasksView });
  await screen.findByText("all tasks view");
  await within(lane()).findByRole("navigation", { name: "Task groups" });
  expect(seen.length).toBeGreaterThan(1);
  expect(typeof seen[0]).toBe("function");
  expect(new Set(seen).size).toBe(1);
});

// ---- One "Needs you" ----

const REQUEST_ONLY: LaneView["groups"] = [{ key: "needs_you", count: 1, preview: [] }];

it("a wake request alone is never an all-clear or a blank page: Workspace says so and leads to the Dashboard", async () => {
  mount(withLane(REQUEST_ONLY, createFixtureAdapter(), ["codex-builder"]));
  expect(await within(content()).findByRole("heading", { level: 1, name: "1 wake request needs you." })).toBeTruthy();
  expect(within(content()).queryByText("You're caught up.")).toBeNull();
  expect(within(content()).getByRole("link", { name: "Open the Dashboard" }).getAttribute("href")).toBe("/dashboard?board=board");
  expect(within(group("Needs you")).getByRole("link", { name: /Wake request from codex-builder/ })).toBeTruthy();
});

const unsure = (): ReadAdapter => {
  const base = withLane(QUIET);
  return { ...base, lane: async (query, signal) => {
    const view = await base.lane(query, signal);
    return query?.board === "board" ? { ...view, needs_you: { ...view.needs_you, count: 0, capped: true } } : view;
  } };
};

it("a zero that is a lower bound never reads as nothing waiting, on any page", async () => {
  mount(unsure());
  expect(await within(content()).findByRole("heading", { level: 1, name: "Not every wake request could be checked." })).toBeTruthy();
  expect(within(content()).getByRole("link", { name: "Open Agents" }).getAttribute("href")).toBe("/agents?board=board");
  expect(within(group("Needs you")).getByText("Could not check every wake request")).toBeTruthy();
  expect(within(screen.getByRole("navigation", { name: "Tabs" })).getByRole("link", { name: /Needs you/ }).textContent).toBe("Needs you?");
  expect([...document.querySelectorAll("[aria-live='polite']")].map((node) => node.textContent)).toContain("The board could not check every wake request");
  for (const words of ["You're caught up.", "Nothing waiting", "Nothing needs you"]) expect(screen.queryByText(words)).toBeNull();
});

it("a phone says so on the Workspace page too", async () => {
  narrow = true;
  mount(unsure());
  expect(await within(content()).findByText("Could not check every wake request")).toBeTruthy();
  expect(screen.queryByText("Nothing waiting")).toBeNull();
});

it("a phone lists the wake request on the Workspace page", async () => {
  narrow = true;
  mount(withLane(REQUEST_ONLY, createFixtureAdapter(), ["codex-builder"]));
  expect(await within(content()).findByRole("link", { name: /Wake request from codex-builder/ })).toBeTruthy();
});

it("the sidebar, the Dashboard and the phone tab show the same number, and it is read out", async () => {
  start("/dashboard");
  mount(withLane([{ ...ASKED[0]!, count: 3 }], createFixtureAdapter(), ["codex-builder"]));
  expect(await within(content()).findByRole("heading", { level: 2, name: "Needs you 3" })).toBeTruthy();
  expect(within(group("Needs you")).getByText("3")).toBeTruthy();
  expect(within(screen.getByRole("navigation", { name: "Tabs" })).getByRole("link", { name: /Needs you/ }).textContent).toBe("Needs you3");
  const spoken = [...document.querySelectorAll("[aria-live='polite']")].map((node) => node.textContent);
  expect(spoken).toContain("3 items need you");
});

it("All tasks, which lists tasks only, says that a wake request waits too", async () => {
  start("/all?group=needs_you");
  mount(withLane(ASKED, createFixtureAdapter(), ["codex-builder"]));
  const note = await within(content()).findByText(/1 wake request also needs you/);
  expect(within(note).getByRole("link", { name: "Open the Dashboard" }).getAttribute("href")).toBe("/dashboard?board=board");
  act(() => {
    window.history.replaceState(null, "", "/all?group=stuck");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(within(content()).queryByText(/also needs you/)).toBeNull();
});

it.each([
  ["/agents?status=waiting", "Status"], ["/agents?status=not+listening&sort=status", "Status"],
  ["/all?state=passed_review", "Task scope"], ["/all?group=needs_you", "Task scope"],
])("an old link still opens its page: %s", async (url, control) => {
  const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
  start(url);
  mount();
  expect(await within(content()).findByLabelText(control)).toBeTruthy();
  expect(within(content()).queryByRole("alert")).toBeNull();
  expect(error).not.toHaveBeenCalled();
  error.mockRestore();
});
