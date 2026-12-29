// @vitest-environment happy-dom
// "Can receive work": who gets the next task when it comes, what they do now, and how they are reached.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Stopped } from "../../components/stopped-at";
import type { PresenceItem } from "../../data";
import { needsOf } from "../lane/fixtures";
import { wakeEnd, withProblems } from "../needs/fixtures";
import { CanReceive } from "./can-receive";

const roster = vi.hoisted(() => ({ items: [] as unknown[], status: "success", updatedAt: 0, next: null as string | null }));
vi.mock("../../data", async (original) => ({
  ...await original<object>(),
  usePresence: ({ before }: { before?: string }) => ({
    status: roster.status, updatedAt: roster.updatedAt, refresh: vi.fn(),
    data: roster.items.length === 0 && roster.status !== "success" ? undefined : { items: before === undefined ? roster.items : [], next_cursor: null },
  }),
}));

const at = (hours: number, minutes: number) => new Date(new Date().setHours(hours, minutes, 0, 0)).toISOString();
const inDays = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString();
const agent = (name: string, extra: Partial<PresenceItem> = {}): PresenceItem => ({
  name, kind: "claude", team: null, roles: [], status: "waiting", status_since: null, last_seen_at: null, claims: [], claims_more: false,
  reviews_owed: [], reviews_more: false, unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, needs_you: false, fix: null, ...extra,
});
const building = (task: string) => ({ claims: [{ task, title: "x", state: "building" as const }] });

function show(items: PresenceItem[], needs = needsOf([])): void {
  roster.items = items;
  roster.updatedAt = new Date(at(14, 5)).getTime();
  render(<CanReceive board="lantern" needs={needs} taskHref={(id) => `/tasks/${id}`} agentsHref="/agents" />);
}
const section = () => within(screen.getByRole("region", { name: "Can receive work" }));
const rows = () => section().queryAllByRole("listitem").map((row) => row.textContent);
afterEach(() => { cleanup(); roster.items = []; roster.status = "success"; });

it("names who can be reached, what they do and how, the lead first and then who has work", () => {
  show([
    agent("codex-fern", { status: "quiet", wake: { state: "verified", expires_at: inDays(3) } }),
    agent("grok-pike", building("T33")),
    agent("claude-juno", { reviews_owed: [{ task: "T28", request_event: "e-1", picked_up_at: at(0, 0) }] }),
    agent("claude-iris", { roles: ["lead"] }),
  ]);
  expect(rows()).toEqual([
    "claude-irisIdleListening", "grok-pikeBuilding T33Listening",
    "claude-junoReviewing T28 since 00:00Listening", expect.stringMatching(/^codex-fernIdleStarts when asked, until /),
  ]);
  expect(section().getByRole("link", { name: "Open task T33" }).getAttribute("href")).toBe("/tasks/T33");
});

it("leaves out who cannot be reached: one with work stands under Needs you, the others are only counted", () => {
  show([
    agent("claude-juno"), agent("lost-with-work", { status: "active", needs_you: true }), agent("wake-over", { status: "quiet" }), agent("asleep", { status: "quiet" }),
    agent("asleep-too", { status: "quiet" }), agent("helper", { helper_of: "claude-juno" }), agent("gone", { status: "ended" }),
  ], withProblems(needsOf([]), { wakes: [wakeEnd("wake-over")] }));
  expect(rows()).toEqual(["claude-junoIdleListening"]);
  const rest = section().getByText(/not reachable/);
  expect(rest.textContent).toBe("2 more are not reachable, and no work waits for them. See Agents.");
  expect(within(rest).getByRole("link", { name: "Agents" }).getAttribute("href")).toBe("/agents");
});

it("says it for one", () => {
  show([agent("claude-juno"), agent("asleep", { status: "quiet" })]);
  expect(section().getByText(/not reachable/).textContent).toBe("1 more is not reachable, and no work waits for it. See Agents.");
});

it("an agent the board does not know enough about is neither reachable nor a problem", () => {
  show([agent("claude-juno"), agent("new-one", { needs_you: null }), agent("quiet-one", { status: "quiet", needs_you: null })]);
  expect(rows()).toEqual(["claude-junoIdleListening"]);
  expect(section().getByText(/not known/).textContent).toBe("For 2 more it is not known yet. See Agents.");
});

it("never says that nobody can when it does not know", () => {
  show([agent("new-one", { needs_you: null })]);
  expect(section().queryByText("Nobody right now.")).toBeNull();
  expect(section().getByText(/not known/).textContent).toBe("It is not known yet. See Agents.");
  cleanup();
  show([agent("asleep", { status: "quiet" })]);
  expect(section().getByText("Nobody right now.")).toBeTruthy();
});

it("does not list one whose wake a limit holds back", () => {
  show([agent("held", { status: "quiet", wake: { state: "verified", expires_at: inDays(3) }, wake_limit: { limit: "day", next_wake_at: inDays(1) } })]);
  expect(rows()).toEqual([]);
  expect(section().getByText(/not reachable/)).toBeTruthy();
});

it("holds eight and names the Agents page for the rest", () => {
  show(Array.from({ length: 11 }, (_, n) => agent(`agent-${n}`)));
  expect(rows()).toHaveLength(8);
  expect(section().getByText(/3 more can/).textContent).toBe("3 more can. See Agents.");
});

it("speaks in the past while the board has stopped", () => {
  roster.items = [agent("claude-juno"), agent("codex-fern", { status: "quiet", wake: { state: "verified", expires_at: inDays(3) } })];
  roster.updatedAt = new Date(at(14, 5)).getTime();
  roster.status = "error";
  render(<Stopped value={new Date(at(14, 5))}><CanReceive board="lantern" needs={needsOf([])} /></Stopped>);
  expect(rows().map((row) => row?.replace(/.*Idle/, ""))).toEqual(["Listening at 14:05", "Could start when asked at 14:05"].map((text) => expect.stringContaining(text)));
});
