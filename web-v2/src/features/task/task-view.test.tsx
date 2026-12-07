// @vitest-environment happy-dom
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PublicEvent, TaskDetail } from "./api-types";
import fixture from "./fixture/t71.json";
import { eventsFromApi } from "./from-api";
import { createFixtureSource } from "./source";
import { TaskStoryView as TaskView } from "./task-view";
import type { BoardEvent, TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const NOW = Date.parse("2026-12-04T05:00:00Z");

function mockMotion(reduced: boolean): void {
  window.matchMedia = (query: string) => ({
    matches: reduced && query.includes("prefers-reduced-motion"),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
  });
}

beforeEach(() => {
  mockMotion(false);
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(cleanup);

async function open(extra: Partial<TaskSnapshot> = {}, anchor: string | null = null) {
  const source = createFixtureSource({ ...snapshot, ...extra });
  render(<TaskView source={source} taskId="T71" anchor={anchor} nowMs={NOW} timeZone="UTC" />);
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  return source;
}

it("shows the compact header: title, risk, ring, stage chips and people", async () => {
  await open();
  expect(screen.getByText("High risk")).toBeTruthy();
  expect(screen.getByRole("img", { name: "8 of 9 stages done" })).toBeTruthy();
  const flow = screen.getByRole("list", { name: "Task flow" });
  const chips = within(flow).getAllByRole("listitem").map((item) => item.textContent);
  expect(chips).toEqual(["Brief", "Claim", "Q&A", "Review", "Findings", "Fix", "Verdict", "PR", "Merge"]);
  expect(within(flow).getByRole("link", { name: "Fix" }).getAttribute("href")).toBe("#m-fix");
  expect(within(flow).getByText("PR").closest("[aria-current]")?.getAttribute("aria-current")).toBe("step");
  expect(screen.getByLabelText("Build: codex-a")).toBeTruthy();
  expect(screen.getByLabelText("Review: reviewer-claude-1")).toBeTruthy();
});

it("shows the owner marker as a pill with a dot, not a side stripe", async () => {
  await open({ detail: { ...snapshot.detail, next_to_act: "owner" } });
  const pill = screen.getByText("Needs you");
  expect(pill.className).toContain("task-needs");
  expect(pill.querySelector("i")).not.toBeNull();
});

it("says the owner has nothing to do when the next step is not theirs", async () => {
  const fixing = { ...snapshot.detail, state: "fixing" as const, next_to_act: "codex-a", current_verdict: null, review_request_id: "e-2108" };
  await open({ events: snapshot.events.filter((item) => item.id <= "e-2121"), detail: fixing });
  expect(screen.queryByText("Your merge")).toBeNull();
  const banner = screen.getByRole("region", { name: "What happens next" });
  expect(within(banner).getByText("No action from you")).toBeTruthy();
  expect(within(banner).queryByText("Needs you")).toBeNull();
});

it("nests the answer inside its question card", async () => {
  await open();
  const card = screen.getByRole("article", { name: "Question Q-140" });
  expect(within(card).getByText(/May I add one narrow read-only helper/)).toBeTruthy();
  expect(within(card).getByText(/never call bind_helper/)).toBeTruthy();
  expect(within(card).getByText("answered")).toBeTruthy();
});

it("nests a reply inside the finding it answers", async () => {
  await open();
  const card = screen.getByRole("article", { name: "Findings from reviewer-claude-1" });
  expect(within(card).getByText(/Once the server accepted the join/)).toBeTruthy();
  const other = screen.getByRole("article", { name: "Findings from security-claude-1" });
  expect(within(other).queryByText(/Once the server accepted the join/)).toBeNull();
});

it("links each finding to its fix round and its verdict", async () => {
  await open();
  const card = screen.getByRole("article", { name: "Findings from security-claude-1" });
  expect(within(card).getByRole("link", { name: /Fix round 1/ }).getAttribute("href")).toBe("/tasks/T71#m-fix");
  expect(within(card).getByRole("link", { name: /Passed on 410715b/ }).getAttribute("href")).toBe("/tasks/T71#m-verdict");
});

it("makes verdicts, findings and the PR stand out and leaves the rest plain", async () => {
  await open();
  const emphasised = [...document.querySelectorAll("section[data-emphasis='true']")].map((item) => item.id);
  expect(emphasised).toEqual(["m-findings", "m-verdict", "m-pr"]);
  expect(document.getElementById("m-claim")?.getAttribute("data-emphasis")).toBe("false");
});

it("folds status chatter into a single collapsed line per run", async () => {
  await open();
  const lines = screen.getAllByText(/status lines?:/);
  expect(lines.map((item) => item.textContent)).toEqual([
    "5 status lines: suite slot taking, suite slot free, review started ×2, usage note",
    "3 status lines: suite slot ×2, delta review started",
    "2 status lines: suite slot taking, suite slot free",
  ]);
  for (const line of lines) expect(line.closest("details")?.hasAttribute("open")).toBe(false);
});

it("does not claim that nobody is working when there is no live signal", async () => {
  await open();
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.queryByText(/nobody is working/i)).toBeNull();
});

it("shows the typing indicator only from a real fresh heartbeat", async () => {
  await open({ signals: [{ agent: "codex-a", taskId: "T71", kind: "run_heartbeat", at: "2026-12-04T04:59:48Z" }] });
  const status = screen.getByRole("status");
  expect(status.textContent).toContain("codex-a is working on T71");
  expect(status.textContent).toContain("heartbeat 12s ago");
  expect(screen.queryByText("Nobody is working on T71 now.")).toBeNull();
});

it("ignores a stale heartbeat", async () => {
  await open({ signals: [{ agent: "codex-a", taskId: "T71", kind: "run_heartbeat", at: "2026-12-04T04:50:00Z" }] });
  expect(screen.queryByRole("status")).toBeNull();
});

const live: BoardEvent = {
  id: "e-2300",
  type: "post",
  at: "2026-12-04T04:59:00Z",
  author: "observer",
  text: "Merge is yours whenever you are ready and the PR waits for nobody else.",
};

it("reveals a new live message word by word and skips on click", async () => {
  const user = userEvent.setup();
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  const reveal = await screen.findByTestId("live-reveal");
  expect(reveal.textContent).not.toContain("waits for nobody else");
  await user.click(reveal);
  expect(screen.getByTestId("live-reveal").textContent).toContain("waits for nobody else");
});

it("skips the reveal on a key press", async () => {
  const user = userEvent.setup();
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  const reveal = await screen.findByTestId("live-reveal");
  reveal.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByTestId("live-reveal").textContent).toContain("waits for nobody else");
});

it("renders history at once with no reveal", async () => {
  await open();
  expect(screen.queryByTestId("live-reveal")).toBeNull();
  expect(screen.getByText(/Fresh Sol helper codex-c2 is the sole implementer/)).toBeTruthy();
});

it("shows a live message at once when reduced motion is on", async () => {
  mockMotion(true);
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  await waitFor(() => expect(screen.getByTestId("live-reveal").textContent).toContain("waits for nobody else"));
});

it("scrolls to and focuses the milestone named by the deep link", async () => {
  await open({}, "m-fix");
  const target = document.getElementById("m-fix");
  await waitFor(() => expect(document.activeElement).toBe(target));
  expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  expect(target?.getAttribute("data-target")).toBe("true");
});

it("gives every milestone a link that can be copied", async () => {
  await open();
  const link = screen.getByRole("link", { name: "Link to Fix round 1" });
  expect(link.getAttribute("href")).toBe("/tasks/T71#m-fix");
});

it("renders event text as text, never as HTML", async () => {
  const hostile: BoardEvent = { id: "e-2400", type: "post", at: "2026-12-04T04:00:00Z", author: "observer", text: "<img src=x onerror=alert(1)> <b>bold</b>" };
  await open({ events: [...snapshot.events, hostile] });
  expect(document.querySelector("img")).toBeNull();
  expect([...document.querySelectorAll("b")].some((item) => item.textContent === "bold")).toBe(false);
  expect(screen.getAllByText("<img src=x onerror=alert(1)> <b>bold</b>").length).toBeGreaterThan(0);
});

it("shows a clear message for a task that does not exist", async () => {
  const source = createFixtureSource(snapshot);
  render(<TaskView source={source} taskId="T999" anchor={null} nowMs={NOW} />);
  expect((await screen.findByRole("alert")).textContent).toContain("T999");
});

describe("the Next banner follows the task detail, not the events", () => {
  const base = { board: "web", task_id: "T71" };
  const ev = (n: number, rest: Omit<PublicEvent, "id" | "created_at" | "board" | "task_id">): PublicEvent =>
    ({ ...base, ...rest, id: `e-${n}`, created_at: `2026-12-06T00:${String(n % 60).padStart(2, "0")}:00Z` }) as PublicEvent;
  const detail = (patch: Partial<TaskDetail>): TaskDetail => ({ ...(snapshot.detail as TaskDetail), ...patch });

  it("names the replacement reviewer and the requested commit after a reviewer reassignment during review", async () => {
    const events = eventsFromApi([
      ev(1, { type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } }),
      ev(2, { type: "claim", author: "builder", cause_id: null, payload: {} }),
      ev(3, { type: "review.request", author: "builder", cause_id: "e-1", payload: { commit: "d73092f" } }),
      ev(4, { type: "verdict", author: "codex-rev-3", cause_id: "e-3", payload: { commit: "d73092f", result: "findings", text: "P1s." } }),
      ev(5, { type: "review.request", author: "builder", cause_id: "e-4", payload: { commit: "5ef8dd2" } }),
      ev(6, { type: "review.request", author: "builder", cause_id: "e-5", payload: { commit: "d8646bc" } }),
      ev(7, { type: "task.assign", author: "lead", cause_id: null, payload: { builder: "builder", reviewer: "rev-new" } }),
    ]);
    await open({ events, detail: detail({ state: "in_review", reviewer: "rev-new", next_to_act: "rev-new", review_request_id: "e-6", current_verdict: null, open_findings: [], open_decisions: [] }) });
    const banner = screen.getByRole("region", { name: "What happens next" });
    expect(banner.textContent).toContain("Next: rev-new reviews d8646bc.");

    expect(document.querySelector("[data-event=e-7] .task-body .agent-name:last-child")?.textContent).toBe("rev-new");

    expect(within(banner).getByText("No action from you")).toBeTruthy();
  });

  it("says cancelled on a history page that holds only the cancellation", async () => {
    const events = eventsFromApi([ev(9, { type: "task.cancel", author: "lead", cause_id: null, payload: { reason: "Not needed." } })]);
    await open({ events, detail: detail({ state: "cancelled", next_to_act: null, review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [] }) });
    const banner = screen.getByRole("region", { name: "What happens next" });
    expect(within(banner).getByText("Cancelled: nothing left to do.")).toBeTruthy();
    expect(within(banner).queryByText("Needs you")).toBeNull();
  });
});

describe("the header and banner follow the fresh task detail", () => {
  const base = { board: "web", task_id: "T71" };
  const ev = (n: number, rest: Omit<PublicEvent, "id" | "created_at" | "board" | "task_id">): PublicEvent =>
    ({ ...base, ...rest, id: `e-${n}`, created_at: `2026-12-06T00:${String(n % 60).padStart(2, "0")}:00Z` }) as PublicEvent;
  const detail = (patch: Partial<TaskDetail>): TaskDetail => ({ ...(snapshot.detail as TaskDetail), ...patch });
  const currentChip = () => {
    const flow = screen.getByRole("list", { name: "Task flow" });
    return [...flow.querySelectorAll("[aria-current='step']")].map((item) => item.textContent);
  };

  it("marks no current step on a cancellation-only page and shows the reason in the banner", async () => {
    const events = eventsFromApi([ev(9, { type: "task.cancel", author: "lead", cause_id: null, payload: { reason: "Superseded by T95." } })]);
    await open({ events, detail: detail({ state: "cancelled", next_to_act: null, review_request_id: null, current_verdict: null }) });
    expect(currentChip()).toEqual([]);
    const banner = screen.getByRole("region", { name: "What happens next" });
    expect(banner.textContent).toContain("Superseded by T95.");
  });

  it("takes the current step from the state on a page holding only the review request", async () => {
    const events = eventsFromApi([ev(30, { type: "review.request", author: "codex-a", cause_id: null, payload: { commit: "d8646bc" } })]);
    await open({ events, detail: detail({ state: "in_review", next_to_act: "reviewer-claude-1", review_request_id: "e-30", current_verdict: null }) });
    expect(currentChip()).toEqual(["Verdict"]);
  });

  it("names the people from the detail and refreshes them on a live reassignment", async () => {
    const source = await open();
    expect(screen.getByLabelText("Build: codex-a")).toBeTruthy();
    expect(screen.getByLabelText("Review: reviewer-claude-1")).toBeTruthy();
    expect(screen.getByLabelText("Lead: observer")).toBeTruthy();
    act(() => source.push("T71", { detail: detail({ state: "in_review", reviewer: "rev-new", next_to_act: "rev-new", current_verdict: null }) }));
    expect(screen.getByLabelText("Review: rev-new")).toBeTruthy();
    expect(screen.queryByLabelText("Review: reviewer-claude-1")).toBeNull();
  });

  it("states the known review result and the lead's handoff, without asking the owner yet", async () => {
    await open();
    const banner = screen.getByRole("region", { name: "What happens next" });
    expect(banner.textContent).toContain("Review passed at 410715b. Next: observer. Your merge comes after.");
    expect(banner.textContent).toContain("Join succeeds after the server accepts it");
    expect(within(banner).queryByText("Needs you")).toBeNull();
    expect(screen.queryByText("Your merge")).toBeNull();
    expect(currentChip()).toEqual(["PR"]);
  });

  it("keeps the current chip's milestone link and marks it as the current step", async () => {
    await open();
    const flow = screen.getByRole("list", { name: "Task flow" });
    const pr = within(flow).getByRole("link", { name: "PR" });
    expect(pr.getAttribute("href")).toBe("#m-pr");
    expect(pr.getAttribute("aria-current")).toBe("step");
    expect(pr.getAttribute("data-state")).toBe("current");
  });

  it("shows a current chip with no milestone yet as plain text", async () => {
    const events = eventsFromApi([ev(30, { type: "review.request", author: "codex-a", cause_id: null, payload: { commit: "d8646bc" } })]);
    await open({ events, detail: detail({ state: "in_review", next_to_act: "reviewer-claude-1", review_request_id: "e-30", current_verdict: null }) });
    const flow = screen.getByRole("list", { name: "Task flow" });
    expect(within(flow).queryByRole("link", { name: "Verdict" })).toBeNull();
    expect(within(flow).getByText("Verdict").getAttribute("aria-current")).toBe("step");
  });

  it("asks the owner for the merge only when the server names the owner next", async () => {
    await open({ detail: detail({ next_to_act: "owner" }) });
    const banner = screen.getByRole("region", { name: "What happens next" });
    expect(banner.textContent).toContain("Review passed at 410715b. Next: your merge.");
    expect(within(banner).getByText("Needs you")).toBeTruthy();
    expect(screen.getByText("Your merge")).toBeTruthy();
  });
});
