// @vitest-environment happy-dom

/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { DashboardTab } from "./index";
import { MILESTONES } from "./milestones";

const { presenceDepth, cappedCounts, failing, first, lane } = vi.hoisted(() => ({
  /** The first answer has not come: it is on its way, or it failed. */
  first: { status: "" },
  failing: { value: false, refresh: vi.fn() },
  lane: { requests: [] as { agent: string; command: string; asked_at: string }[], merges: 1, capped: false },
  presenceDepth: { value: 11 },
  cappedCounts: { value: false },
}));

vi.mock("../../data", async (original) => {
  const { ALL_WORKS } = await original<typeof import("../../data")>();
  return {
  useOverview: () => ({
    status: first.status || (failing.value ? "error" : "success"),
    updatedAt: new Date().setHours(14, 5),
    refresh: failing.refresh,
    data: first.status ? undefined : {
      counts: {
        done: { count: 40, capped: cappedCounts.value },
        building: { count: 3, capped: cappedCounts.value },
        in_review: { count: 1, capped: cappedCounts.value },
        passed_review: { count: 2, capped: cappedCounts.value },
        stale: { count: 7, capped: false },
        backlog: { count: 900, capped: true },
        cancelled: { count: 5, capped: cappedCounts.value },
      },
      pending: { items: [{ id: "Q-9", kind: "question.ask", thread_id: "T5", question: "Which port do you use?" }], next_cursor: null },
      activity: { items: [
        { id: "e-2", type: "post", task_id: "T8", created_at: "2026-12-06T08:30:00Z" },
        { id: "e-1", type: "task.done", task_id: "T8", created_at: "2026-12-06T08:00:00Z", payload: { merged_commit: "abc1234" }, task_title: "Ship the board" },
        { id: "e-3", type: "task.done", task_id: "T8", created_at: "2026-12-06T07:00:00Z", payload: { merged_commit: null }, task_title: "Ship the board" },
        { id: "e-0", type: "task.create", task_id: "T2", created_at: "2026-12-05T07:00:00Z", payload: {}, task_title: "Lay the keel" },
      ], next_cursor: null },
      tasks: { items: [{ id: "T8", title: "Ship the board" }], next_cursor: null },
    },
  }),
  useLane: () => ({
    status: first.status || "success",
    refresh: failing.refresh,
    data: first.status ? undefined : { needs_you: {
      count: 1 + lane.merges + lane.requests.length, capped: lane.capped,
      decisions: { count: 1, items: [{ decision_id: "D-3", question: "<b>Release **now**?</b>", asked_at: "2026-12-06T08:00:00Z", task: { id: "T8", title: "Ship the board" } }] },
      merges: { count: lane.merges, items: [{ id: "T9", title: "Approve package" }] },
      wake_requests: { count: lane.requests.length, items: lane.requests.map((request) => ({ ...request, fix: { say: "Run this in your own terminal:", text: request.command, kind: "run", then: null } })) },
      ...ALL_WORKS,
    } },
  }),
  usePresence: ({ before }: { before?: string }) => {
    const page = Number(before?.slice(5) ?? 1);
    return {
      status: "success",
      data: {
        items: [{ name: `agent-${page}`, status: "active", roles: [], claims: [], reviews_owed: [], needs_you: false }],
        next_cursor: page < presenceDepth.value ? `page-${page + 1}` : null,
      },
    };
  },
  };
});

afterEach(() => {
  cleanup();
  presenceDepth.value = 11;
  cappedCounts.value = false;
  failing.value = false;
  first.status = "";
  failing.refresh.mockReset();
  lane.requests = [];
  lane.merges = 1;
  lane.capped = false;
});

it("says when the board could not check everything", () => {
  const { rerender } = render(<DashboardTab />);
  expect(screen.queryByText(/could not check everything/)).toBeNull();
  lane.capped = true;
  rerender(<DashboardTab />);
  expect(within(screen.getByRole("region", NEEDS)).getByText(/The board could not check everything\./)).toBeTruthy();
});

const NEEDS = { name: /^Needs you/ };

it("shows merge work and renders the owner question as text", () => {
  render(<DashboardTab taskHref={(id) => `/workspace/${id}`} />);
  const needs = screen.getByRole("region", NEEDS);
  expect(within(needs).getByRole("link", { name: "Approve package" }).getAttribute("href")).toBe("/workspace/T9");
  expect(within(needs).getByText("<b>Release now?</b>")).toBeTruthy();
  expect(needs.querySelector("b")).toBeNull();
});

it("uses board counts independently of the task preview", () => {
  render(<DashboardTab />);
  expect(screen.getByRole("progressbar").getAttribute("value")).toBe("40");
  expect(screen.getByRole("progressbar").getAttribute("max")).toBe("53");
});

it("shows milestones and excludes ordinary posts", () => {
  render(<DashboardTab />);
  const milestones = screen.getByRole("region", { name: "Recent milestones" });
  expect(within(milestones).getAllByRole("listitem")).toHaveLength(3);
  expect(within(milestones).getByText("Merged")).toBeTruthy();
  expect(within(milestones).getByText("Closed without merge")).toBeTruthy();
});

it("reads in the order of what matters: the numbers, what needs the owner, who can receive work, what has happened", () => {
  presenceDepth.value = 3;
  render(<DashboardTab />);
  const headings = [...document.querySelectorAll("h1, h2, h3")].map((node) => `${node.tagName} ${node.textContent}`);
  expect(headings).toEqual(["H1 Dashboard", "H2 Board progress", "H2 Needs you 2", "H3 Ready to merge", "H3 Owner questions", "H2 Can receive work", "H2 Recent milestones"]);
  expect(within(screen.getByRole("region", { name: "Can receive work" })).getAllByRole("listitem")).toHaveLength(3);
  // The columns come from the grid alone: the keyboard goes where the eye goes, at every width.
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  expect(css).not.toMatch(/display:\s*contents/);
  expect([...css.replace(/\/\*.*?\*\//gs, "").matchAll(/([^{}]+)\{[^{}]*\sorder:/g)].map((rule) => rule[1]!.trim())).toEqual([".dashboard-strip > progress"]);
});

const strip = () => within(screen.getByRole("region", { name: "Board progress" }));
const numbers = () => strip().getAllByText((_, node) => node?.tagName === "P").map((node) => node.textContent);

it("has one low strip with the four numbers and the bar", () => {
  render(<DashboardTab />);
  expect(numbers()).toEqual(["40 of 53 tasks shipped", "2 to merge", "4 in flight", "1 review waiting"]);
  expect(strip().getByRole("progressbar", { name: "Tasks shipped" })).toBeTruthy();
});

it("labels capped task counts and omits a determinate ratio when either input is capped", () => {
  cappedCounts.value = true;
  render(<DashboardTab />);
  expect(numbers()).toEqual(["40+ of 53+ tasks shipped", "2+ to merge", "4+ in flight", "1+ reviews waiting", "Counts marked + are lower bounds."]);
  expect(screen.queryByRole("progressbar")).toBeNull();
});

it("says in each box that its answer is on the way, and offers Retry where it did not come", async () => {
  first.status = "loading";
  const { rerender } = render(<DashboardTab />);
  for (const name of ["Board progress", "Needs you", "Recent milestones"]) {
    expect(within(screen.getByRole("region", { name })).getByRole("status").textContent).toBe("Loading…");
  }
  expect(screen.queryByText(/Nothing waits/)).toBeNull();
  // Without its numbers the strip needs its title: only the one that has them hides it.
  expect(screen.getByRole("region", { name: "Board progress" }).hasAttribute("data-low")).toBe(true);
  expect(readFileSync("src/features/dashboard/dashboard.css", "utf8")).toMatch(/\n\.dashboard-section:not\(\[data-low\]\) > #dashboard-progress \{[^}]*clip-path/);
  first.status = "error";
  rerender(<DashboardTab />);
  for (const name of ["Board progress", "Needs you", "Recent milestones"]) {
    await userEvent.click(within(screen.getByRole("region", { name })).getByRole("button", { name: "Retry" }));
  }
  expect(failing.refresh).toHaveBeenCalledTimes(3);
});

it("names the task of every milestone, also one that is no longer among the newest tasks", () => {
  render(<DashboardTab taskHref={(id) => `/tasks/${id}`} />);
  const milestones = within(screen.getByRole("region", { name: "Recent milestones" }));
  expect(milestones.getByRole("link", { name: "Lay the keel" }).getAttribute("href")).toBe("/tasks/T2");
});

it("has a word for each kind of event that the board sends as a milestone, and for no other", () => {
  const server = readFileSync("../src/agent_board/web_api/tasks.py", "utf8");
  const kinds = [...(/^MILESTONE_KINDS = \(([^)]*)\)/m.exec(server)?.[1] ?? "").matchAll(/"([^"]+)"/g)].map((kind) => kind[1]);
  expect(kinds).toHaveLength(6);
  expect([...MILESTONES].sort()).toEqual(kinds.sort());
});

it("counts only building, fixing, reviewing and owner-blocked tasks as in flight", () => {
  render(<DashboardTab />);
  expect(numbers()).toContain("4 in flight");
});

it("gives Needs you a title as large as the others, and forbids side accent stripes in either feature", () => {
  render(<DashboardTab />);
  const title = screen.getByRole("heading", NEEDS);
  expect(title.className).toBe(screen.getByRole("heading", { name: "Can receive work" }).className);
  const own = /\n\.dashboard-owner \{([^}]*)\}/.exec(readFileSync("src/features/dashboard/dashboard.css", "utf8"))?.[1];
  expect(title.querySelector(".dashboard-owner")).toBeTruthy();
  expect(own).toBeTruthy();
  expect(own).not.toMatch(/font-size|font-weight|background/);
  const dashboard = dirname(fileURLToPath(import.meta.url));
  const folders = [dashboard, resolve(dashboard, "../agents")];
  const sheets = folders.flatMap((folder) => readdirSync(folder, { recursive: true, encoding: "utf8" })
    .filter((name) => name.endsWith(".css"))
    .map((name) => resolve(folder, name)));
  expect(sheets.length).toBeGreaterThanOrEqual(2);
  for (const sheet of sheets) {
    expect(readFileSync(sheet, "utf8")).not.toMatch(/border-(?:left|inline-start)(?:-color)?\s*:|box-shadow\s*:\s*inset\s+[1-9]/i);
  }
});

it("hides the page heading visually but keeps it in the document", () => {
  render(<DashboardTab board="agent-board" name="agent-board" />);
  const h1 = screen.getByRole("heading", { name: "Dashboard", level: 1 });
  expect(h1.classList.contains("sr-only")).toBe(true);
  expect(screen.getByText("All is well in agent-board")).toBeTruthy();
});

it("shares the header's left edge: 48 px on desktop, 16 px on a phone, moved only by the shared page edge", () => {
  const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "dashboard.css"), "utf8");
  const base = /\.dashboard-tab\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(base).toMatch(/padding-inline:\s*48px/);
  expect(base).not.toMatch(/margin-inline:\s*auto/);
  expect(base).not.toMatch(/max-inline-size/);
  const styles = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../styles.css"), "utf8");
  expect(styles).toMatch(/\.ab-main:has\(> :is\([^)]*\.dashboard-tab[^)]*\)\)\s*\{[^}]*--frame:\s*var\(--page-max-data\)/);
  expect(css).toMatch(/@media \(max-width: 1023px\)\s*\{\s*\.dashboard-tab\s*\{[^}]*padding-inline:\s*16px/);
});

it("lists only decisions for the owner under Owner questions, never a question between agents", () => {
  render(<DashboardTab />);
  const needs = within(screen.getByRole("region", NEEDS));
  expect(needs.getByRole("heading", { name: "Owner questions" })).toBeTruthy();
  expect(needs.getByText("<b>Release now?</b>")).toBeTruthy();
  expect(screen.queryByText(/Which port/)).toBeNull();
});

it("has no wake list while nobody waits for approval", () => {
  render(<DashboardTab />);
  expect(screen.queryByRole("heading", { name: "Wake" })).toBeNull();
  expect(screen.getByRole("heading", { level: 2, name: "Needs you 2" })).toBeTruthy();
});

it("gives each wake request the command to copy, says it was copied and keeps the focus", async () => {
  lane.requests = [{ agent: "codex-builder", command: "board wake approve codex-builder", asked_at: "2026-12-06T08:00:00Z" }];
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  render(<DashboardTab />);
  const needs = within(screen.getByRole("region", NEEDS));
  expect(needs.getByRole("heading", { name: "Wake" })).toBeTruthy();
  expect(needs.getByText("board wake approve codex-builder").tagName).toBe("CODE");
  const copy = needs.getByRole("button", { name: "Copy the command for codex-builder" });
  await user.click(copy);
  expect(write).toHaveBeenCalledWith("board wake approve codex-builder");
  expect(needs.getByRole("status").textContent).toBe("Copied");
  expect(document.activeElement).toBe(copy);
  write.mockRejectedValue(new Error("denied"));
  await user.click(copy);
  expect(needs.getByRole("status").textContent).toBe("Could not copy. Select the text.");
});

it("says how many it leaves out and where they are", () => {
  lane.merges = 14;
  render(<DashboardTab tasksHref="/all?group=needs_you" />);
  const more = screen.getByText(/Showing 1 of 14\./);
  expect(within(more).getByRole("link", { name: "All tasks" }).getAttribute("href")).toBe("/all?group=needs_you");
});

it("keeps its numbers and lists when a refresh fails, and says how old they are", async () => {
  failing.value = true;
  render(<DashboardTab />);
  expect(screen.getByRole("progressbar").getAttribute("value")).toBe("40");
  const line = screen.getByText(/Dashboard could not refresh\. Last updated 14:05\./);
  await userEvent.click(within(line).getByRole("button", { name: "Retry" }));
  expect(failing.refresh).toHaveBeenCalledTimes(1);
});

it("starts every title of one list at the same place, after the longest id", () => {
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  expect(/\n\.dashboard-list \{([^}]*)\}/.exec(css)?.[1]).toMatch(/grid-template-columns:\s*max-content minmax\(0, 1fr\)/);
  const row = /\n\.dashboard-list > li \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(row).toMatch(/grid-column:\s*1 \/ -1/);
  expect(row).toMatch(/grid-template-columns:\s*subgrid/);
});

it("never cuts a list: the page scrolls, not a box", () => {
  render(<DashboardTab />);
  // A box that does not scroll is no stop for the Tab key. A link can still bring the reader to it.
  expect(screen.getByRole("region", NEEDS).tabIndex).toBe(-1);
  expect(document.querySelector("[tabindex='0']")).toBeNull();
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  expect(css).not.toMatch(/overflow(?:-[xy]|-block|-inline)?:\s*(?:auto|scroll|hidden)/);
  expect(css).not.toMatch(/\s(?:max-)?block-size:\s*0/);
});

it("fills the room under the top bar and grows with its content, so that a short page never scrolls and a long one can be read to its end", () => {
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  const tab = /\.dashboard-tab\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(tab).toMatch(/min-block-size:\s*calc\(100% - var\(--head-h, 0px\) - var\(--notice-h, 0px\)\)/);
  // A fixed height lets the content run out of the page, over the space that is kept for the phone's tab bar.
  expect(tab).not.toMatch(/(?:^|\s)(?:block-size|height):/);
});
