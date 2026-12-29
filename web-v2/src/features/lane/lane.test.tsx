// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { readdirSync, readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { LiveActivity } from "../../components/live-pill";
import type { TaskSummary } from "../../data";
import { allTasksHref, DEFAULT_QUERY } from "../all-tasks/query";
import { BUSY, CLEAR, LANE, needsOf, NOW, task } from "./fixtures";
import { Lane, LaneGroups } from "./lane";

type Props = ComponentProps<typeof Lane>;

/** A task as the API will serve it once it carries an activity list. */
const withActivity = (row: TaskSummary, activity: readonly LiveActivity[]): TaskSummary => ({ ...row, activity } as TaskSummary);

function setup(over: Partial<Props> = {}) {
  const props: Props = {
    groups: LANE,
    view: "workspace",
    folded: false,
    selectedTaskId: null,
    activeFilter: null,
    now: NOW,
    allCount: 98,
    switcher: <button type="button">agent-board</button>,
    search: <button type="button">Search</button>,
    working: ["claude-lead", "codex-builder", "grok-designer"],
    theme: <span>theme slot</span>,
    ...over,
  };
  return render(<Lane {...props} />);
}

const section = (name: string) => screen.getByRole("region", { name });

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

it("lists the five views as links, marks the current one, and counts All tasks", () => {
  setup({ view: "activity" });
  const nav = screen.getByRole("navigation", { name: "Views" });
  const links = within(nav).getAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual(["/", "/activity", "/all", "/agents", "/dashboard"]);
  expect(within(nav).getByRole("link", { name: /Activity/ }).getAttribute("aria-current")).toBe("page");
  expect(within(nav).getByRole("link", { name: /Workspace/ }).getAttribute("aria-current")).toBeNull();
  expect(within(within(nav).getByRole("link", { name: /All tasks/ })).getByText("98")).toBeTruthy();
});

it("draws the groups in lane order with exact counts and a View all into the matching filter", () => {
  setup();
  const names = screen.getAllByRole("region").map((node) => node.getAttribute("aria-label"));
  expect(names).toEqual(["Needs you", "Stuck", "In motion", "Discussions", "Ready to claim", "Merged today"]);
  expect(within(section("In motion")).getByText("3")).toBeTruthy();
  expect(within(section("Stuck")).getByRole("link", { name: "View all Stuck" }).getAttribute("href")).toBe("/all?group=stuck");
  expect(within(section("Merged today")).getByRole("link", { name: "View all Merged today" }).getAttribute("href")).toBe("/all?group=done");
});

it("a row opens its task, says who acts and how old it is, and marks the open task", () => {
  setup({ selectedTaskId: "T251" });
  const needs = section("Needs you");
  const open = within(needs).getByRole("link", { name: /Fold long briefs on the task page/ });
  expect(open.getAttribute("href")).toBe("/tasks/T251");
  expect(open.getAttribute("aria-current")).toBe("true");
  expect(open.textContent).toContain("Asks you");
  expect(open.textContent).toContain("T251");
  expect(open.textContent).toContain("4m");
  const stuck = within(section("Stuck")).getByRole("link", { name: /Retry the wake hook/ });
  expect(stuck.textContent).toContain("codex-builder's claim expired");
  expect(stuck.getAttribute("aria-current")).toBeNull();
});

it("keeps the lane bounded under the busy load: 5, 3, 5, 3 rows and the exact counts", () => {
  setup({ groups: BUSY });
  const rows = (name: string) => within(section(name)).queryAllByRole("link", { name: (text) => !text.startsWith("View all") });
  expect(rows("Needs you")).toHaveLength(5);
  expect(rows("Stuck")).toHaveLength(3);
  expect(rows("In motion")).toHaveLength(5);
  expect(rows("Discussions")).toHaveLength(3);
  expect(within(section("In motion")).getByText("38")).toBeTruthy();
});

it("all clear: Needs you says nothing is waiting, Stuck is gone, and nothing offers View all at zero", () => {
  setup({ groups: CLEAR });
  const needs = section("Needs you");
  expect(within(needs).getByText("Nothing waiting")).toBeTruthy();
  expect(within(needs).queryByRole("link")).toBeNull();
  expect(within(needs).queryByText("0")).toBeNull();
  expect(screen.queryByRole("region", { name: "Stuck" })).toBeNull();
});

it("on the Dashboard, which shows the list itself, Needs you is one line with its number and the way there", () => {
  const { unmount } = setup({ view: "dashboard" });
  const needs = section("Needs you");
  expect(needs.textContent).toBe("Needs you2View all");
  expect(within(needs).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/dashboard#needs-all"]);
  // The other groups stay as they are.
  expect(within(section("Stuck")).getByRole("link", { name: /Retry the wake hook/ })).toBeTruthy();
  unmount();
  setup({ view: "dashboard", groups: CLEAR });
  expect(section("Needs you").textContent).toBe("Needs you0");
});

it("Ready to claim and Merged today start folded, open on request, and remember the choice", async () => {
  const user = userEvent.setup();
  const { unmount } = setup();
  const ready = section("Ready to claim");
  const toggle = within(ready).getByRole("button", { name: /Ready to claim/ });
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(within(ready).queryByRole("link", { name: /Dark theme contrast pass/ })).toBeNull();
  await user.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(within(ready).getByRole("link", { name: /Dark theme contrast pass/ })).toBeTruthy();
  unmount();
  setup();
  expect(within(section("Ready to claim")).getByRole("button", { name: /Ready to claim/ }).getAttribute("aria-expanded")).toBe("true");
  expect(within(section("Merged today")).getByRole("button", { name: /Merged today/ }).getAttribute("aria-expanded")).toBe("false");
});

it("folded on Activity and All tasks: views plus group names with counts that open the filter", () => {
  setup({ folded: true, view: "all", activeFilter: "stuck" });
  expect(screen.queryByRole("link", { name: /Fold long briefs/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /^View all/ })).toBeNull();
  const groups = screen.getByRole("navigation", { name: "Task groups" });
  const links = within(groups).getAllByRole("link");
  expect(links.map((link) => link.textContent)).toEqual(["Needs you2", "Stuck1", "In motion3", "Discussions1", "Ready to claim9", "Merged today4"]);
  expect(within(groups).getByRole("link", { name: /Stuck/ }).getAttribute("aria-current")).toBe("true");
  // Only the Dashboard lists all three kinds, so every way to "all of Needs you" leads there.
  expect(within(groups).getByRole("link", { name: /Needs you/ }).getAttribute("href")).toBe("/dashboard#needs-all");
  expect(within(groups).getByRole("link", { name: /In motion/ }).getAttribute("aria-current")).toBeNull();
});

it("while the lane read loads it shows skeleton rows, never a count or an all-clear", () => {
  setup({ groups: null, allCount: null });
  const busy = screen.getByRole("status", { name: "Loading tasks" });
  expect(busy.querySelectorAll("[data-skeleton]").length).toBeGreaterThan(0);
  expect(screen.queryByText("Nothing waiting")).toBeNull();
  expect(screen.queryByRole("region", { name: "Needs you" })).toBeNull();
  expect(within(screen.getByRole("navigation", { name: "Views" })).getByRole("link", { name: "All tasks" }).textContent).toBe("All tasks");
});

it("the footer shows who is working and the theme control", () => {
  setup();
  const foot = screen.getByRole("contentinfo");
  expect(within(foot).getByText("3 working")).toBeTruthy();
  expect(within(foot).getByText("theme slot")).toBeTruthy();
  expect(foot.querySelectorAll(".av")).toHaveLength(3);
});

it("the footer's marks give the full names to a pointer, the keyboard and a screen reader", async () => {
  const user = userEvent.setup();
  setup();
  const foot = screen.getByRole("contentinfo");
  const marks = within(foot).getByRole("button", { name: /^Working: / });
  const tip = foot.querySelector(".name-tip");
  const names = (marks.getAttribute("aria-label") ?? "").replace("Working: ", "");
  expect(names.split(", ")).toHaveLength(3);
  expect(tip?.textContent).toBe(names);
  marks.focus();
  expect(marks.closest("[data-tip]")?.hasAttribute("data-dismissed")).toBe(false);
  await user.keyboard("{Escape}");
  expect(marks.closest("[data-tip]")?.hasAttribute("data-dismissed")).toBe(true);
  expect(document.activeElement).toBe(marks);
});

it("draws the story glyph from the slot for in-motion, ready and merged rows, and marks merged ones complete", async () => {
  const glyph = vi.fn((_task, done: boolean) => <i data-glyph={done ? "done" : "live"} />);
  setup({ glyph });
  expect(glyph).toHaveBeenCalledWith(expect.objectContaining({ id: "T253" }), false);
  expect(glyph).not.toHaveBeenCalledWith(expect.objectContaining({ id: "T254" }), expect.anything());
  // Folded groups draw no rows at all until opened.
  expect(document.querySelectorAll("[data-glyph='live']")).toHaveLength(3);
  expect(document.querySelectorAll("[data-glyph='done']")).toHaveLength(0);
  await userEvent.click(within(section("Merged today")).getByRole("button", { name: /Merged today/ }));
  expect(document.querySelectorAll("[data-glyph='done']")).toHaveLength(4);
});

it("never reads a task title as markup", () => {
  setup({ groups: [{ key: "needs_you", count: 1, preview: [task("T9", "<b>bold</b> & <i>it</i>", "building", 1)] }] });
  expect(screen.getByText("<b>bold</b> & <i>it</i>")).toBeTruthy();
  expect(document.querySelector("b")).toBeNull();
});

it("LaneGroups alone draws the groups for the phone Workspace page", () => {
  render(<LaneGroups groups={LANE} selectedTaskId={null} now={NOW} />);
  expect(screen.getAllByRole("region")).toHaveLength(6);
  expect(screen.queryByRole("navigation", { name: "Views" })).toBeNull();
});

it("a positive Needs you count with no preview rows never says nothing is waiting, and keeps View all", () => {
  setup({ groups: [{ key: "needs_you", count: 2, preview: [] }] });
  const needs = section("Needs you");
  expect(within(needs).queryByText("Nothing waiting")).toBeNull();
  expect(within(needs).getByText("2")).toBeTruthy();
  expect(within(needs).getByRole("link", { name: "View all Needs you" })).toBeTruthy();
});

it("other groups at zero still show their count and View all (only Needs you hides them when clear)", () => {
  setup({ groups: CLEAR.map((group) => ({ ...group, count: 0, preview: [] })) });
  const motion = section("In motion");
  expect(within(motion).getByText("0")).toBeTruthy();
  expect(within(motion).getByRole("link", { name: "View all In motion" }).getAttribute("href")).toBe("/all?group=in_motion");
  expect(within(section("Merged today")).getByRole("link", { name: "View all Merged today" })).toBeTruthy();
});

it("the All tasks view link clears an All tasks filter, keeping the board", async () => {
  window.history.replaceState(null, "", "/all?board=web&group=stuck");
  setup({ folded: true, view: "all", activeFilter: "stuck" });
  const all = within(screen.getByRole("navigation", { name: "Views" })).getByRole("link", { name: /All tasks/ });
  expect(all.getAttribute("href")).toBe("/all?board=web");
  await userEvent.click(all);
  expect(`${window.location.pathname}${window.location.search}`).toBe("/all?board=web");
});

it("loading skeleton bones never loop an animation", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  expect(css).not.toMatch(/infinite/);
  expect(css).not.toMatch(/--pop-shadow/);
});

it("a folded group with nothing in it is a plain label, not a toggle that opens nothing", () => {
  setup({ groups: [{ key: "ready", count: 0, preview: [] }] });
  const ready = section("Ready to claim");
  expect(within(ready).queryByRole("button")).toBeNull();
  expect(within(ready).getByText("Ready to claim")).toBeTruthy();
});

it("the owner colour follows owner_next only: an asked row in any group, never a Needs you row without it", () => {
  const glyph = vi.fn(() => <i data-glyph="" />);
  setup({
    glyph,
    selectedTaskId: "T7",
    groups: [
      { key: "needs_you", count: 1, preview: [task("T8", "Filed under Needs you", "building", 1, { builder: "codex-builder", owner_next: false })] },
      { key: "in_motion", count: 1, preview: [task("T7", "Asked while in motion", "building", 1, { owner_next: true })] },
    ],
  });
  const asked = within(section("In motion")).getByRole("link", { name: /Asked while in motion/ });
  expect(asked.hasAttribute("data-owner")).toBe(true);
  expect(asked.textContent).toContain("Asks you");
  const filed = within(section("Needs you")).getByRole("link", { name: /Filed under Needs you/ });
  expect(filed.hasAttribute("data-owner")).toBe(false);
  expect(filed.textContent).toContain("codex-builder building");
  expect(glyph).toHaveBeenCalledWith(expect.objectContaining({ id: "T8" }), false);
});

it("a merged row names its merged SHA", async () => {
  setup();
  await userEvent.click(within(section("Merged today")).getByRole("button", { name: /Merged today/ }));
  const row = within(section("Merged today")).getByRole("link", { name: /Keyboard shortcuts in the search palette/ });
  const commit = row.closest("li")!.querySelector(".commit-id")!;
  expect(commit.textContent).toBe("9b31e06");
  expect(row.contains(commit)).toBe(false);
});

it("a selected row, view or group link has a hairline cue besides its surface, and the owner bar keys on owner_next", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  for (const selector of [".ln-row[aria-current=\"true\"]", ".ln-view[aria-current=\"page\"]", ".ln-glink[aria-current=\"true\"]"]) {
    const rule = new RegExp(`${selector.replace(/[[\]."=]/g, "\\$&")}\\s*\\{[^}]*box-shadow:\\s*var\\(--inset-hairline\\)`);
    expect(css, selector).toMatch(rule);
  }
  expect(css).toMatch(/\.ln-row\[data-owner\]\[aria-current="true"\]::before\s*\{[^}]*var\(--owner\)/);
  expect(css).not.toMatch(/data-group="needs_you"/);
});

it("the footer never claims no one is working when presence is unknown, and offers its Retry", async () => {
  const retry = vi.fn();
  setup({ working: null, workingRetry: retry });
  const foot = screen.getByRole("contentinfo");
  expect(foot.textContent).not.toContain("No one working");
  expect(foot.textContent).toContain("Working unknown");
  await userEvent.click(within(foot).getByRole("button", { name: "Retry" }));
  expect(retry).toHaveBeenCalledTimes(1);
});

it("a roster with another page counts working agents as a lower bound", () => {
  setup({ workingMore: true });
  expect(screen.getByRole("contentinfo").textContent).toContain("3+ working");
});

it("a lane with no theme slot draws no theme control", () => {
  setup({ theme: null });
  expect(within(screen.getByRole("contentinfo")).queryByText("theme slot")).toBeNull();
});

it("a roster kept after a failed refresh says it may be out of date, with Retry", async () => {
  const retry = vi.fn();
  setup({ workingRetry: retry });
  const foot = screen.getByRole("contentinfo");
  expect(foot.textContent).toContain("3 working, not current");
  await userEvent.click(within(foot).getByRole("button", { name: "Retry" }));
  expect(retry).toHaveBeenCalledTimes(1);
});

it("every View all and folded group link is All tasks' own URL for that group; Merged today is Done", () => {
  const href = (group: Parameters<typeof allTasksHref>[0]["group"]) => allTasksHref({ ...DEFAULT_QUERY, group });
  setup();
  expect(screen.getByRole("link", { name: "View all Needs you" }).getAttribute("href")).toBe("/dashboard#needs-all");
  for (const [name, group] of [["Stuck", "stuck"], ["In motion", "in_motion"], ["Discussions", "discussions"], ["Ready to claim", "ready"], ["Merged today", "done"]] as const) {
    const link = screen.queryByRole("link", { name: `View all ${name}` });
    if (link !== null) expect(link.getAttribute("href")).toBe(href(group));
  }
  cleanup();
  setup({ folded: true, view: "all", activeFilter: null });
  const groups = screen.getByRole("navigation", { name: "Task groups" });
  expect(within(groups).getByRole("link", { name: /Merged today/ }).getAttribute("href")).toBe(href("done"));
  expect(within(groups).getByRole("link", { name: /Discussions/ }).getAttribute("href")).toBe(href("discussions"));
});

it("the content scroller keeps scrolled rows below the sticky header", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  const main = /\.ab-main\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(main).toMatch(/scroll-padding-top:\s*calc\(var\(--head-h\) \+ var\(--notice-h, 0px\)\)/);
});

it("a note in the lane (No boards) starts where the view labels start, past their icon", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  const px = (text: string | undefined) => Number(/(\d+)px/.exec(text ?? "")?.[1] ?? Number.NaN);
  const view = /\.ln-view\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  const icon = /\.ln-ico\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  const labelX = px(/padding:\s*\S+\s+(\S+)/.exec(view)?.[1]) + px(/width:\s*(\S+)/.exec(icon)?.[1]) + px(/gap:\s*(\S+)/.exec(view)?.[1]);
  const note = /\.ln \.ab-note\[data-compact\]\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(px(/padding-left:\s*(\S+)/.exec(note)?.[1])).toBe(labelX);
});

it("the phone tab bar keeps the mock's frosted look but is nearly opaque, so body text never reads through it", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  const bar = /\.ab-tabbar\s*\{([^}]*display:\s*grid[^}]*)\}/.exec(css)?.[1] ?? "";
  const mix = /background:\s*color-mix\(in srgb,\s*var\(--s1\)\s*(\d+)%,\s*transparent\)/.exec(bar);
  expect(Number(mix?.[1])).toBeGreaterThanOrEqual(97);
  expect(bar).toMatch(/backdrop-filter:\s*blur\(12px\)/);
});

it("writes backdrop-filter unprefixed only, since the CSS minifier keeps just a hand-written -webkit- copy and Chromium ignores that", () => {
  const files = readdirSync("src", { recursive: true, encoding: "utf8" }).filter((file) => file.endsWith(".css"));
  const prefixed = files.filter((file) => /-webkit-backdrop-filter/.test(readFileSync(`src/${file}`, "utf8")));
  expect(prefixed).toEqual([]);
  expect(readFileSync("src/features/lane/lane.css", "utf8")).toMatch(/\.ab-tabbar\s*\{[^}]*backdrop-filter:\s*blur\(12px\)/);
});

it("a phone header hides a view's count, as the mock does", () => {
  const css = readFileSync("src/features/lane/lane.css", "utf8");
  const phone = css.slice(css.indexOf("@media (max-width: 1023px)"));
  expect(phone).toMatch(/\.ab-ctx \.ab-detail \.ln-mono\s*\{[^}]*display:\s*none/);
});

it("shows the live pill on an In motion row, in place of the muted line and age, with the pill's own time", () => {
  const live = { agent: "codex-builder", phrase: "running the suite", source: "slot", freshness: "active", since: new Date(NOW.getTime() - 120_000).toISOString() } as const;
  setup({ groups: [{ key: "in_motion", count: 2, preview: [
    withActivity(task("T9", "Group results", "building", 3, { builder: "codex-builder" }), [live]),
    task("T8", "No report yet", "building", 3, { builder: "codex-builder" }),
  ] }] });
  const rows = within(section("In motion")).getAllByRole("link").filter((link) => link.hasAttribute("data-task"));
  const withPill = rows.find((row) => row.getAttribute("data-task") === "T9") as HTMLElement;
  expect(within(withPill).getByLabelText("codex-builder: running the suite, 2 minutes")).toBeTruthy();
  expect(within(withPill).getByText("2m")).toBeTruthy();
  expect(withPill.querySelector(".ln-meta")).toBeNull();
  expect(withPill.querySelector(".ln-age")).toBeNull();
  const without = rows.find((row) => row.getAttribute("data-task") === "T8") as HTMLElement;
  expect(without.querySelector(".live-pill")).toBeNull();
  expect(within(without).getByText("codex-builder building")).toBeTruthy();
  expect(without.querySelector(".ln-age")).toBeTruthy();
});

it("shows the pill only on In motion rows", () => {
  const live = { agent: "codex-builder", phrase: "building", source: "claim", freshness: "active", since: null } as const;
  setup({ groups: [{ key: "stuck", count: 1, preview: [withActivity(task("T7", "Stale claim", "stale", 90, { builder: "codex-builder" }), [live])] }] });
  expect(document.querySelector(".live-pill")).toBeNull();
});

it("picks the reviewer's activity for a task in review", () => {
  const builder = { agent: "codex-builder", phrase: "building", source: "claim", freshness: "active", since: null } as const;
  const reviewer = { agent: "claude-lead", phrase: "reviewing 4e1c2a9", source: "review", freshness: "active", since: null } as const;
  setup({ groups: [{ key: "in_motion", count: 1, preview: [withActivity(task("T6", "Review me", "in_review", 3, { builder: "codex-builder", reviewer: "claude-lead", review_picked_up_at: NOW.toISOString() }), [builder, reviewer])] }] });
  expect(screen.getByLabelText("claude-lead: reviewing 4e1c2a9")).toBeTruthy();
  expect(screen.queryByLabelText("codex-builder: building")).toBeNull();
});

it("a review that nobody has picked up has no pill that says reviewing, but keeps one for what the reviewer runs", () => {
  const review = { agent: "claude-lead", phrase: "reviewing 4e1c2a9", source: "review", freshness: "active", since: null } as const;
  const slot = { ...review, phrase: "running the suite", source: "slot" } as const;
  const waiting = { builder: "codex-builder", reviewer: "claude-lead", review_picked_up_at: null };
  setup({ groups: [{ key: "in_motion", count: 2, preview: [
    withActivity(task("T6", "Review me", "in_review", 3, waiting), [review]), withActivity(task("T7", "Review me too", "in_review", 3, waiting), [slot]),
  ] }] });
  expect(screen.getByText("Review requested · waiting for claude-lead")).toBeTruthy();
  expect(screen.queryByText(/reviewing/)).toBeNull();
  expect(screen.getByLabelText("claude-lead: running the suite")).toBeTruthy();
});

it("lists decisions, tasks to merge and wake requests together, five rows at most, and counts them all", () => {
  const merge = task("T8", "Merge me", "passed_review", 2, { builder: "codex-builder" });
  const groups = [{ key: "needs_you" as const, count: 4, preview: [task("T7", "Decide me", "building", 1, { owner_next: true }), merge] }];
  const asked = new Date(NOW.getTime() - 4 * 60_000).toISOString();
  setup({ groups, needs: needsOf(groups, ["codex-builder", "grok-builder"], asked) });
  const needs = section("Needs you");
  const rows = () => within(section("Needs you")).getAllByRole("link", { name: (text) => !text.startsWith("View all") });
  expect(within(needs).getByText("4")).toBeTruthy();
  expect(rows().map((row) => [row.querySelector(".ln-title")?.textContent, row.querySelector(".ln-meta")?.textContent, row.getAttribute("href")])).toEqual([
    ["Decide me", "Asks you", "/tasks/T7"],
    ["Merge me", "Ready to merge", "/tasks/T8"],
    ["Wake request from codex-builder", "Needs your approval", "/dashboard#needs-request-codex-builder"],
    ["Wake request from grok-builder", "Needs your approval", "/dashboard#needs-request-grok-builder"],
  ]);
  expect(rows()[2]?.textContent).toContain("4m");
  expect(rows().map((row) => row.hasAttribute("data-owner"))).toEqual([true, false, false, false]);
  cleanup();
  setup({ groups: BUSY, needs: needsOf(BUSY, ["codex-builder"], asked) });
  expect(rows()).toHaveLength(5);
});

it("marks a capped Needs you count as a lower bound", () => {
  const groups = [{ key: "needs_you" as const, count: 100, preview: [] }];
  setup({ groups, needs: { ...needsOf(groups, ["a"], null), capped: true } });
  expect(within(section("Needs you")).getByText("100+")).toBeTruthy();
});
