// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseRoute, useRoute } from "../../app/router";
import { LaneShell } from "../../components/app-shell";
import { AllClear, mergeMarks } from "./all-clear";
import { ContextHeader } from "./context-header";
import { NOW } from "./fixtures";
import { TabBar } from "./tab-bar";

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

describe("LaneShell", () => {
  it("puts the lane in a navigation column and the header above the content in main", () => {
    render(<LaneShell lane={<p>lane</p>} header={<p>head</p>} content={<p>body</p>} tabBar={<p>tabs</p>} />);
    expect(within(screen.getByRole("complementary", { name: "Navigation" })).getByText("lane")).toBeTruthy();
    const main = screen.getByRole("main");
    expect(main.textContent).toBe("headbody");
    expect(within(main).queryByText("tabs")).toBeNull();
    expect(screen.getByText("tabs")).toBeTruthy();
  });
});

describe("ContextHeader", () => {
  it("names a view and its detail", () => {
    render(<ContextHeader title="Activity" detail="All tasks, newest first" />);
    expect(screen.getByText("Activity").tagName).toBe("B");
    expect(screen.getByText("All tasks, newest first")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Back to Workspace" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Previous task/ })).toBeNull();
  });

  it("on a task: the T-number, previous and next, and a back link to Workspace for the phone", async () => {
    const onPrev = vi.fn();
    const onNext = vi.fn();
    render(<ContextHeader title="T251" mono back onPrev={onPrev} onNext={onNext} />);
    expect(screen.getByRole("link", { name: "Back to Workspace" }).getAttribute("href")).toBe("/");
    await userEvent.click(screen.getByRole("button", { name: "Previous task" }));
    await userEvent.click(screen.getByRole("button", { name: "Next task" }));
    expect(onPrev).toHaveBeenCalledTimes(1);
    expect(onNext).toHaveBeenCalledTimes(1);
  });

  it("an arrow with nowhere to go is disabled", () => {
    render(<ContextHeader title="T251" mono onPrev={null} onNext={() => undefined} />);
    expect((screen.getByRole("button", { name: "Previous task" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("TabBar", () => {
  const bar = (path: string, search = "", needs: number | null = 2) =>
    render(<TabBar route={parseRoute(path, search)} needsCount={needs} theme={<span>theme slot</span>} />);

  it("has the five tabs, each a URL", () => {
    bar("/");
    const nav = screen.getByRole("navigation", { name: "Tabs" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["Workspace", "/"],
      ["Needs you2", "/dashboard#needs-you"],
      ["Activity", "/activity"],
      ["Tasks", "/all"],
    ]);
    expect(within(nav).getByRole("button", { name: "More" })).toBeTruthy();
  });

  it("marks the current tab: a task is Workspace, the Dashboard's list is Needs you, every filter is Tasks", () => {
    const current = () => screen.getAllByRole("link").filter((link) => link.getAttribute("aria-current") === "page").map((link) => link.textContent);
    const { unmount } = bar("/tasks/T251");
    expect(current()).toEqual(["Workspace"]);
    unmount();
    const second = render(<TabBar route={parseRoute("/dashboard", "", "#needs-you")} needsCount={2} theme={null} />);
    expect(current()).toEqual(["Needs you2"]);
    expect(screen.getByRole("button", { name: "More" }).getAttribute("aria-current")).toBeNull();
    second.rerender(<TabBar route={parseRoute("/dashboard", "")} needsCount={2} theme={null} />);
    expect(current()).toEqual([]);
    expect(screen.getByRole("button", { name: "More" }).getAttribute("aria-current")).toBe("page");
    second.unmount();
    const third = bar("/all", "?group=needs_you");
    expect(current()).toEqual(["Tasks"]);
    third.unmount();
    bar("/all", "?group=stuck");
    expect(current()).toEqual(["Tasks"]);
  });

  it("shows the needs-you badge only for a known count above zero", () => {
    const { unmount } = bar("/", "", 0);
    expect(screen.getByRole("link", { name: "Needs you" }).textContent).toBe("Needs you");
    unmount();
    bar("/", "", null);
    expect(screen.getByRole("link", { name: "Needs you" }).textContent).toBe("Needs you");
    cleanup();
    render(<TabBar route={parseRoute("/", "")} needsCount={100} needsMore theme={null} />);
    expect(screen.getByRole("link", { name: /Needs you/ }).textContent).toBe("Needs you100+");
  });

  it("Needs you brings its list back on screen, also when the Dashboard is already open", async () => {
    window.history.replaceState(null, "", "/dashboard");
    render(<main className="ab-main"><TabBar route={parseRoute("/dashboard", "")} needsCount={2} theme={null} /></main>);
    const main = document.querySelector(".ab-main") as HTMLElement;
    main.scrollTop = 400;
    await userEvent.click(screen.getByRole("link", { name: /Needs you/ }));
    expect(main.scrollTop).toBe(0);
  });

  it("More opens Agents, Dashboard and the theme as plain links, and Escape closes it back onto the button", async () => {
    const user = userEvent.setup();
    bar("/agents");
    const more = screen.getByRole("button", { name: "More" });
    expect(more.getAttribute("aria-current")).toBe("page");
    await user.click(more);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    const panel = screen.getByRole("group", { name: "More" });
    expect(document.querySelector("[role='menu']")).toBeNull();
    expect(within(panel).getByRole("link", { name: "Agents" }).getAttribute("href")).toBe("/agents");
    expect(within(panel).getByRole("link", { name: "Dashboard" }).getAttribute("href")).toBe("/dashboard");
    expect(within(panel).getByText("theme slot")).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: "More" })).toBeNull();
    expect(document.activeElement).toBe(more);
  });

  it("More is reachable by Tab and closes when focus leaves it", async () => {
    const user = userEvent.setup();
    render(
      <>
        <TabBar route={parseRoute("/", "")} needsCount={1} theme={<button type="button">Dark</button>} />
        <button type="button">After</button>
      </>,
    );
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(document.activeElement?.textContent).toBe("Agents");
    await user.tab();
    expect(document.activeElement?.textContent).toBe("Dashboard");
    await user.tab();
    expect(document.activeElement?.textContent).toBe("Dark");
    await user.tab();
    expect(document.activeElement?.textContent).toBe("After");
    expect(screen.getByRole("button", { name: "More" }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Agents")).toBeNull();
  });

  it("Tasks from the Needs you filter goes to the unfiltered list, keeping the board", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/all?board=web&group=needs_you#x");
    function Live() {
      return <TabBar route={useRoute()} needsCount={2} theme={null} />;
    }
    render(<Live />);
    const tasks = screen.getByRole("link", { name: "Tasks" });
    expect(tasks.getAttribute("href")).toBe("/all?board=web");
    await user.click(tasks);
    expect(`${window.location.pathname}${window.location.search}${window.location.hash}`).toBe("/all?board=web");
    expect(screen.getByRole("link", { name: "Tasks" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: /Needs you/ }).getAttribute("aria-current")).toBeNull();
  });
});

describe("AllClear", () => {
  const merges = [
    { id: "T247", title: "Owner API for attachments", sha: "066ff91", at: new Date(2026, 11, 13, 9, 47).toISOString() },
    { id: "T249", title: "Image lightbox with focus return", sha: "c47a2d1", at: new Date(2026, 11, 13, 10, 31).toISOString() },
    { id: "T251", title: "Fold long briefs on the task page", sha: null, at: new Date(2026, 11, 13, 12, 58).toISOString() },
  ];

  it("says the owner is caught up and counts today's merges in words", () => {
    render(<AllClear merges={merges} total={3} now={NOW} />);
    expect(screen.getByRole("heading", { level: 1, name: "You're caught up." })).toBeTruthy();
    expect(screen.getByText("Nothing needs you. Three merges today.")).toBeTruthy();
  });

  it("counts the exact merges of the day, not the marks it can draw", () => {
    const { unmount } = render(<AllClear merges={merges} total={18} now={NOW} />);
    expect(screen.getByText("Nothing needs you. 18 merges today.")).toBeTruthy();
    unmount();
    render(<AllClear merges={[]} total={2} now={NOW} />);
    expect(screen.getByText("Nothing needs you. Two merges today.")).toBeTruthy();
  });

  it("shows a full commit id short, as a target next to the link to the task", () => {
    const full = "a1c94e7f0b2d4c6e8a0b1c2d3e4f5a6b7c8d9e0f";
    render(<AllClear merges={[{ id: "T251", title: "Fold", sha: full, at: merges[2]!.at }]} total={1} now={NOW} />);
    const link = screen.getByRole("link");
    expect(link.textContent).toBe("12:58");
    expect(link.getAttribute("aria-label")).toBe("T251 Fold, merged 12:58");
    expect(link.closest("li")?.querySelector(".commit-id")?.textContent).toBe("a1c94e7");
  });

  it("draws each merge on the day line as a link to its task, with its time and commit", () => {
    render(<AllClear merges={merges} total={3} now={NOW} />);
    const line = screen.getByRole("list", { name: "Today's merges, 09:00 to 13:00" });
    const links = within(line).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual(["/tasks/T247", "/tasks/T249", "/tasks/T251"]);
    expect(links[0]!.closest("li")?.textContent).toBe("09:47066ff91");
    expect(links[2]!.textContent).toBe("12:58T251");
    expect(links[0]!.getAttribute("aria-label")).toBe("T247 Owner API for attachments, merged 09:47");
  });

  it("with no merges yet says so and draws no line", () => {
    render(<AllClear merges={[]} total={0} now={NOW} />);
    expect(screen.getByText("Nothing needs you. No merges yet today.")).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("places merges along the day from the hour of the first one to now, latest last", () => {
    const marks = mergeMarks(merges, NOW);
    expect(marks.start).toBe("09:00");
    expect(marks.items.map((mark) => Math.round(mark.x))).toEqual([20, 38, 99]);
    expect(marks.items.map((mark) => mark.latest)).toEqual([false, false, true]);
  });

  it("keeps labels apart: a label too close to the next one hides, the latest always shows", () => {
    const close = [
      { id: "T1", title: "a", sha: "aaaaaaa", at: new Date(2026, 11, 13, 9, 0).toISOString() },
      { id: "T2", title: "b", sha: "bbbbbbb", at: new Date(2026, 11, 13, 12, 50).toISOString() },
      { id: "T3", title: "c", sha: "ccccccc", at: new Date(2026, 11, 13, 12, 55).toISOString() },
    ];
    expect(mergeMarks(close, NOW).items.map((mark) => mark.label)).toEqual([true, false, true]);
  });

  it("on a narrow line the gap grows, and a label beside the right-aligned latest one gives way", () => {
    const five = [9 * 60 + 47, 10 * 60 + 31, 11 * 60 + 22, 12 * 60 + 8, 12 * 60 + 58].map((minutes, index) => ({
      id: `T${index}`, title: "t", sha: null, at: new Date(2026, 11, 13, 0, minutes).toISOString(),
    }));
    expect(mergeMarks(five, NOW).items.map((mark) => mark.label)).toEqual([true, true, true, true, true]);
    expect(mergeMarks(five, NOW, 17).items.map((mark) => mark.label)).toEqual([true, true, true, false, true]);
  });

  it("writes positions through the CSSOM, never a style attribute", () => {
    const { container } = render(<AllClear merges={merges} total={3} now={NOW} />);
    const dot = container.querySelector(".ab-day-dot") as HTMLElement;
    expect(dot.style.getPropertyValue("--x")).toMatch(/%$/);
  });
});

describe("TabBar keeps the board", () => {
  it("every tab keeps the board in the URL", () => {
    window.history.replaceState(null, "", "/?board=web");
    render(<TabBar route={parseRoute("/", "?board=web")} needsCount={1} theme={null} />);
    expect(screen.getByRole("link", { name: /Activity/ }).getAttribute("href")).toBe("/activity?board=web");
  });
});

describe("AllClear and TabBar edges", () => {
  it("AllClear without merge times draws the merges in order with number and commit, never a time it does not know", () => {
    const merges = [
      { id: "T1", title: "One", sha: "aaaaaaa1111", at: null },
      { id: "T2", title: "Two", sha: "bbbbbbb2222", at: null },
    ];
    render(<AllClear merges={merges} total={2} now={new Date(2026, 11, 13, 13, 0)} />);
    expect(screen.getByText("Nothing needs you. Two merges today.")).toBeTruthy();
    const links = screen.getAllByRole("link");
    expect(links.map((link) => link.getAttribute("aria-label"))).toEqual(["T1 One, merged today", "T2 Two, merged today"]);
    expect(links.map((link) => link.closest("li")?.textContent)).toEqual(["T1aaaaaaa", "T2bbbbbbb"]);
    expect(document.querySelector(".ab-day-tick")).toBeNull();
    expect(document.querySelector("[data-latest]")).toBeNull();
    expect(screen.getByRole("list").getAttribute("aria-label")).toBe("Today's merges");
  });

  it("TabBar puts the board choices in More, and leaves the theme out when it has none", async () => {
    render(<TabBar route={parseRoute("/", "")} needsCount={0} theme={null} boards={<span>boards slot</span>} />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByText("boards slot")).toBeTruthy();
    expect(screen.queryByText("Theme")).toBeNull();
  });
});
