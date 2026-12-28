// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PublicEvent } from "../../data";
import { ActivityTimeline, type ActivityTimelineProps } from "./activity-view";
import { at, ev, mockStory, NOW, withFacts } from "./fixtures";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function view(extra: Partial<ActivityTimelineProps> = {}) {
  const props: ActivityTimelineProps = {
    events: mockStory(),
    now: NOW,
    hasMore: true,
    onLoadOlder: () => undefined,
    ...extra,
  };
  return { props, ...render(<ActivityTimeline {...props} />) };
}

/** The first (newest) group with this title: a task can have multiple runs. */
const group = (title: string) => screen.getAllByRole("link", { name: title })[0]?.closest("article") as HTMLElement;

describe("an event the board wrote itself", () => {
  const row = (event: PublicEvent) => {
    view({ events: [event] });
    return document.querySelector(".a-ev") as HTMLElement;
  };

  it("names the agent it is about and shows that agent's mark", () => {
    const nudge = row(ev("pickup.nudge", "T1", at(12, 0), { target: "claude-builder-30" }, null));
    expect(nudge.querySelector(".a-line")?.textContent).toBe("claude-builder-30 was reminded to pick it up");
    expect(nudge.querySelector(".av")?.textContent).toBe("C30");
    cleanup();
    expect(row(ev("state.stale", "T1", at(12, 0), { agent: "claude-docs" }, null)).querySelector(".a-line")?.textContent).toBe("claude-docs's claim expired");
  });

  it("shows the board's mark and a whole sentence when no agent is known", () => {
    const nudge = row(ev("pickup.nudge", "T1", at(12, 0), { target: null }, null));
    expect(nudge.querySelector(".a-line")?.textContent).toBe("Still waits for someone to pick it up");
    expect(nudge.querySelector(".a-av-sys")).toBeTruthy();
  });
});

describe("continuous activity", () => {
  it("keeps one task run together across midnight and shows local timestamps on each update", async () => {
    const recent = ev("post", "T1", at(0, 7), { text: "New post" });
    const earlier = ev("post", "T1", at(23, 59, 12), { text: "Older post" });
    view({ events: [recent, earlier] });
    expect(screen.queryAllByRole("heading", { level: 2 })).toHaveLength(0);
    const run = screen.getByRole("article", { name: "T1" });
    await userEvent.click(within(run).getByRole("button", { name: "2 updates" }));
    const timestamps = [...run.querySelectorAll("time")];
    expect(timestamps.map((stamp) => stamp.textContent)).toEqual(["00:07", "Yesterday 23:59"]);
    expect(timestamps[1]?.dateTime).toBe(earlier.created_at);
    expect(timestamps[1]?.title).toMatch(/12 December 2026.*23:59:00/);
  });
});

describe("task groups", () => {
  it("heads a group with the task title linking to the task, and its T-number", () => {
    view();
    const [link] = screen.getAllByRole("link", { name: "Fold long briefs on the task page" });
    if (link === undefined) throw new Error("no link");
    expect(link.getAttribute("href")).toContain("/tasks/T251");
    const run = screen.getByRole("article", { name: "Fold long briefs on the task page" });
    expect(within(run).getByText("T251")).toBeTruthy();
  });

  it("shows the newest event and folds the rest behind N updates", async () => {
    view();
    const t251 = group("Fold long briefs on the task page");
    const more = within(t251).getByRole("button", { name: /3 updates/ });
    expect(more.getAttribute("aria-expanded")).toBe("false");
    expect(within(t251).getAllByRole("listitem")).toHaveLength(1);
    expect(within(t251).getByText(/passed review on/)).toBeTruthy();
    await userEvent.click(more);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(within(t251).getAllByRole("listitem")).toHaveLength(3);
    expect(within(t251).getByText(/asked for review on/)).toBeTruthy();
    await userEvent.click(more);
    expect(within(t251).getAllByRole("listitem")).toHaveLength(1);
  });

  it("has no updates button for a single event", () => {
    view();
    expect(within(group("Compact rows on the agent roster")).queryByRole("button")).toBeNull();
  });

  it("says who did what and at what time", () => {
    view();
    const t256 = group("Compact rows on the agent roster");
    expect(within(t256).getByText("grok-designer")).toBeTruthy();
    expect(within(t256).getByText(/claimed it/)).toBeTruthy();
    expect(within(t256).getByText("12:58")).toBeTruthy();
  });

  it("shows a merge with its SHA", () => {
    view();
    const t248 = group("Attachments on the owner page");
    expect(within(t248).getByText(/merged/)).toBeTruthy();
    expect(within(t248).getByText("5d0e3b8").closest(".commit-id")?.className).toContain("a-sha");
  });

  it("puts the commit inside the sentence of a review that was taken back", () => {
    const payload = { request: "e-5", commit: "9b1e44c2aa", reason: "One more fix first.", parked: false };
    const { container } = view({ events: [ev("review.withdraw", "T7", at(12, 40), payload, "codex-builder")] });
    expect(container.querySelector(".a-line")?.textContent).toBe("codex-builder took the review of 9b1e44c back");
    expect(container.querySelector(".a-snip")?.textContent).toBe("One more fix first.");
  });

  it("shows the date and time before today", () => {
    view();
    expect(within(group("Agents join from the CLI")).getByText("Yesterday 18:40")).toBeTruthy();
  });

  it("falls back to the T-number when the title is not known yet", () => {
    view({ events: [ev("claim", "T999", at(12, 50))] });
    expect(screen.getByRole("link", { name: "T999" })).toBeTruthy();
  });

  it("keeps a group open when newer events arrive on top", async () => {
    const { props, rerender } = view({ events: mockStory().slice(1) });
    await userEvent.click(within(group("Fold long briefs on the task page")).getByRole("button", { name: /3 updates/ }));
    const fresh = ev("verdict", "T251", at(12, 59), { result: "pass", commit: "b2b2b2b2", text: "Again." }, "codex-coordinator");
    rerender(<ActivityTimeline {...props} events={[fresh, ...(props.events ?? [])]} />);
    const t251 = group("Fold long briefs on the task page");
    expect(within(t251).getByRole("button", { name: /4 updates/ }).getAttribute("aria-expanded")).toBe("true");
    expect(within(t251).getAllByRole("listitem")).toHaveLength(4);
  });
});

describe("review round 1", () => {
  it("never marks owner-next from an old ask when the task's facts are missing", async () => {
    const events = [
      ev("decision.answer", "T9", at(10, 0, 12), { decision_id: "D-1", answer: "Yes" }, "claude-lead"),
      ev("decision.ask", "T9", at(10, 0, 11), { decision_id: "D-1", question: "Ship?", options: [], recommendation: "" }, "claude-lead"),
    ];
    view({ events });
    const marks = [...document.querySelectorAll("[data-mark]")].map((node) => node.getAttribute("data-mark"));
    expect(marks).toEqual(["glyph"]);
    await userEvent.click(screen.getByRole("button", { name: "2 updates" }));
    expect(screen.getByText(/asked you/)).toBeTruthy();
  });

  it("names the task link by its T-number when the title is blank", () => {
    view({ events: [withFacts(ev("claim", "T5", at(12, 50)), { id: "T5", title: "  ", state: "building", owner_next: false })] });
    expect(screen.getByRole("link", { name: "T5" })).toBeTruthy();
  });

  it("keeps the header to icon, title, T-number slot and updates button, for Board and T-number-only groups", () => {
    view({
      events: [
        ev("post", null, at(12, 55), { text: "a" }), ev("post", null, at(12, 54), { text: "b" }),
        ev("claim", "T77", at(12, 53)), ev("post", "T77", at(12, 52), { text: "c" }),
      ],
    });
    for (const head of document.querySelectorAll(".a-head")) {
      const kinds = [...head.children].map((child) => ["a-lead", "a-title", "a-id", "a-more"].find((name) => child.classList.contains(name)));
      expect(kinds).toEqual(["a-lead", "a-title", "a-id", "a-more"]);
    }
  });

  it("keeps focus inside a group that grows from an older page", () => {
    const base = [ev("claim", "T1", at(12, 55)), ev("post", "T7", at(12, 50), { text: "a" }), ev("post", "T7", at(12, 45), { text: "b" })];
    const { props, rerender } = view({ events: base });
    const link = screen.getByRole("link", { name: "T7" });
    link.focus();
    rerender(<ActivityTimeline {...props} events={[...base, ev("post", "T7", at(12, 40), { text: "c" })]} />);
    expect(screen.getByRole("button", { name: /3 updates/ })).toBeTruthy();
    expect(link.isConnected).toBe(true);
    expect(document.activeElement).toBe(link);
  });

  it("gives meaningful marks a short label for screen readers, and none for the Board", () => {
    view();
    expect(within(group("Retry the wake hook after sleep")).getByText("Stuck").className).toContain("sr-only");
    expect(within(group("Remember fold state per task")).getByText("Needs you").className).toContain("sr-only");
    expect(within(group("Webhook relay for remote agents")).getByText("Cancelled")).toBeTruthy();
    expect(within(group("Product discussion: shared project memory")).getByText("Discussion")).toBeTruthy();
    const board = screen.getByText("Board", { selector: ".a-title" }).closest("header") as HTMLElement;
    expect(board.querySelector(".sr-only")).toBeNull();
  });
});

describe("room events", () => {
  it("shows events with no task under a Board label, not a task link", () => {
    view();
    const label = screen.getByText("Board", { selector: ".a-title" });
    const board = label.closest("article") as HTMLElement;
    expect(within(board).queryByRole("link")).toBeNull();
    expect(within(board).getByText(/Standup: two reviews open/)).toBeTruthy();
  });
});

describe("marks and slots", () => {
  it("passes ordinary tasks to the leading slot for the five-dot glyph", () => {
    const leading = vi.fn((task: { id: string }) => <span data-testid={`glyph-${task.id}`} />);
    view({ leading });
    expect(screen.getByTestId("glyph-T256")).toBeTruthy();
    expect(screen.getByTestId("glyph-T248")).toBeTruthy();
    expect(screen.queryByTestId("glyph-T232")).toBeNull();
  });

  it("marks discussions, stuck, owner-next and cancelled tasks with their own icon", () => {
    view({ leading: () => <span data-testid="glyph" /> });
    const mark = (title: string) => group(title).querySelector("[data-mark]")?.getAttribute("data-mark");
    expect(mark("Product discussion: shared project memory")).toBe("talk");
    expect(mark("Retry the wake hook after sleep")).toBe("stuck");
    expect(mark("Remember fold state per task")).toBe("owner");
    expect(mark("Webhook relay for remote agents")).toBe("cancelled");
    expect(mark("Compact rows on the agent roster")).toBe("glyph");
  });

  it("marks owner-next from the task's owner_next fact, not from its state", () => {
    const facts = (id: string, state: "blocked_owner" | "building", owner: boolean) =>
      withFacts(ev("claim", id, at(12, 50)), { id, title: id === "T1" ? "Blocked, no open decision" : "Building, open decision", state, owner_next: owner });
    view({ events: [facts("T1", "blocked_owner", false), facts("T2", "building", true)] });
    const mark = (title: string) => group(title).querySelector("[data-mark]")?.getAttribute("data-mark");
    expect(mark("Blocked, no open decision")).toBe("glyph");
    expect(mark("Building, open decision")).toBe("owner");
    expect(within(group("Building, open decision")).getByText("Needs you").className).toContain("sr-only");
  });

  it("puts owner-next before Stuck and Stuck before discussion, as the lane groups do", () => {
    const facts = (id: string, title: string, state: "stale" | "building", owner: boolean, talk = false) =>
      withFacts(ev("claim", id, at(12, 50)), { id, title, state, owner_next: owner, task_group: talk ? "discussion" : null });
    view({ events: [facts("T1", "Stale with a decision", "stale", true), facts("T2", "Stale discussion", "stale", false, true)] });
    const mark = (title: string) => group(title).querySelector("[data-mark]")?.getAttribute("data-mark");
    expect(mark("Stale with a decision")).toBe("owner");
    expect(mark("Stale discussion")).toBe("stuck");
  });

  it("takes a group's title and mark from the newest loaded facts for the task", () => {
    const older = withFacts(ev("decision.ask", "T3", at(9, 0), { question: "Ship?" }, "claude-lead"), { id: "T3", title: "Old title", state: "blocked_owner", owner_next: true });
    const newer = withFacts(ev("claim", "T4", at(12, 50)), { id: "T4", title: "Between", state: "building", owner_next: false });
    const newest = withFacts(ev("decision.answer", "T3", at(12, 55), { answer: "Yes" }, "claude-lead"), { id: "T3", title: "New title", state: "building", owner_next: false });
    view({ events: [newest, newer, older] });
    expect(screen.getAllByRole("link", { name: "New title" })).toHaveLength(2);
    expect(screen.queryByRole("link", { name: "Old title" })).toBeNull();
    expect([...document.querySelectorAll("[data-mark]")].map((node) => node.getAttribute("data-mark"))).toEqual(["glyph", "glyph", "glyph"]);
  });

  it("keeps discussion wording when owner-next or Stuck takes the icon", () => {
    const talk = (id: string, title: string, state: "stale" | "building", owner: boolean) => [
      withFacts(ev("post", id, at(12, 50), { text: "a reply" }), { id, title, state, owner_next: owner, task_group: "discussion" }),
      withFacts(ev("task.create", id, at(12, 40), { text: "the question" }), { id, title, state, owner_next: owner, task_group: "discussion" }),
    ];
    view({ events: [...talk("T1", "Asks you", "building", true), ...talk("T2", "Gone quiet", "stale", false)] });
    for (const title of ["Asks you", "Gone quiet"]) {
      const article = group(title);
      expect(within(article).getByText(/replied/)).toBeTruthy();
    }
    expect(group("Asks you").querySelector("[data-mark]")?.getAttribute("data-mark")).toBe("owner");
    expect(group("Gone quiet").querySelector("[data-mark]")?.getAttribute("data-mark")).toBe("stuck");
  });

  it("says replied in a discussion, as the mock does", () => {
    view();
    expect(within(group("Product discussion: shared project memory")).getByText(/replied/)).toBeTruthy();
  });

  it("renders a snippet as Markdown clamped to two lines: no heading marks, code as code, raw HTML as text", () => {
    view({ events: [ev("post", "T1", at(12, 50), { text: "## Progress\nPushed `a1c94e7` <b>bold</b> see https://example.test/pr/1" })] });
    const snip = document.querySelector(".a-snip") as HTMLElement;
    const markdown = snip.querySelector(".markdown") as HTMLElement;
    expect(markdown.dataset.clamped).toBe("true");
    expect(markdown.style.getPropertyValue("--markdown-clamp")).toBe("2");
    expect(snip.textContent).not.toContain("#");
    expect(snip.textContent).toContain("Progress");
    expect(snip.querySelector("code")?.textContent).toBe("a1c94e7");
    expect(snip.querySelector("b")).toBeNull();
    expect(snip.textContent).toContain("<b>bold</b>");
    const link = within(snip).getByRole("link");
    expect(link.getAttribute("href")).toBe("https://example.test/pr/1");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("shows no snippet for one-line system events", () => {
    view({ events: [ev("claim", "T1", at(12, 50))] });
    expect(document.querySelector(".a-snip")).toBeNull();
  });
});

describe("older pages", () => {
  let observed: { callback: IntersectionObserverCallback; target: Element | null }[] = [];
  beforeEach(() => {
    observed = [];
    class FakeObserver {
      private entry: { callback: IntersectionObserverCallback; target: Element | null };
      constructor(callback: IntersectionObserverCallback) {
        this.entry = { callback, target: null };
        observed.push(this.entry);
      }
      observe(target: Element) { this.entry.target = target; }
      unobserve() {}
      disconnect() { this.entry.target = null; }
      takeRecords() { return []; }
    }
    vi.stubGlobal("IntersectionObserver", FakeObserver);
  });
  afterEach(() => vi.unstubAllGlobals());

  const intersect = (isIntersecting = true) => act(() => {
    for (const entry of observed) {
      if (entry.target === null) continue;
      entry.callback([{ isIntersecting, target: entry.target } as IntersectionObserverEntry], {} as IntersectionObserver);
    }
  });
  const scroll = () => act(() => { fireEvent.scroll(window); });

  it("loads the next page when a scroll brings the end of the list into view", () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder });
    intersect(false);
    scroll();
    expect(onLoadOlder).not.toHaveBeenCalled();
    intersect(true);
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
  });

  it("does not load on its own when the end is already on screen without a scroll", () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder });
    intersect(true);
    expect(onLoadOlder).not.toHaveBeenCalled();
    scroll();
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
  });

  it("never chains requests: one long collapsed run (2,000 events) asks at most once per scroll", () => {
    const onLoadOlder = vi.fn();
    const run = Array.from({ length: 2000 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 1000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    const pages = (n: number) => run.slice(0, 50 * n);
    const { props, rerender } = view({ events: pages(1), onLoadOlder });
    intersect(true);
    for (let n = 2; n <= 40; n += 1) {
      rerender(<ActivityTimeline {...props} events={pages(n)} />);
      intersect(true);
    }
    expect(onLoadOlder).not.toHaveBeenCalled();
    scroll();
    scroll();
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
    rerender(<ActivityTimeline {...props} events={pages(40)} loadingOlder />);
    rerender(<ActivityTimeline {...props} events={pages(40).concat(ev("post", "T5", new Date(NOW - 3_000_000), { text: "x" }))} />);
    intersect(true);
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
    scroll();
    expect(onLoadOlder).toHaveBeenCalledTimes(2);
  });

  it("keeps the revealed rows when a live post joins an opened run", async () => {
    const run = Array.from({ length: 51 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 60_000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    const { props, rerender } = view({ events: run, hasMore: false });
    await userEvent.click(screen.getByRole("button", { name: /51 updates/ }));
    expect(document.querySelector('[data-anchor="run-49"]')).not.toBeNull();
    const live = ev("post", "T5", new Date(NOW - 1000), { text: "live" }, "codex-builder", "run-live");
    rerender(<ActivityTimeline {...props} events={[live, ...run]} />);
    expect(document.querySelector('[data-anchor="run-49"]')).not.toBeNull();
    expect(screen.getByRole("button", { name: "Show 1 more" })).toBeTruthy();
  });

  it("keeps the revealed rows and focus when a refresh drops the oldest revealed event off the end", async () => {
    const run = Array.from({ length: 100 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 60_000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    const { props, rerender } = view({ events: run, hasMore: false });
    await userEvent.click(screen.getByRole("button", { name: /100 updates/ }));
    await userEvent.click(screen.getByRole("button", { name: "Show 50 more" }));
    const row = document.querySelector<HTMLElement>('[data-anchor="run-70"]');
    row?.focus();
    const live = ev("post", "T5", new Date(NOW - 1000), { text: "live" }, "codex-builder", "run-live");
    rerender(<ActivityTimeline {...props} events={[live, ...run.slice(0, 99)]} />);
    const t5 = screen.getByRole("link", { name: "T5" }).closest("article") as HTMLElement;
    expect(within(t5).getAllByRole("listitem")).toHaveLength(100);
    expect(document.querySelector('[data-anchor="run-98"]')).not.toBeNull();
    expect(document.activeElement).toBe(row);
  });

  it("hands focus to the group's disclosure when a refresh removes the focused Show more", async () => {
    const run = Array.from({ length: 100 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 60_000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    const { props, rerender } = view({ events: run, hasMore: false });
    await userEvent.click(screen.getByRole("button", { name: /100 updates/ }));
    const more = screen.getByRole("button", { name: "Show 50 more" });
    more.focus();
    rerender(<ActivityTimeline {...props} events={run.slice(0, 50)} />);
    expect(more.isConnected).toBe(false);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /50 updates/ }));
  });

  it("leaves focus alone when the reader has moved elsewhere before a refresh", async () => {
    const run = Array.from({ length: 100 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 60_000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    const outside = document.createElement("button");
    document.body.append(outside);
    const { props, rerender } = view({ events: run, hasMore: false });
    await userEvent.click(screen.getByRole("button", { name: /100 updates/ }));
    screen.getByRole("button", { name: "Show 50 more" }).focus();
    outside.focus();
    rerender(<ActivityTimeline {...props} events={run.slice(0, 50)} />);
    expect(document.activeElement).toBe(outside);
    outside.remove();
  });

  it("respects a click on nonfocusable text before Show more disappears", async () => {
    const run = Array.from({ length: 100 }, (_, i) =>
      ev("post", "T5", new Date(NOW - i * 1000), {}, "codex-builder", `run-${i}`));
    const { container, props, rerender } = view({ events: run });
    const outside = document.createElement("p");
    outside.textContent = "Board overview";
    container.after(outside);
    try {
      await userEvent.click(screen.getByRole("button", { name: /100 updates/ }));
      const more = screen.getByRole("button", { name: "Show 50 more" });
      more.focus();
      await userEvent.click(outside);
      expect(document.activeElement).toBe(document.body);
      expect(more.isConnected).toBe(true);
      rerender(<ActivityTimeline {...props} events={run.slice(0, 50)} />);
      expect(more.isConnected).toBe(false);
      expect(document.activeElement).toBe(document.body);
    } finally {
      outside.remove();
    }
  });

  it("moves focus to the first newly shown row when the last batch is revealed", async () => {
    const run = Array.from({ length: 51 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 60_000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    view({ events: run, hasMore: false });
    await userEvent.click(screen.getByRole("button", { name: /51 updates/ }));
    screen.getByRole("button", { name: "Show 1 more" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("button", { name: /more/ })).toBeNull();
    expect(document.activeElement).toBe(document.querySelector('[data-anchor="run-50"]'));
  });

  it("opens a long run 50 rows at a time", async () => {
    const run = Array.from({ length: 2000 }, (_, i) =>
      ev("post", "T5", new Date(NOW - 1000 - i * 1000), { text: `step ${i}` }, "codex-builder", `run-${i}`));
    view({ events: run, hasMore: false });
    const t5 = screen.getByRole("link", { name: "T5" }).closest("article") as HTMLElement;
    await userEvent.click(within(t5).getByRole("button", { name: /2000 updates/ }));
    expect(within(t5).getAllByRole("listitem")).toHaveLength(50);
    await userEvent.click(within(t5).getByRole("button", { name: "Show 50 more" }));
    expect(within(t5).getAllByRole("listitem")).toHaveLength(100);
  });

  it("keeps focus on the button while a page loads, then announces how it went", async () => {
    const onLoadOlder = vi.fn();
    const { props, rerender } = view({ onLoadOlder });
    const button = screen.getByRole("button", { name: "Load older activity" });
    button.focus();
    await userEvent.keyboard("{Enter}");
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
    rerender(<ActivityTimeline {...props} loadingOlder />);
    expect(screen.getByRole("button", { name: "Loading older activity…" })).toBe(button);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(button);
    await userEvent.keyboard("{Enter}");
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
    const more = [...(props.events ?? []), ev("claim", "T77", at(9, 0, 8))];
    rerender(<ActivityTimeline {...props} events={more} />);
    expect(screen.getByRole("status").textContent).toBe("Older activity loaded.");
    expect(document.activeElement).toBe(button);
    rerender(<ActivityTimeline {...props} events={more} loadingOlder />);
    rerender(<ActivityTimeline {...props} events={more} olderFailed />);
    expect(screen.getByRole("status").textContent).toBe("Could not load older activity.");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Retry" }));
  });

  it("announces every load and every retry afresh, even when the outcome repeats", () => {
    const { props, rerender } = view();
    const heard: string[] = [];
    const step = (extra: Partial<ActivityTimelineProps>) => {
      rerender(<ActivityTimeline {...props} {...extra} />);
      heard.push(screen.getByRole("status").textContent ?? "");
    };
    for (const outcome of [{}, {}, { olderFailed: true }, { olderFailed: true }]) {
      step({ loadingOlder: true });
      step(outcome);
    }
    // The region changes at the start of every request, so a repeated outcome is a fresh announcement.
    expect(heard).toEqual([
      "Loading older activity.", "Older activity loaded.",
      "Loading older activity.", "Older activity loaded.",
      "Loading older activity.", "Could not load older activity.",
      "Loading older activity.", "Could not load older activity.",
    ]);
  });

  it("sends one request when a click and a scroll ask for the same page", async () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder });
    intersect(true);
    await userEvent.click(screen.getByRole("button", { name: "Load older activity" }));
    scroll();
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
  });

  it("lets Retry ask again for the same page after each failure", async () => {
    const onLoadOlder = vi.fn();
    const { props, rerender } = view({ onLoadOlder, olderFailed: true });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
    rerender(<ActivityTimeline {...props} olderFailed={false} loadingOlder />);
    rerender(<ActivityTimeline {...props} olderFailed />);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onLoadOlder).toHaveBeenCalledTimes(2);
  });

  it("moves focus to the end note when the last page removes the button", async () => {
    const { props, rerender } = view();
    const button = screen.getByRole("button", { name: "Load older activity" });
    button.focus();
    rerender(<ActivityTimeline {...props} loadingOlder />);
    rerender(<ActivityTimeline {...props} hasMore={false} />);
    expect(document.activeElement).toBe(screen.getByText("No older activity."));
  });

  it("does not ask again while a page is loading or when there is none", () => {
    const onLoadOlder = vi.fn();
    const { props, rerender } = view({ onLoadOlder, loadingOlder: true });
    intersect();
    expect(onLoadOlder).not.toHaveBeenCalled();
    expect(screen.getByText("Loading older activity…")).toBeTruthy();
    rerender(<ActivityTimeline {...props} loadingOlder={false} hasMore={false} />);
    intersect();
    expect(onLoadOlder).not.toHaveBeenCalled();
    expect(screen.getByText("No older activity.")).toBeTruthy();
  });

  it("says where the feed stops when the page cap is reached, and asks for nothing more", () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder, hasMore: false, capped: true });
    scroll();
    intersect();
    expect(onLoadOlder).not.toHaveBeenCalled();
    expect(screen.getByText(`Showing the newest ${mockStory().length} events.`)).toBeTruthy();
    expect(screen.queryByText("No older activity.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Load older activity" })).toBeNull();
  });

  it("offers a button too, for keyboards and when scrolling cannot reach the end", async () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder });
    await userEvent.click(screen.getByRole("button", { name: "Load older activity" }));
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
  });

  it("says when an older page failed and retries on request, not on scroll", async () => {
    const onLoadOlder = vi.fn();
    view({ onLoadOlder, olderFailed: true });
    scroll();
    intersect();
    expect(onLoadOlder).not.toHaveBeenCalled();
    expect(screen.getByText("Older activity did not load.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onLoadOlder).toHaveBeenCalledTimes(1);
  });
});

describe("states", () => {
  it("shows skeleton rows while the first page loads", () => {
    view({ events: null });
    const region = screen.getByRole("region", { name: "Activity" });
    expect(region.getAttribute("aria-busy")).toBe("true");
    expect(region.querySelectorAll(".a-skel").length).toBeGreaterThan(0);
  });

  it("says so in one line when nothing has happened", () => {
    view({ events: [], hasMore: false });
    expect(screen.getByText("No activity yet.")).toBeTruthy();
    expect(screen.queryByText("No older activity.")).toBeNull();
  });
});

describe("scroll position", () => {
  const ROW = 40;
  let scroller: HTMLElement;
  let top = 0;

  function mount(events: PublicEvent[]) {
    const props: ActivityTimelineProps = { events, now: NOW, hasMore: false, onLoadOlder: () => undefined };
    const result = render(
      <div data-testid="scroller" className="scroll-box">
        <ActivityTimeline {...props} />
      </div>,
    );
    scroller = screen.getByTestId("scroller");
    Object.defineProperty(scroller, "scrollTop", { configurable: true, get: () => top, set: (value: number) => { top = value; } });
    return { props, ...result };
  }

  beforeEach(() => {
    top = 0;
    vi.spyOn(window, "getComputedStyle").mockImplementation(
      (element: Element) => ({ overflowY: element.classList.contains("scroll-box") ? "auto" : "visible" }) as CSSStyleDeclaration,
    );
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === "scroller") return { top: 0, bottom: 600, height: 600 } as DOMRect;
      const rows = [...document.querySelectorAll("[data-anchor]")];
      // A group sits where its first visible row sits.
      const target = this.dataset.anchorGroup === undefined ? this : this.querySelector("[data-anchor]");
      const index = rows.indexOf(target as Element);
      const y = index * ROW - top;
      return { top: y, bottom: y + ROW, height: ROW } as DOMRect;
    });
  });

  const tasks = (n: number, hour: number) =>
    Array.from({ length: n }, (_, i) => ev("claim", `T${hour * 100 + i}`, at(hour, 50 - i)));

  it("keeps the row you were reading in place when new events arrive on top", () => {
    const older = tasks(10, 12);
    const { props, rerender } = mount(older);
    top = 5 * ROW;
    fireEvent.scroll(scroller);
    const fresh = [ev("claim", "T901", at(12, 59)), ev("claim", "T902", at(12, 58)), ev("claim", "T903", at(12, 57))];
    rerender(
      <div data-testid="scroller" className="scroll-box">
        <ActivityTimeline {...props} events={[...fresh, ...older]} />
      </div>,
    );
    expect(top).toBe(8 * ROW);
  });

  it("lets new events show when you are at the top", () => {
    const older = tasks(10, 12);
    const { props, rerender } = mount(older);
    fireEvent.scroll(scroller);
    rerender(
      <div data-testid="scroller" className="scroll-box">
        <ActivityTimeline {...props} events={[ev("claim", "T901", at(12, 59)), ...older]} />
      </div>,
    );
    expect(top).toBe(0);
  });

  it("falls back to the row's group when a refresh folds the row away", () => {
    const run = [ev("post", "T1", at(12, 50), { text: "a" }), ev("post", "T1", at(12, 49), { text: "b" })];
    const rest = tasks(9, 12).map((event, i) => ({ ...event, created_at: at(12, 40 - i).toISOString() }) as PublicEvent);
    const older = [...run, ...rest];
    const { props, rerender } = mount(older);
    top = 20;
    const fresh = [ev("claim", "T2", at(12, 59)), ev("post", "T1", at(12, 58), { text: "new" })];
    rerender(
      <div data-testid="scroller" className="scroll-box">
        <ActivityTimeline {...props} events={[...fresh, ...older]} />
      </div>,
    );
    expect(top).toBe(20 + ROW);
  });

  it("does not move when older pages are added below", () => {
    const newer = tasks(10, 12);
    const { props, rerender } = mount(newer);
    top = 3 * ROW;
    fireEvent.scroll(scroller);
    rerender(
      <div data-testid="scroller" className="scroll-box">
        <ActivityTimeline {...props} events={[...newer, ...tasks(5, 11)]} />
      </div>,
    );
    expect(top).toBe(3 * ROW);
  });
});

it("shows tinted mention chips inside the two-line Activity preview", () => {
  view({ events: [ev("post", "T1", at(12, 50), { text: "@codex-builder and @owner can see the result." }, "claude-reviewer")] });
  const snippet = document.querySelector(".a-snip .markdown");
  expect([...snippet?.querySelectorAll(".feed-mention") ?? []].map((chip) => chip.textContent)).toEqual(["@codex-builder", "@owner"]);
  expect(snippet?.getAttribute("data-clamped")).toBe("true");
  expect(snippet?.querySelector(".feed-mention-owner")?.textContent).toBe("@owner");
});
