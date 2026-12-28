// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ReviewTrail, ReviewTrailLanding, ReviewTrailRound } from "./api-types";
import fixture from "./fixture/t71.json";
import { exactTrail, noMergeTrail, unknownTrail } from "./fixture/review-trail";
import { createFixtureSource } from "./source";
import { TaskStoryView as TaskView } from "./task-view";
import type { BoardEvent, TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const NOW = Date.parse("2026-12-04T05:00:00Z");
const MERGED = "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432";
const merge: BoardEvent = { id: "e-2150", type: "merge", at: "2026-12-04T00:30:00Z", author: "observer", sha: MERGED, text: "Merged." };

const findings: ReviewTrailRound = {
  request_event_id: "e-2108", requested_commit: "c086eba", reviewer: "reviewer-claude-1", outcome: "findings", outcome_event_id: "e-2121",
  findings_excerpt: "Ineligible host still fails the join on whoami/Busy (session orphaned).", fix_request_event_id: "e-2124", fix_commit: "410715b",
};
const pass: ReviewTrailRound = {
  request_event_id: "e-2124", requested_commit: "410715b", reviewer: "reviewer-claude-1", outcome: "pass", outcome_event_id: "e-2131",
  findings_excerpt: null, fix_request_event_id: null, fix_commit: null,
};
const exact: ReviewTrailLanding = { status: "exact", pass_event_id: "e-2131", close_event_id: "e-2150", reviewed_commit: "410715b", merged_commit: MERGED };

beforeEach(() => {
  window.matchMedia = (query: string) => ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined });
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(cleanup);

async function open(trail: ReviewTrail | null | undefined, extra: BoardEvent[] = []) {
  const detail = { ...snapshot.detail, review_trail: trail };
  render(<TaskView source={createFixtureSource({ ...snapshot, detail, events: [...snapshot.events, ...extra] })} taskId="T71" anchor={null} nowMs={NOW} timeZone="UTC" />);
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
}

const block = () => screen.getByRole("region", { name: "Review trail" });
const rows = () => within(block()).getAllByRole("listitem");
const trail = (patch: Partial<ReviewTrail>): ReviewTrail => ({ rounds: [findings, pass], truncated: false, landing: exact, ...patch });

it("shows no trail when the task has none", async () => {
  for (const none of [undefined, null, { rounds: [], truncated: false, landing: exact }]) {
    await open(none);
    expect(screen.queryByRole("region", { name: "Review trail" })).toBeNull();
    cleanup();
  }
});

it("tells a closed task's story: what was caught, the fix, the pass on the exact commit and the landing", async () => {
  await open(trail({}), [merge]);
  const list = within(block()).getByRole("list", { name: "Review rounds" });
  expect(list.tagName).toBe("OL");
  // The list markers are removed in CSS, which makes Safari drop the list role unless it is explicit.
  expect(list.getAttribute("role")).toBe("list");
  const [first, second] = rows();
  expect(first.textContent).toContain("Round 1");
  expect(first.textContent).toContain("c086eba");
  expect(first.textContent).toContain("Findings");
  expect(first.textContent).toContain("reviewer-claude-1");
  expect(first.textContent).toContain("Ineligible host still fails the join on whoami/Busy (session orphaned).");
  expect(first.textContent).toContain("Fix submitted 410715b");
  expect(second.textContent).toContain("Round 2");
  expect(second.textContent).toContain("Passed");
  expect(second.textContent).not.toContain("Fix submitted");
  const landing = within(block()).getByRole("note", { name: "Landing" });
  expect(landing.textContent).toContain("Reviewed commit in recorded merge history.");
  expect(landing.textContent).toContain("Passed 410715b");
  expect(landing.textContent).toContain("Merged 9f8e7d6");
});

it("links every event to the milestone that holds it in the timeline", async () => {
  await open(trail({}), [merge]);
  const [first, second] = rows();
  const href = (scope: HTMLElement, name: RegExp) => within(scope).getByRole("link", { name }).getAttribute("href");
  expect(href(first, /request.*c086eba/i)).toBe("/tasks/T71#m-review");
  expect(href(first, /^Findings/)).toBe("/tasks/T71#m-findings");
  expect(href(first, /fix.*410715b/i)).toBe("/tasks/T71#m-fix");
  expect(href(second, /request.*410715b/i)).toBe("/tasks/T71#m-fix");
  expect(href(second, /^Passed/)).toBe("/tasks/T71#m-verdict");
  const landing = within(block()).getByRole("note", { name: "Landing" });
  expect(href(landing, /passed.*410715b/i)).toBe("/tasks/T71#m-verdict");
  expect(href(landing, /merged.*9f8e7d6/i)).toBe("/tasks/T71#m-merge");
});

it("leaves an event outside the loaded history as plain text", async () => {
  await open(trail({ landing: { ...exact, close_event_id: "e-9999" } }));
  const landing = within(block()).getByRole("note", { name: "Landing" });
  expect(landing.textContent).toContain("Merged 9f8e7d6");
  expect(within(landing).queryByRole("link", { name: /merged/i })).toBeNull();
});

it("names pending and superseded rounds without findings or a fix", async () => {
  const superseded: ReviewTrailRound = { ...pass, request_event_id: "e-2108", requested_commit: "c086eba", outcome: "superseded", outcome_event_id: null, reviewer: null };
  const pending: ReviewTrailRound = { ...pass, outcome: "pending", outcome_event_id: null };
  await open(trail({ rounds: [superseded, pending], landing: { ...exact, status: "not_recorded", close_event_id: null, merged_commit: null } }));
  const [first, second] = rows();
  expect(first.textContent).toContain("Superseded");
  expect(second.textContent).toContain("Awaiting verdict");
  for (const row of [first, second]) expect(row.textContent).not.toMatch(/Fix submitted|Findings/);
  expect(within(first).queryByRole("link", { name: /^Superseded/ })).toBeNull();
});

it("says when a findings round has no fix yet and when a pass was accepted", async () => {
  await open(trail({ rounds: [{ ...findings, fix_request_event_id: null, fix_commit: null }, { ...pass, outcome: "accepted" }] }));
  const [first, second] = rows();
  expect(first.textContent).toContain("No fix submitted yet");
  expect(second.textContent).toContain("Pass accepted");
});

it("points to the full timeline when older rounds exist, and does not number a partial list", async () => {
  await open(trail({ truncated: true }));
  const older = within(block()).getByRole("link", { name: /older rounds/i });
  expect(older.getAttribute("href")).toBe("/tasks/T71#m-review");
  expect(rows()[0].textContent).not.toContain("Round 1");
});

it.each([
  ["exact", "Reviewed commit in recorded merge history."],
  ["equivalent", "Equivalent change verified."],
  ["unknown", "Landing not verified."],
  ["not_recorded", "No merge recorded."],
] as const)("says the %s landing in words", async (status, words) => {
  await open(trail({ landing: { ...exact, status } }), [merge]);
  const landing = within(block()).getByRole("note", { name: "Landing" });
  expect(landing.textContent).toContain(words);
  expect(landing.dataset.status).toBe(status);
  expect(within(block()).queryByRole("alert")).toBeNull();
});

it("shows commits short and copies the full value, legacy short ids as they are", async () => {
  const full = "0123456789abcdef0123456789abcdef01234567";
  await open(trail({ rounds: [{ ...findings, requested_commit: "3105c27e", fix_commit: full }, { ...pass, requested_commit: "abc12" }] }));
  const [first, second] = rows();
  expect(within(first).getByRole("button", { name: "Copy commit id 3105c27" })).toBeTruthy();
  expect(within(second).getByRole("button", { name: "Copy commit id abc12" })).toBeTruthy();
  const writeText = vi.fn(async () => undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  fireEvent.click(await within(first).findByRole("button", { name: "Copy full commit id 0123456" }));
  expect(writeText).toHaveBeenCalledWith(full);
});

it("shows no loose stars when the excerpt was cut inside a bold passage", async () => {
  await open(trail({ rounds: [{ ...findings, findings_excerpt: `Two points. **${"x".repeat(240 - 14)}` }] }));
  expect(rows()[0].textContent).toContain("Two points. xxx");
  expect(rows()[0].textContent).not.toContain("*");
});

it("keeps a file pattern at the end of a short excerpt", async () => {
  await open(trail({ rounds: [{ ...findings, findings_excerpt: "Look at src/**" }] }));
  expect(rows()[0].textContent).toContain("Look at src/**");
});

it("renders a hostile excerpt as text", async () => {
  await open(trail({ rounds: [{ ...findings, findings_excerpt: "<img src=x onerror=alert(1)> **bold**" }] }));
  expect(rows()[0].textContent).toContain("<img src=x onerror=alert(1)> bold");
  expect(block().querySelector("img, strong")).toBeNull();
});

it.each([
  [exactTrail, "Reviewed commit in recorded merge history."],
  [unknownTrail, "Landing not verified."],
  [noMergeTrail, "No merge recorded."],
])("renders the preview fixture $task.id with its rounds linked", async (fixtureSnapshot, words) => {
  render(<TaskView source={createFixtureSource(fixtureSnapshot)} taskId={fixtureSnapshot.task.id} anchor={null} nowMs={NOW} timeZone="UTC" />);
  await screen.findByRole("heading", { level: 2, name: /review trail/ });
  expect(rows().map((row) => within(row).getByRole("link", { name: /request/ }).getAttribute("href"))).toEqual(
    ["m-review", "m-fix", "m-fix-2"].map((anchor) => `/tasks/${fixtureSnapshot.task.id}#${anchor}`),
  );
  expect(within(block()).getByRole("note", { name: "Landing" }).textContent).toContain(words);
});

it("says older rounds are not loaded when no review milestone is in the loaded history", async () => {
  const early = snapshot.events.filter((event) => ["e-2101", "e-2102", "e-2103"].includes(event.id));
  const detail = { ...snapshot.detail, review_trail: trail({ truncated: true }) };
  render(<TaskView source={createFixtureSource({ ...snapshot, detail, events: early })} taskId="T71" anchor={null} nowMs={NOW} timeZone="UTC" />);
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  expect(block().textContent).toContain("Older review rounds are not loaded");
  expect(within(block()).queryByRole("link", { name: /older/i })).toBeNull();
});
