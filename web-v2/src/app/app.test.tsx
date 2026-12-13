// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, createFixtureAdapter, DataProvider, useOverview, usePresence, type ReadAdapter } from "../data";
import { App } from "./app";
import type { ViewRoute } from "./view-route";

function start(url: string): void {
  window.history.replaceState(null, "", url);
}

const layout = (): HTMLElement => document.querySelector(".layout") as HTMLElement;
const here = (): string => `${window.location.pathname}${window.location.search}`;
const active = () => [...document.querySelectorAll("[data-pane][data-active='true']")].map((node) => node.getAttribute("data-pane"));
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
function mountViews(views: Parameters<typeof App>[0]["views"]) {
  return render(
    <DataProvider adapter={createFixtureAdapter()}>
      <App views={views} />
    </DataProvider>,
  );
}
const fail = (status: number): ApiError => new ApiError(status, status === 401 ? "unauthorized" : "internal_error", "The read request failed.");
const taskTitle = (name: RegExp) => screen.findByRole("heading", { level: 2, name });
/** Share the mounted app's read so the test can refresh it independently of other cached reads. */
function mountWithRead(adapter: ReadAdapter, useRead: () => { refresh: () => void }, url = "/?board=board") {
  start(url);
  let refresh: () => void;
  function Watch() {
    refresh = useRead().refresh;
    return null;
  }
  render(
    <DataProvider adapter={adapter}>
      <App />
      <Watch />
    </DataProvider>,
  );
  return () => act(() => refresh());
}

beforeEach(() => {
  localStorage.clear();
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined }) as MediaQueryList;
  start("/");
});
afterEach(cleanup);

it("opens the task from the URL on live reads and links straight to it", async () => {
  start("/tasks/T71");
  mount();
  expect(await taskTitle(/Bind the window after an ordinary join/)).toBeTruthy();
  const row = await screen.findByRole("link", { name: /Bind the window after an ordinary join/ });
  expect(row.getAttribute("aria-current")).toBe("true");
  expect(row.getAttribute("href")).toBe("/tasks/T71");
  expect(document.querySelector("[data-stub]")).toBeNull();
});

it("a row click opens its task with a new history entry, and back returns", async () => {
  const user = userEvent.setup();
  mount();
  await user.click(await screen.findByRole("link", { name: /Bind the window/ }));
  const before = window.history.length;
  expect(here()).toBe("/tasks/T71");
  expect(await taskTitle(/Bind the window/)).toBeTruthy();
  back("/");
  expect(screen.getByText(/Select a task/)).toBeTruthy();
  expect(window.history.length).toBe(before);
});

it("a task the server does not show says so in the right column", async () => {
  start("/tasks/T404");
  mount();
  const missing = await screen.findByRole("alert");
  expect(missing.textContent).toContain("Task T404 was not found");
  expect(within(missing).getByRole("link", { name: "Open task T404" })).toBeTruthy();

});

it("each view has its own URL, and Dashboard and Agents are the real screens", async () => {
  const user = userEvent.setup();
  start("/?board=web");
  mount();
  await screen.findByRole("link", { name: /Build the task workspace/ });
  const tabs = screen.getByRole("navigation", { name: "Switch view" });
  await user.click(within(tabs).getByRole("link", { name: "Dashboard" }));
  expect(here()).toBe("/dashboard?board=web");
  expect(within(tabs).getByRole("link", { name: "Dashboard" }).getAttribute("aria-current")).toBe("page");
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
  await user.click(within(tabs).getByRole("link", { name: "Agents" }));
  expect(here()).toBe("/agents?board=web");
  expect(await screen.findByRole("heading", { level: 1, name: "Agents" })).toBeTruthy();
  expect((await screen.findAllByText("builder-sonnet-s3b")).length).toBeGreaterThan(0);
  expect(document.querySelector("[data-stub='the Dashboard tab'], [data-stub='the Agents tab']")).toBeNull();
  back("/dashboard?board=web");
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
});

it("a tab change keeps the board, and Workspace returns to the last task", async () => {
  const user = userEvent.setup();
  start("/tasks/T90?board=web");
  mount();
  await taskTitle(/Build the workspace shell/);
  const tabs = screen.getByRole("navigation", { name: "Switch view" });
  await user.click(within(tabs).getByRole("link", { name: "Agents" }));
  expect(here()).toBe("/agents?board=web");
  await user.click(within(tabs).getByRole("link", { name: "Workspace" }));
  expect(here()).toBe("/tasks/T90?board=web");
});

it("j and k walk the visible rows and replace the history entry", async () => {
  const user = userEvent.setup();
  start("/?board=web");
  mount();
  await screen.findByRole("link", { name: /Build the task workspace/ });
  const before = window.history.length;
  await user.keyboard("j");
  const first = here();
  expect(first).toMatch(/^\/tasks\/T\d+/);
  await user.keyboard("j");
  const second = here();
  expect(second).not.toBe(first);
  await user.keyboard("k");
  expect(here()).toBe(first);
  expect(window.history.length).toBe(before);
  expect(document.querySelectorAll("a[aria-current='true']")).toHaveLength(1);
});

it("j and k skip collapsed groups and stop at the ends", async () => {
  const user = userEvent.setup();
  start("/?board=web");
  mount();
  await screen.findByRole("link", { name: /Build the task workspace/ });
  await user.click(screen.getByRole("button", { name: /^Needs you/ }));
  await user.keyboard("j");
  expect(window.location.pathname).toBe("/tasks/T91");
  for (let i = 0; i < 4; i++) await user.keyboard("j");
  expect(window.location.pathname).toBe("/tasks/T91");
  expect(document.querySelector("a[data-task='T90']")?.closest("[hidden]")).not.toBeNull();
});

it("j and k are ignored while typing and while a dialog is open", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  await user.keyboard("{Meta>}k{/Meta}");
  await user.keyboard("jk");
  expect(here()).toBe("/");
  expect((screen.getByRole("textbox", { name: "Filter tasks" }) as HTMLInputElement).value).toBe("jk");
});

it("Command-K finds tasks and agents from the live reads and navigates to the choice", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  await user.keyboard("{Meta>}k{/Meta}");
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "T71");
  await user.keyboard("{Enter}");
  expect(here()).toBe("/tasks/T71");
  await user.keyboard("{Meta>}k{/Meta}");
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "codex-a");
  expect(screen.getByRole("option", { name: /agent/ })).toBeTruthy();
  await user.keyboard("{Enter}");
  expect(here()).toBe("/agents/codex-a");
});

it("has one space, All spaces, and a space the server does not know shows an honest empty state", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  const spaces = within(screen.getByRole("list", { name: "Spaces" }));
  expect(spaces.getAllByRole("button")).toHaveLength(1);
  expect(spaces.getByRole("button", { name: /All spaces/ })).toBeTruthy();
  back("/?space=web-v2");
  expect(await screen.findByText(/No tasks to show for the space web-v2/)).toBeTruthy();
  await user.click(spaces.getByRole("button", { name: /All spaces/ }));
  expect(here()).toBe("/");
  expect(await screen.findByRole("link", { name: /Bind the window/ })).toBeTruthy();
});

it("switches board from the rail and shows that board's tasks", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  await user.click(screen.getByRole("button", { name: /Board: Agent Board/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Web v2/ }));
  expect(here()).toBe("/?board=web");
  expect(await screen.findByRole("link", { name: /Build the workspace shell/ })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Bind the window/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Board: Web v2/ })).toBeTruthy();
});

it("folds the rail with Command-B and shows the avatar stack of who is active", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("list", { name: "Active agents" });
  expect(within(screen.getByRole("list", { name: "Active agents" })).getByText("observer")).toBeTruthy();
  await user.keyboard("{Meta>}b{/Meta}");
  expect(layout().getAttribute("data-rail")).toBe("closed");
  expect(screen.getByRole("img", { name: "Who is here, 2 active" })).toBeTruthy();
});

it("shows the needs-you card for the first pending question", async () => {
  start("/?board=web");
  mount();
  const card = await screen.findByRole("link", { name: /Which board should open first/ });
  expect(card.getAttribute("href")).toBe("/tasks/T90?board=web");
});

it("on a phone the bottom bar shows one column at a time", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  expect(active()).toEqual(["tasks"]);
  await user.click(screen.getByRole("link", { name: /Bind the window/ }));
  expect(active()).toEqual(["workspace"]);
  const bar = screen.getByRole("navigation", { name: "Columns" });
  await user.click(within(bar).getByRole("button", { name: "Board" }));
  expect(active()).toEqual(["board"]);
  await user.click(within(bar).getByRole("button", { name: "Tasks" }));
  expect(active()).toEqual(["tasks"]);
});

it("phone: the visible column follows the URL, so Back restores it", async () => {
  const user = userEvent.setup();
  mount();
  await user.click(await screen.findByRole("link", { name: /Bind the window/ }));
  expect(active()).toEqual(["workspace"]);
  back("/");
  expect(active()).toEqual(["tasks"]);
  back("/tasks/T71");
  expect(active()).toEqual(["workspace"]);
  back("/tasks/T71?panel=board");
  expect(active()).toEqual(["board"]);
});

it("phone: Board then Agents shows the screen, and Back returns to the Board column", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  const bar = screen.getByRole("navigation", { name: "Columns" });
  await user.click(within(bar).getByRole("button", { name: "Board" }));
  expect(here()).toBe("/?panel=board");
  await user.click(within(screen.getByRole("navigation", { name: "Views" })).getByRole("link", { name: "Agents" }));
  expect(here()).toBe("/agents");
  expect(active()).toEqual(["workspace"]);
  back("/?panel=board");
  expect(active()).toEqual(["board"]);
});

it("phone: choosing the already selected row from the list shows the task again", async () => {
  const user = userEvent.setup();
  start("/tasks/T71");
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  await user.click(within(screen.getByRole("navigation", { name: "Columns" })).getByRole("button", { name: "Tasks" }));
  expect(here()).toBe("/tasks/T71?panel=tasks");
  await user.click(screen.getByRole("link", { name: /Bind the window/ }));
  expect(here()).toBe("/tasks/T71");
  expect(active()).toEqual(["workspace"]);
});

it("phone: a reload on ?panel=board opens the Board column", () => {
  start("/?panel=board");
  mount();
  expect(active()).toEqual(["board"]);
});

it("changing board clears the selected task, and Back brings it back", async () => {
  const user = userEvent.setup();
  start("/tasks/T71");
  mount();
  await taskTitle(/Bind the window/);
  await user.click(screen.getByRole("button", { name: /Board: Agent Board/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Web v2/ }));
  expect(here()).toBe("/?board=web");
  expect(screen.getByText(/Select a task/)).toBeTruthy();
  back("/tasks/T71");
  expect(await taskTitle(/Bind the window/)).toBeTruthy();
});

it("changing board from an agent selection does not carry the agent over", async () => {
  const user = userEvent.setup();
  start("/agents/codex-a");
  mount();
  await user.click(await screen.findByRole("button", { name: /Board: Agent Board/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Web v2/ }));
  expect(here()).toBe("/agents?board=web");
});

it("choosing the board you are already on closes the menu and keeps the selection", async () => {
  const user = userEvent.setup();
  start("/tasks/T71");
  mount();
  await user.click(await screen.findByRole("button", { name: /Board: Agent Board/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Agent Board/ }));
  expect(here()).toBe("/tasks/T71");
  expect(screen.queryByRole("menu")).toBeNull();
});

it("omits the unfinished Docs tab from navigation", () => {
  mount();
  expect(screen.queryAllByRole("link", {name: "Docs", hidden: true})).toHaveLength(0);
});

it("keeps direct Docs routes and their query intact", () => {
  mount();
  back("/docs");

  expect(here()).toBe("/docs");
  expect(document.querySelector("[data-stub='the Docs tab']")).not.toBeNull();
  back("/docs/architecture?v=3&diff=2");
  expect(screen.getByText("Doc: architecture")).toBeTruthy();
  expect(active()).toEqual(["workspace"]);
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

it("j and k do nothing while focus is on a control outside the task list", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("link", { name: /Bind the window/ });
  screen.getByRole("button", { name: "Dark" }).focus();
  await user.keyboard("j");
  expect(here()).toBe("/");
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

it("mounts Activity at /activity and All tasks at /all with the resolved board and the view's own query", async () => {
  const seen: Record<string, unknown>[] = [];
  const ActivityView = ({ board }: { board: string }): ReactElement => {
    seen.push({ activity: board });
    return <p>activity view</p>;
  };
  const AllTasksView = ({ board, route }: { board: string; route: ViewRoute }): ReactElement => {
    seen.push({ all: board, group: route.search.get("group") });
    return <p>all tasks view</p>;
  };
  start("/activity?board=board");
  const { unmount } = mountViews({ ActivityView, AllTasksView });
  await screen.findByText("activity view");
  expect(seen.at(-1)).toEqual({ activity: "board" });
  unmount();
  start("/all?board=board&group=stuck");
  mountViews({ ActivityView, AllTasksView });
  await screen.findByText("all tasks view");
  expect(seen.at(-1)).toEqual({ all: "board", group: "stuck" });
});

it("until Activity and All tasks land, their routes show marked placeholders, never the task pane", async () => {
  start("/activity?board=board");
  const { unmount } = mount();
  expect((await screen.findByText(/Placeholder for Activity/)).closest("[data-stub]")).toBeTruthy();
  unmount();
  start("/all?board=board");
  mount();
  expect((await screen.findByText(/Placeholder for All tasks/)).closest("[data-stub]")).toBeTruthy();
  expect(screen.queryByText(/Select a task/)).toBeNull();
});

it("never reads task text as markup", async () => {
  start("/tasks/T71");
  mount();
  await taskTitle(/Bind the window/);
  expect(document.querySelector("script, img, iframe")).toBeNull();
  fireEvent.keyDown(window, { key: "x" });
});

it("shows loading text in the list and the right column, then the board", async () => {
  start("/dashboard");
  mount();
  expect(screen.getAllByRole("status").map((node) => node.textContent).join(" ")).toMatch(/Loading the board/);
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
});

it("a board that cannot be read shows an error with Retry in both columns, and recovers", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const adapter: ReadAdapter = { ...base, overview: async (board, signal) => (down ? Promise.reject(fail(500)) : base.overview(board, signal)) };
  mount(adapter);
  const alerts = await screen.findAllByRole("alert");
  expect(alerts.length).toBe(1);
  expect(alerts[0]?.textContent).toMatch(/Could not load the board/);
  down = false;
  await user.click(within(alerts[0] as HTMLElement).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("link", { name: /Bind the window/ }, { timeout: 4000 })).toBeTruthy();
});

it("a board with no tasks says so", async () => {
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = {
    ...base,
    boards: async () => ({ items: [{ id: "new", label: "New board", lead: null }], next_cursor: null }),
    overview: async () => {
      const seed = await base.overview("web");
      const none = { items: [], next_cursor: null };
      const counts = Object.fromEntries(Object.keys(seed.counts).map((state) => [state, { count: 0, capped: false }])) as typeof seed.counts;
      return { ...seed, board: "new", counts, tasks: none, activity: none, pending: none };
    },
    tasks: async () => ({ items: [], next_cursor: null }),
    activity: async () => ({ items: [], next_cursor: null }),
    presence: async () => ({ items: [], next_cursor: null }),
    pending: async () => ({ items: [], next_cursor: null }),
  };
  mount(adapter);
  expect(await screen.findByText("No tasks on this board yet.")).toBeTruthy();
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

it("a 401 from the read API hands over to the sign-in redirect", async () => {
  const unauthorized = vi.fn();
  const base = createFixtureAdapter();
  mount({ ...base, overview: async () => Promise.reject(fail(401)) }, unauthorized);
  await vi.waitFor(() => expect(unauthorized).toHaveBeenCalled());
});

it("a task whose history cannot be read shows the failure with Retry instead of loading forever", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const adapter: ReadAdapter = { ...base, thread: async (id, query, signal) => (down ? Promise.reject(fail(503)) : base.thread(id, query, signal)) };
  start("/tasks/T71");
  mount(adapter);
  const alert = await screen.findByText((_, el) => el?.tagName === "P" && !!el.textContent?.includes("Could not load T71"));
  expect(screen.queryByText((_, el) => el?.tagName === "P" && !!el.textContent?.includes("Loading T71"))).toBeNull();
  down = false;
  await user.click(within(alert.parentElement as HTMLElement).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("heading", { level: 2, name: /Bind the window/ }, { timeout: 5000 })).toBeTruthy();
});

it("a task list that cannot be read is reported with Retry, never shown as an empty group", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const adapter: ReadAdapter = {
    ...base,
    tasks: async (query, signal) => (down && query?.state === "building" ? Promise.reject(fail(503)) : base.tasks(query, signal)),
  };
  start("/?board=web");
  mount(adapter);
  const note = await screen.findByText(/Could not load: Building/);
  expect(screen.queryByText(/None in this space/)).toBeNull();
  expect(screen.queryByText(/Showing 0 of/)).toBeNull();
  expect(screen.getByRole("link", { name: /Build the workspace shell/ })).toBeTruthy();
  down = false;
  await user.click(within(note.parentElement as HTMLElement).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("link", { name: /Build the task workspace/ }, { timeout: 5000 })).toBeTruthy();
});

it("a milestone link is a real fragment link that keeps the board, space and query for every native action", async () => {
  start("/tasks/T71?space=web-v2&board=board&mode=compact&&v=%2f");
  mount();
  const link = await screen.findByRole("link", { name: /^Link to Brief/ });
  expect(link.getAttribute("href")).toMatch(/^#m-/);
  const resolved = new URL((link as HTMLAnchorElement).href);
  expect(`${resolved.pathname}${resolved.search}`).toBe("/tasks/T71?space=web-v2&board=board&mode=compact&&v=%2f");
  expect(resolved.hash).toMatch(/^#m-/);
  expect(document.querySelector("div.contents")).toBeNull();
});

it("the task story opens the milestone named by the shell route's hash", async () => {
  start("/tasks/T71#m-brief");
  mount();
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  expect(document.getElementById("m-brief")?.getAttribute("data-target")).toBe("true");
});

it("a failed activity read shows an error with Retry, never the empty-activity copy", async () => {
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = { ...base, activity: async () => Promise.reject(fail(503)) };
  mount(adapter);
  expect(await screen.findByText("Could not load activity.")).toBeTruthy();
  expect(screen.queryByText(/Nothing in this space/)).toBeNull();
  expect(screen.getByRole("link", { name: /Bind the window/ })).toBeTruthy();
});

it("pending presence shows as loading in both rails, never as a count of zero", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = { ...base, presence: () => new Promise(() => undefined) };
  mount(adapter);
  await screen.findByRole("link", { name: /Bind the window/ });
  expect(screen.queryByText(/\d+ active/)).toBeNull();
  expect(screen.getByRole("status", { name: /Who is here: loading/ })).toBeTruthy();
  expect(screen.queryByText("Inactive")).toBeNull();
  await user.keyboard("{Meta>}b{/Meta}");
  expect(layout().getAttribute("data-rail")).toBe("closed");
  expect(screen.queryByRole("img", { name: /active/ })).toBeNull();
  expect(screen.getByRole("status", { name: /Who is here: loading/ })).toBeTruthy();
});

it("a failed presence read says so in both rails with a Retry that repeats only that read", { timeout: 10000 }, async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const calls = { presence: 0, overview: 0, activity: 0 };
  const adapter: ReadAdapter = {
    ...base,
    overview: async (board, signal) => { calls.overview += 1; return base.overview(board, signal); },
    activity: async (query, signal) => { calls.activity += 1; return base.activity(query, signal); },
    presence: async (query, signal) => { calls.presence += 1; if (down) throw new ApiError(422, "invalid_input", "x"); return base.presence(query, signal); },
  };
  const refresh = mountWithRead(adapter, () => usePresence({ board: "board", limit: 50 }));
  const alert = await screen.findByRole("alert", { name: /Could not load who is here/ });
  expect(screen.queryByText(/\d+ active/)).toBeNull();
  const before = { ...calls };
  down = false;
  await user.click(within(alert).getByRole("button", { name: /Retry/ }));
  expect(await screen.findByText("2 active", {}, { timeout: 4000 })).toBeTruthy();
  expect(calls.presence).toBe(before.presence + 1);
  expect(calls.overview).toBe(before.overview);
  expect(calls.activity).toBe(before.activity);
  down = true;
  refresh();
  const stale = await screen.findByRole("alert", { name: /Could not refresh who is here/ }, { timeout: 4000 });
  expect(stale.textContent).toMatch(/Showing what was loaded/);
  expect(screen.getByText("2 active")).toBeTruthy();
  await user.keyboard("{Meta>}b{/Meta}");
  const folded = await screen.findByRole("alert", { name: /Could not refresh who is here/ }, { timeout: 4000 });
  expect(screen.getByRole("img", { name: /2 active.*previously loaded/ })).toBeTruthy();
  const prior = { ...calls };
  down = false;
  await user.click(within(folded).getByRole("button", { name: /Retry/ }));
  await screen.findByRole("img", { name: "Who is here, 2 active" }, { timeout: 4000 });
  expect(screen.queryByRole("alert", { name: /who is here/ })).toBeNull();
  expect(calls).toEqual({ ...prior, presence: prior.presence + 1 });
});

it("a failed overview refresh keeps the counts on screen with an alert and a Retry for that read", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = false;
  const calls = { overview: 0, tasks: 0 };
  const adapter: ReadAdapter = {
    ...base,
    overview: async (board, signal) => { calls.overview += 1; if (down) throw new ApiError(422, "invalid_input", "x"); return base.overview(board, signal); },
    tasks: async (query, signal) => { calls.tasks += 1; return base.tasks(query, signal); },
  };
  const refresh = mountWithRead(adapter, () => useOverview("board"));
  await screen.findByRole("link", { name: /Bind the window/ });
  down = true;
  refresh();
  const note = await screen.findByText(/Could not refresh: Task counts/, {}, { timeout: 4000 });
  expect(screen.getByRole("link", { name: /Bind the window/ })).toBeTruthy();
  const before = { ...calls };
  down = false;
  await user.click(within(note.parentElement as HTMLElement).getByRole("button", { name: /Retry/ }));
  await vi.waitFor(() => expect(screen.queryByText(/Could not refresh: Task counts/)).toBeNull(), { timeout: 4000 });
  expect(calls.overview).toBe(before.overview + 1);
  expect(calls.tasks).toBe(before.tasks);
});

it("the Retry next to Activity repeats only the activity read", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = true;
  const calls = { activity: 0, building: 0 };
  const adapter: ReadAdapter = {
    ...base,
    activity: async (query, signal) => { calls.activity += 1; if (down) throw new ApiError(422, "invalid_input", "x"); return base.activity(query, signal); },
    tasks: async (query, signal) => {
      if (query?.state !== "building") return base.tasks(query, signal);
      calls.building += 1;
      throw new ApiError(422, "invalid_input", "x");
    },
  };
  start("/?board=web");
  mount(adapter);
  const activity = await screen.findByText("Could not load activity.");
  await screen.findByText(/Could not load: Building/);
  const before = { ...calls };
  down = false;
  await user.click(within(activity.parentElement as HTMLElement).getByRole("button", { name: /Retry/ }));
  await vi.waitFor(() => expect(screen.queryByText("Could not load activity.")).toBeNull(), { timeout: 4000 });
  expect(calls.activity).toBe(before.activity + 1);
  expect(calls.building).toBe(before.building);
});

it("the folded rail still shows a failed rail read with its Retry", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  const adapter: ReadAdapter = { ...base, pending: async () => Promise.reject(new ApiError(422, "invalid_input", "x")) };
  mount(adapter);
  await screen.findByText(/Could not load: Needs you/);
  await user.keyboard("{Meta>}b{/Meta}");
  const folded = screen.getByRole("alert", { name: /Could not load: Needs you/ });
  expect(within(folded).getByRole("button", { name: /Retry/ })).toBeTruthy();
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

it("puts the stale overview and scoped Retry in the active dashboard or task list", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let down = false;
  const calls = { overview: 0, tasks: 0 };
  const adapter: ReadAdapter = {
    ...base,
    overview: async (board, signal) => {
      calls.overview++;
      if (down) throw new ApiError(422, "invalid_input", "x");
      return base.overview(board, signal);
    },
    tasks: async (query, signal) => { calls.tasks++; return base.tasks(query, signal); },
  };
  const url = "/dashboard?board=board";
  const refresh = mountWithRead(adapter, () => useOverview("board"), url);
  const dashboard = within(screen.getByRole("main"));
  const tasks = within(screen.getByRole("region", { name: "Tasks and activity" }));
  const progress = await dashboard.findByRole("progressbar", { name: "Tasks shipped" });
  down = true;
  refresh();
  const warning = /Could not refresh: Board overview/;
  await dashboard.findByText(warning);
  expect(screen.getAllByText(warning)).toHaveLength(1);
  expect(dashboard.getByRole("progressbar", { name: "Tasks shipped" })).toBe(progress);
  back(url + "&panel=board");
  expect(active()).toEqual(["board"]);
  expect(within(screen.getByRole("complementary", { name: "Board, spaces and who is here" })).getByText(warning)).toBeTruthy();
  back(url + "&panel=tasks");
  expect(active()).toEqual(["tasks"]);
  expect(tasks.getByText(/Could not refresh: Task counts/)).toBeTruthy();
  expect(dashboard.queryByText(warning)).toBeNull();
  back(url);
  expect(active()).toEqual(["workspace"]);
  expect(dashboard.getByText(warning)).toBeTruthy();
  const before = { ...calls };
  down = false;
  await user.click(dashboard.getByRole("button", { name: "Retry" }));
  await vi.waitFor(() => expect(dashboard.queryByText(warning)).toBeNull(), { timeout: 4000 });
  expect(calls).toEqual({ ...before, overview: before.overview + 1 });
  expect(dashboard.getByRole("progressbar", { name: "Tasks shipped" })).toBe(progress);
});

it("labels active and inactive totals from a paged roster as lower bounds in both rails", async () => {
  const user = userEvent.setup();
  const base = createFixtureAdapter();
  let partial = true;
  const adapter: ReadAdapter = {
    ...base,
    presence: async (query, signal) => {
      const page = await base.presence(query, signal);
      return { ...page, next_cursor: partial ? "more" : null };
    },
  };
  const refresh = mountWithRead(adapter, () => usePresence({ board: "board", limit: 50 }));
  const rail = within(screen.getByRole("complementary", { name: "Board, spaces and who is here" }));
  await rail.findByText("2+ active");
  expect(rail.getByText("0+")).toBeTruthy();
  expect(rail.getByText(/Showing the first 2 agents/)).toBeTruthy();
  await user.keyboard("{Meta>}b{/Meta}");
  expect(rail.getByRole("img", { name: /at least 2 active/ })).toBeTruthy();
  expect(rail.getByText("…")).toBeTruthy();
  partial = false;
  refresh();
  await rail.findByRole("img", { name: "Who is here, 2 active" });
  await user.keyboard("{Meta>}b{/Meta}");
  expect(rail.getByText("2 active")).toBeTruthy();
  expect(rail.queryByText(/Showing the first/)).toBeNull();
});
