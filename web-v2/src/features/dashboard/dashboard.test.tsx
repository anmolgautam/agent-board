// @vitest-environment happy-dom

/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DashboardTab } from "./index";

const { presenceDepth, cappedCounts } = vi.hoisted(() => ({
  presenceDepth: { value: 11 },
  cappedCounts: { value: false },
}));

vi.mock("../../data", () => ({
  useOverview: () => ({
    status: "success",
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
      pending: { items: [{ id: "D-3", kind: "decision.ask", thread_id: "T8", question: "<b>Release now?</b>" }], next_cursor: null },
      activity: { items: [
        { id: "e-2", type: "post", task_id: "T8", created_at: "2026-12-06T08:30:00Z" },
        { id: "e-1", type: "task.done", task_id: "T8", created_at: "2026-12-06T08:00:00Z", payload: { merged_commit: "abc1234" } },
        { id: "e-3", type: "task.done", task_id: "T8", created_at: "2026-12-06T07:00:00Z", payload: { merged_commit: null } },
      ], next_cursor: null },
      tasks: { items: [{ id: "T8", title: "Ship the board" }], next_cursor: null },
    },
  }),
  useTasks: () => ({ status: "success", data: { items: [{ id: "T9", title: "Approve package" }], next_cursor: null } }),
  usePresence: ({ before }: { before?: string }) => {
    const page = Number(before?.slice(5) ?? 1);
    return {
      status: "success",
      data: {
        items: [{ name: `agent-${page}`, status: "active" }],
        next_cursor: page < presenceDepth.value ? `page-${page + 1}` : null,
      },
    };
  },
}));

afterEach(() => {
  cleanup();
  presenceDepth.value = 11;
  cappedCounts.value = false;
});

it("shows merge work and renders the owner question as text", () => {
  render(<DashboardTab taskHref={(id) => `/workspace/${id}`} />);
  const needs = screen.getByRole("region", { name: "Needs you" });
  expect(within(needs).getByRole("link", { name: "Approve package" }).getAttribute("href")).toBe("/workspace/T9");
  expect(within(needs).getByText("<b>Release now?</b>")).toBeTruthy();
  expect(needs.querySelector("b")).toBeNull();
});

it("uses board counts independently of the task preview and labels incomplete presence and token data", () => {
  render(<DashboardTab />);
  expect(screen.getByRole("progressbar").getAttribute("value")).toBe("40");
  expect(screen.getByRole("progressbar").getAttribute("max")).toBe("53");
  expect(screen.getByText("Showing first 10 agents")).toBeTruthy();
  expect(screen.getByText("10+")).toBeTruthy();
  expect(screen.getByText("Usage unavailable")).toBeTruthy();
});

it("shows milestones and excludes ordinary posts", () => {
  render(<DashboardTab />);
  const milestones = screen.getByRole("region", { name: "Recent milestones" });
  expect(within(milestones).getAllByRole("listitem")).toHaveLength(2);
  expect(within(milestones).getByText("Merged")).toBeTruthy();
  expect(within(milestones).getByText("Closed without merge")).toBeTruthy();
});

it("shows the exact online count once the presence cursor ends", () => {
  presenceDepth.value = 3;
  render(<DashboardTab />);
  const metric = screen.getByText("Agents online").closest("dl")!;
  expect(within(metric).getByText("3")).toBeTruthy();
  expect(within(metric).queryByText(/showing first/i)).toBeNull();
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
  const title = screen.getByRole("heading", { name: "Needs you" });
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
  render(<DashboardTab board="agent-board" />);
  const h1 = screen.getByRole("heading", { name: "Dashboard", level: 1 });
  expect(h1.classList.contains("sr-only")).toBe(true);
  expect(screen.getByText("agent-board")).toBeTruthy();
});

it("shares the header's left edge: 48 px on desktop, 16 px on a phone, centred only by the shared data frame", () => {
  const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "dashboard.css"), "utf8");
  const base = /\.dashboard-tab\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(base).toMatch(/padding-inline:\s*48px/);
  expect(base).not.toMatch(/margin-inline:\s*auto/);
  expect(base).not.toMatch(/max-inline-size/);
  const styles = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../styles.css"), "utf8");
  expect(styles).toMatch(/\.ab-main:has\(> :is\([^)]*\.dashboard-tab[^)]*\)\)\s*\{[^}]*--frame:\s*var\(--page-max-data\)/);
  expect(css).toMatch(/@media \(max-width: 1023px\)\s*\{\s*\.dashboard-tab\s*\{[^}]*padding-inline:\s*16px/);
});
