// @vitest-environment happy-dom

/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { DashboardTab } from "./index";

const { presenceDepth, cappedCounts, failing, lane } = vi.hoisted(() => ({
  failing: { value: false, refresh: vi.fn() },
  lane: { requests: [] as { agent: string; command: string; asked_at: string }[], merges: 1, capped: false },
  presenceDepth: { value: 11 },
  cappedCounts: { value: false },
}));

vi.mock("../../data", async (original) => {
  const { ALL_WORKS } = await original<typeof import("../../data")>();
  return {
  useOverview: () => ({
    status: failing.value ? "error" : "success",
    updatedAt: new Date().setHours(14, 5),
    refresh: failing.refresh,
    data: {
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
        { id: "e-1", type: "task.done", task_id: "T8", created_at: "2026-12-06T08:00:00Z", payload: { merged_commit: "abc1234" } },
        { id: "e-3", type: "task.done", task_id: "T8", created_at: "2026-12-06T07:00:00Z", payload: { merged_commit: null } },
      ], next_cursor: null },
      tasks: { items: [{ id: "T8", title: "Ship the board" }], next_cursor: null },
    },
  }),
  useLane: () => ({
    status: "success",
    data: { needs_you: {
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
  expect(within(milestones).getAllByRole("listitem")).toHaveLength(2);
  expect(within(milestones).getByText("Merged")).toBeTruthy();
  expect(within(milestones).getByText("Closed without merge")).toBeTruthy();
});

it("says who can receive work, under what needs the owner", () => {
  presenceDepth.value = 3;
  render(<DashboardTab />);
  const column = document.querySelector(".dashboard-needs")!;
  expect([...column.querySelectorAll("h2")].map((node) => node.textContent)).toEqual(["Needs you 2", "Can receive work"]);
  expect(within(screen.getByRole("region", { name: "Can receive work" })).getAllByRole("listitem")).toHaveLength(3);
});

it("labels capped task counts and omits a determinate ratio when either input is capped", () => {
  cappedCounts.value = true;
  render(<DashboardTab />);
  expect(screen.getByText("40+")).toBeTruthy();
  expect(screen.getByText(/of 53\+ tasks shipped/)).toBeTruthy();
  expect(screen.getByText("2+ to merge · 5+ cancelled")).toBeTruthy();
  expect(screen.queryByRole("progressbar")).toBeNull();
  for (const [label, value] of [["Tasks in flight", "4+"], ["Reviews waiting", "1+"]]) {
    const metric = within(screen.getByText(label!).closest("dl")!);
    expect(metric.getByText(value!)).toBeTruthy();
    expect(metric.getByText("Lower bound")).toBeTruthy();
  }
});

it("counts only building, fixing, reviewing and owner-blocked tasks as in flight", () => {
  render(<DashboardTab />);
  expect(within(screen.getByText("Tasks in flight").closest("dl")!).getByText("4")).toBeTruthy();
});

it("uses a neutral needs-you badge and forbids side accent stripes in either feature", () => {
  render(<DashboardTab />);
  const title = screen.getByRole("heading", NEEDS);
  expect(title.querySelector(".dashboard-owner-pill")).toBeTruthy();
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

it("has two numbers and no empty box for tokens", () => {
  render(<DashboardTab />);
  expect(screen.queryByText(/Tokens/)).toBeNull();
  expect([...document.querySelectorAll(".dashboard-metrics dt")].map((node) => node.textContent)).toEqual(["Tasks in flight", "Reviews waiting"]);
  const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "dashboard.css"), "utf8");
  expect(css.match(/\.dashboard-metrics\s*\{[^}]*repeat\((\d)/g)?.every((rule) => rule.endsWith("2"))).toBe(true);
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

it("never cuts the list of what needs the owner: the page scrolls, not the box", () => {
  render(<DashboardTab />);
  // A box that does not scroll is no stop for the Tab key. A link can still bring the reader to it.
  expect(screen.getByRole("region", NEEDS).tabIndex).toBe(-1);
  expect(screen.getByRole("region", { name: "Recent milestones" }).tabIndex).toBe(0);
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  const wide = css.slice(css.indexOf("@container dashboard"));
  // With a smallest height of 0, the boxes in the column shrink.
  const needs = /\n {2}\.dashboard-needs \{\s*grid([^}]*)\}/.exec(wide)?.[1];
  expect(needs).toBeTruthy();
  expect(needs).not.toMatch(/block-size/);
  // The other column adds no height of its own: a long list of milestones scrolls in its box.
  expect(/\n {2}\.dashboard-main \{\s*grid([^}]*)\}/.exec(wide)?.[1]).toMatch(/\sblock-size:\s*0;\s*min-block-size:\s*100%/);
});

it("fills the room under the top bar and grows with its content, so that a short page never scrolls and a long one can be read to its end", () => {
  const css = readFileSync("src/features/dashboard/dashboard.css", "utf8");
  const tab = /\.dashboard-tab\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(tab).toMatch(/min-block-size:\s*calc\(100% - var\(--head-h, 0px\) - var\(--notice-h, 0px\)\)/);
  // A fixed height lets the content run out of the page, over the space that is kept for the phone's tab bar.
  expect(tab).not.toMatch(/(?:^|\s)(?:block-size|height):/);
});
