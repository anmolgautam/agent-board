// @vitest-environment happy-dom
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PublicEvent, TaskDetail } from "./api-types";
import fixture from "./fixture/t71.json";
import { eventsFromApi } from "./from-api";
import { createFixtureSource } from "./source";
import { buildChapters } from "./chapters";
import { chapterMembers, randomEvents, referenceRows, seeded } from "./random-events";
import { buildStory } from "./story-model";
import { BodyRenderer } from "./body";
import { TaskStoryView as TaskView } from "./task-view";
import { DecisionCard } from "./decision-card";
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

it("shows the title, who builds it for whom, and what happens next", async () => {
  await open();
  const head = screen.getByRole("banner");
  expect(head.textContent).toContain("codex-a for observer");
  expect(screen.getByRole("note", { name: "What happens next" }).textContent).toBe("Review passed at 410715b. Ready to merge · observer");
  expect(screen.queryByText("High risk")).toBeNull();
});

it("tells the story in five beats, filled to the state's beat, each linked to its first milestone", async () => {
  await open();
  const line = screen.getByRole("list", { name: "Story" });
  const beats = within(line).getAllByRole("listitem");
  expect(beats.map((item) => item.textContent)).toEqual(["Brief23:11", "Claim23:11", "Build1 fix round", "ReviewPassed", "Mergeobserver"]);
  expect(beats[3].getAttribute("aria-current")).toBe("step");
  expect(within(line).getByRole("link", { name: /^Build/ }).getAttribute("href")).toBe("/tasks/T71#m-qa");
  expect(within(line).queryByRole("link", { name: /^Merge/ })).toBeNull();
});

it("shows no decision card when no owner decision is open, even when the server names the owner next", async () => {
  await open({ detail: { ...snapshot.detail, next_to_act: "owner" } });
  expect(screen.queryByRole("region", { name: "Your decision" })).toBeNull();
  const next = screen.getByRole("note", { name: "What happens next" });
  // A passed review alone never asks the owner to merge: the line hands off to the lead.
  expect(next.textContent).toBe("Review passed at 410715b. Ready to merge · observer");
  expect(document.body.textContent).not.toMatch(/your merge/i);
});

it("shows the one decision card for an open owner decision and reads You on the current beat", async () => {
  const ask: BoardEvent = { id: "e-2150", type: "ask", at: "2026-12-04T00:30:00Z", author: "observer", ref: "D-12", toOwner: true, text: "Ship the fold behind a setting?" };
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "Ship the fold behind a setting?", recommendation: "" };
  await open({ events: [...snapshot.events, ask], detail: { ...snapshot.detail, state: "blocked_owner", next_to_act: "observer", open_decisions: [decision] } });
  const card = screen.getByRole("region", { name: "Your decision" });
  expect(card.textContent).toContain("observer asked");
  expect(within(card).getByRole("button", { name: "Copy answer for observer" })).toBeTruthy();
  expect(within(card).getByText("Details")).toBeTruthy();
  const current = screen.getByRole("list", { name: "Story" }).querySelector("[aria-current='step']");
  expect(current?.textContent).toContain("Merge");
  expect(current?.textContent).toContain("Your decision");
  // The card says it; the byline does not repeat it.
  expect(screen.queryByRole("note", { name: "What happens next" })).toBeNull();
  expect(screen.getByRole("banner").textContent).not.toMatch(/Next: your/);
  expect(document.querySelector(".task-chapter:last-child")?.getAttribute("data-owner")).toBe("true");
});

it("shows a decision that arrives live", async () => {
  const source = await open();
  expect(screen.queryByRole("region", { name: "Your decision" })).toBeNull();
  const decision = { decision_id: "D-13", event_id: "e-9999", options: [], question: "Keep it?", recommendation: "" };
  act(() => source.push("T71", { detail: { ...snapshot.detail, state: "blocked_owner", open_decisions: [decision] } }));
  expect(screen.getByRole("region", { name: "Your decision" }).textContent).toContain("Keep it?");
});

it("shows the decision card only when the server says the owner is next", async () => {
  const ask: BoardEvent = { id: "e-2150", type: "ask", at: "2026-12-04T00:30:00Z", author: "observer", ref: "D-12", toOwner: true, text: "Ship it?" };
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "Ship it?", recommendation: "" };
  const blocked = { ...snapshot.detail, state: "blocked_owner" as const, open_decisions: [decision] };
  await open({ events: [...snapshot.events, ask], detail: { ...blocked, owner_next: false } });
  expect(screen.queryByRole("region", { name: "Your decision" })).toBeNull();
  expect(document.querySelector(".task-chapter[data-owner='true']")).toBeNull();
  cleanup();
  await open({ events: [...snapshot.events, ask], detail: { ...blocked, owner_next: true } });
  expect(screen.getByRole("region", { name: "Your decision" })).toBeTruthy();
});

it("tells a discussion without the five-beat story line", async () => {
  await open({ detail: { ...snapshot.detail, state: "building", task_group: "discussion" } });
  expect(screen.queryByRole("list", { name: "Story" })).toBeNull();
  expect(within(screen.getByRole("banner")).getByText("Discussion")).toBeTruthy();
  cleanup();
  await open({ detail: { ...snapshot.detail, state: "building", task_group: "web" } });
  expect(screen.getByRole("list", { name: "Story" })).toBeTruthy();
});

it("nests the answer inside its question card", async () => {
  await open();
  const card = screen.getByRole("article", { name: "Question Q-140" });
  expect(within(card).getByText(/May I add one narrow read-only helper/)).toBeTruthy();
  expect(within(card).getByText(/never call bind_helper/)).toBeTruthy();
  expect(within(card).getByText("answered")).toBeTruthy();
});

it("shows a reply whose parent is folded on its own, under the parent's context line", async () => {
  const user = userEvent.setup();
  const post = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({ id: `e-${n}`, type: "post", at: `2026-12-04T00:0${n}:00Z`, author: "codex-a", text: `Post ${n}`, ...extra });
  const events: BoardEvent[] = [
    { id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: "Brief." },
    { id: "e-2", type: "claim", at: "2026-12-04T00:02:00Z", author: "codex-a", text: "Claimed the task." },
    post(3, { text: "Which fixture do I extend?" }), post(4), post(5), post(6), post(7, { author: "observer", cause: "e-3", text: "The shared one." }),
  ];
  await open({ events, detail: { ...snapshot.detail, state: "building" } });
  const reply = document.querySelector("[data-event=e-7]")?.closest(".task-lone") as HTMLElement;
  expect(reply.querySelector(".task-context")?.textContent).toBe("Reply to codex-aWhich fixture do I extend?");
  expect(reply.querySelector("[data-event=e-7] .markdown")?.textContent).toBe("The shared one.");
  await user.click(screen.getByText("3 earlier events"));
  expect(document.querySelectorAll("[data-event=e-7]")).toHaveLength(1);
  expect(document.querySelector("[data-event=e-3]")?.textContent).not.toContain("The shared one.");
});

it("gives consecutive replies to one folded parent a single context line", async () => {
  const post = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({ id: `e-${n}`, type: "post", at: `2026-12-04T01:${String(n).padStart(2, "0")}:00Z`, author: "codex-a", text: `Post ${n}`, ...extra });
  const brief: BoardEvent = { id: "e-1", type: "created", at: "2026-12-04T01:00:00Z", author: "observer", text: "Brief." };
  await open({ events: [brief, ...[2, 3, 4, 5, 6, 7].map((n) => post(n, { cause: "e-1" }))], detail: { ...snapshot.detail, state: "ready" } });
  const chapter = document.querySelector("section[aria-label='Brief']") as HTMLElement;
  const inView = () => [...chapter.querySelectorAll(".task-context")].filter((line) => line.closest("details.task-earlier") === null);
  expect(inView()).toHaveLength(1);
  expect(chapter.querySelectorAll(".task-lone")).toHaveLength(3);
  await userEvent.setup().click(within(chapter).getByText("3 earlier events"));
  expect(chapter.querySelectorAll("details.task-earlier .task-context")).toHaveLength(1);
  cleanup();
  // A row between two replies to one parent starts a new context line.
  const claim: BoardEvent = { id: "e-2", type: "claim", at: "2026-12-04T01:02:00Z", author: "codex-a", text: "Claimed the task." };
  const split = [brief, claim, post(3), post(4), post(5), post(6), post(7, { cause: "e-3" }), post(8), post(9, { cause: "e-3" })];
  await open({ events: split, detail: { ...snapshot.detail, state: "building" } });
  const claimed = document.querySelector("section[aria-label='Claim']") as HTMLElement;
  expect([...claimed.querySelectorAll(".task-context")].filter((line) => line.closest("details") === null)).toHaveLength(2);
});

it("links each finding to its fix round and its verdict", async () => {
  const user = userEvent.setup();
  await open();
  await user.click(screen.getByText("3 earlier events"));
  const card = screen.getByRole("article", { name: "Findings from security-claude-1" });
  expect(within(card).getByRole("link", { name: /Fix round 1/ }).getAttribute("href")).toBe("/tasks/T71#m-fix");
  expect(within(card).getByRole("link", { name: /Passed on 410715b/ }).getAttribute("href")).toBe("/tasks/T71#m-verdict");
});

it("tells the thread in chapters that follow the beats, in time order", async () => {
  await open();
  const chapters = [...document.querySelectorAll("section.task-chapter")].map((item) => item.getAttribute("aria-label"));
  expect(chapters).toEqual(["Brief", "Claim", "Build", "Review", "Build", "Review", "Merge"]);
  expect(screen.getByRole("link", { name: "Link to Brief" }).getAttribute("href")).toBe("/tasks/T71#m-brief");
  expect(document.getElementById("m-claim")?.tagName).toBe("SECTION");
  expect(document.getElementById("m-fix")?.tagName).toBe("H4");
  expect(document.querySelector("section[aria-label='Brief']")?.getAttribute("data-dim")).toBe("true");
});

it("folds older events of a chapter into N earlier events, mounted only once opened", async () => {
  const user = userEvent.setup();
  await open();
  const fold = screen.getByText("3 earlier events").closest("details") as HTMLDetailsElement;
  expect(fold.open).toBe(false);
  expect(within(fold).queryByRole("article")).toBeNull();
  await user.click(screen.getByText("3 earlier events"));
  expect(fold.open).toBe(true);
  expect(within(fold).getByRole("article", { name: "Findings from security-claude-1" })).toBeTruthy();
});

it("opens the fold that holds a deep-linked milestone", async () => {
  const events: BoardEvent[] = [
    { id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: "Brief." },
    { id: "e-2", type: "claim", at: "2026-12-04T00:02:00Z", author: "codex-a", text: "Claimed the task." },
    { id: "e-3", type: "ask", at: "2026-12-04T00:03:00Z", author: "codex-a", ref: "Q-1", text: "Which file?" },
    { id: "e-4", type: "review_verdict", at: "2026-12-04T00:05:00Z", author: "rev", verdict: "findings", sha: "aaaaaaa", text: "P1." },
    ...[6, 7, 8].map((n): BoardEvent => ({ id: `e-${n}`, type: "post", at: `2026-12-04T00:0${n}:00Z`, author: "codex-a", text: `Post ${n}` })),
  ];
  await open({ events, detail: { ...snapshot.detail, state: "fixing" } }, "m-qa");
  const target = document.getElementById("m-qa") as HTMLElement;
  expect((target.closest("details") as HTMLDetailsElement).open).toBe(true);
  await waitFor(() => expect(document.activeElement).toBe(target));
});

it("shows board-generated events as one line and keeps agent-written text as a message", async () => {
  const events = eventsFromApi([
    { board: "web", task_id: "T71", id: "e-1", created_at: "2026-12-06T00:01:00Z", type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } },
    { board: "web", task_id: "T71", id: "e-2", created_at: "2026-12-06T00:02:00Z", type: "claim", author: "builder", cause_id: null, payload: {} },
    { board: "web", task_id: "T71", id: "e-3", created_at: "2026-12-06T00:03:00Z", type: "review.request", author: "builder", cause_id: null, payload: { commit: "d73092f9" } },
    { board: "web", task_id: "T71", id: "e-4", created_at: "2026-12-06T00:04:00Z", type: "review.withdraw", author: "builder", cause_id: "e-3", payload: { request: "e-3", commit: "d73092f9", reason: "One more fix first.", parked: false } },
  ] as PublicEvent[]);
  await open({ events, detail: { ...snapshot.detail, state: "building" } });
  expect(document.querySelector("[data-event=e-2]")?.textContent).toBe("BUbuilder claimed it00:02");
  expect(document.querySelector("[data-event=e-3]")?.textContent).toBe("BUbuilder asked for review on d73092f00:03");
  expect(document.querySelector("[data-event=e-3]")?.classList.contains("task-sys")).toBe(true);
  expect(document.querySelector("[data-event=e-4]")?.textContent).toBe("BUbuilder took the review of d73092f back: One more fix first.00:04");
  expect(document.querySelector("[data-event=e-1] .task-body")?.textContent).toBe("Brief.");
});

it("folds a long brief after eight lines and opens it from the m-brief deep link", async () => {
  const user = userEvent.setup();
  const brief = Array.from({ length: 14 }, (_, i) => `Line ${i + 1}`).join("\n");
  const events: BoardEvent[] = [{ id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: brief }];
  await open({ events, detail: { ...snapshot.detail, state: "ready" } });
  const toggle = screen.getByRole("button", { name: /Show full brief/ });
  expect(toggle.textContent).toBe("Show full brief14 lines");
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(document.getElementById(toggle.getAttribute("aria-controls") ?? "")?.getAttribute("data-open")).toBe("false");
  await user.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  cleanup();
  await open({ events, detail: { ...snapshot.detail, state: "ready" } }, "m-brief");
  expect(screen.getByRole("button", { name: /Fold brief/ }).getAttribute("aria-expanded")).toBe("true");
});

it("names the open brief's toggle Fold brief and keeps its line count, as the mock does", async () => {
  const brief = Array.from({ length: 14 }, (_, i) => `Line ${i + 1}`).join("\n");
  await open({ events: [{ id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: brief }], detail: { ...snapshot.detail, state: "ready" } });
  await userEvent.setup().click(screen.getByRole("button", { name: /Show full brief/ }));
  expect(screen.getByRole("button", { name: /Fold brief/ }).textContent).toBe("Fold brief14 lines");
});

describe("the brief folds by the lines it renders to", () => {
  const paragraph = `${"A long brief paragraph that wraps on a narrow screen. ".repeat(11)}See T95.`;
  const events: BoardEvent[] = [{ id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: paragraph }];
  afterEach(() => vi.restoreAllMocks());

  it("folds a paragraph that wraps past eight lines at the reading width, and counts those lines", async () => {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.classList.contains("task-fold") ? 20 * 24 : 0;
    });
    const real = window.getComputedStyle;
    vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) => {
      const style = real(element, pseudo);
      return (element as HTMLElement).classList.contains("task-fold") ? ({ ...style, lineHeight: "24px" } as CSSStyleDeclaration) : style;
    });
    await open({ events, detail: { ...snapshot.detail, state: "ready" } });
    expect(screen.getByRole("button", { name: /Show full brief/ }).textContent).toBe("Show full brief20 lines");
  });

  it("does not fold a paragraph that fits in eight lines at the reading width", async () => {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.classList.contains("task-fold") ? 6 * 24 : 0;
    });
    const real = window.getComputedStyle;
    vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) => {
      const style = real(element, pseudo);
      return (element as HTMLElement).classList.contains("task-fold") ? ({ ...style, lineHeight: "24px" } as CSSStyleDeclaration) : style;
    });
    const long = [{ ...events[0], text: "word ".repeat(200) }];
    await open({ events: long, detail: { ...snapshot.detail, state: "ready" } });
    expect(screen.queryByRole("button", { name: /Show full brief/ })).toBeNull();
  });

  /**
   * Lays the brief out: the body is `lines` lines of 24px, the collapsed box shows eight of them, and
   * elements matching `below` sit under the clip. Everything else sits on the first line.
   */
  function layout(lines: number, below: string[] = []) {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.classList.contains("task-fold") ? lines * 24 : 0;
    });
    const styleFor = window.getComputedStyle;
    vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) =>
      element.classList.contains("task-fold") ? { lineHeight: "24px", fontSize: "15px" } as CSSStyleDeclaration : styleFor(element, pseudo));
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      if (this.classList.contains("task-fold")) return new DOMRect(0, 0, 600, this.getAttribute("data-open") === "false" ? 8 * 24 : lines * 24);
      if (below.some((selector) => this.matches(selector))) return new DOMRect(0, 10 * 24, 100, 24);
      return new DOMRect(0, 0, 100, 24);
    });
    // The older measured preview mapped text ranges; give it the same layout.
    vi.spyOn(Range.prototype, "getBoundingClientRect").mockImplementation(function (this: Range) {
      const element = this.endContainer.parentElement;
      return new DOMRect(0, element && below.some((selector) => element.closest(selector)) ? 10 * 24 : 0, 15, 24);
    });
  }

  const links = (root: ParentNode) =>
    [...root.querySelectorAll<HTMLAnchorElement>("a[href]")].map((link) => `${link.textContent?.replace(/\u00a0↗$/, "")} -> ${link.getAttribute("href")}`);

  /**
   * Lays out `count` one-line paragraphs 24px tall with 8px between them. As in Chromium, text after
   * a clamp that falls inside the body has no line boxes, so the full count exists only unclamped.
   */
  function paragraphs(count: number) {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.classList.contains("task-fold") ? count * 24 + (count - 1) * 8 : 0;
    });
    const styleFor = window.getComputedStyle;
    vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) =>
      element.classList.contains("task-fold") ? { lineHeight: "24px", fontSize: "15px" } as CSSStyleDeclaration : styleFor(element, pseudo));
    vi.spyOn(Range.prototype, "getClientRects").mockImplementation(function (this: Range) {
      const block = this.startContainer.parentElement?.closest("p");
      const box = block?.closest(".task-fold");
      if (!block || !box) return [] as unknown as DOMRectList;
      const index = [...box.querySelectorAll("p")].indexOf(block);
      const clamped = box.getAttribute("data-open") === "false" && !box.hasAttribute("data-measure");
      if (clamped && index >= 8) return [] as unknown as DOMRectList;
      return [new DOMRect(0, index * 32, 80, 24)] as unknown as DOMRectList;
    });
  }
  const blocks = (count: number) => Array.from({ length: count }, (_, i) => `Paragraph ${i + 1}.`).join("\n\n");

  it("counts rendered lines, not the space between paragraphs", async () => {
    for (const [count, label] of [[7, null], [8, null], [9, "9 lines"], [12, "12 lines"]] as const) {
      paragraphs(count);
      await open({ events: [{ ...events[0], text: blocks(count) }], detail: { ...snapshot.detail, state: "ready" } });
      const toggle = screen.queryByRole("button", { name: /Show full brief/ });
      expect(toggle?.textContent ?? null, `${count} paragraphs`).toBe(label === null ? null : `Show full brief${label}`);
      cleanup();
      vi.restoreAllMocks();
    }
  });

  it("keeps every link's label and destination when the brief collapses", async () => {
    const filler = Array.from({ length: 10 }, (_, i) => `Line ${i + 2}.`);
    const cases = [
      // A reference link whose label looks like an address, defined below the fold.
      ["[https://label.test release notes][notes] first.", ...filler, "", "[notes]: https://docs.test/handbook"].join("\n"),
      // A reference link with a plain label.
      ["See [build notes][notes] first.", ...filler, "", "[notes]: https://docs.test/build"].join("\n"),
      // An address with an encoded colon, cut inside its path by the estimate.
      [...Array(7).fill("Line."), `https&#58;//docs.test/${"a".repeat(200)}`, "More."].join("\n"),
    ];
    for (const text of cases) {
      await open({ events: [{ ...events[0], text }], detail: { ...snapshot.detail, state: "ready" } });
      const brief = document.querySelector("[data-event=e-1] .task-body") as HTMLElement;
      expect(screen.getByRole("button", { name: /Show full brief/ }).getAttribute("aria-expanded"), text).toBe("false");
      const collapsed = links(brief);
      await userEvent.setup().click(screen.getByRole("button", { name: /Show full brief/ }));
      const expanded = links(brief);
      expect(expanded.length, text).toBeGreaterThan(0);
      expect(collapsed.filter((link) => !expanded.includes(link)), text).toEqual([]);
      expect(brief.textContent, text).not.toMatch(/\[[^\]]*\]\[notes\]|\[…/);
      cleanup();
    }
  });

  it("takes links below the eighth line out of the tab order and the accessibility tree, decoded text or not", async () => {
    const user = userEvent.setup();
    const text = `R&amp;D [early](https://docs.test/early) ${"界".repeat(190)}\n\n${["More.", "More.", "More."].join("\n")} [late](https://docs.test/late)`;
    layout(11, ["a[href$='/late']"]);
    await open({ events: [{ ...events[0], text }], detail: { ...snapshot.detail, state: "ready" } });
    expect(screen.getByRole("button", { name: /Show full brief/ }).textContent).toBe("Show full brief11 lines");
    const brief = document.querySelector("[data-event=e-1] .task-body") as HTMLElement;
    expect(within(brief).getByRole("link", { name: "early" }).closest("[inert]")).toBeNull();
    expect(within(brief).queryByRole("link", { name: "late" })).toBeNull();
    expect(brief.querySelector("a[href$='/late']")?.closest("[inert]")).not.toBeNull();
    await user.click(screen.getByRole("button", { name: /Show full brief/ }));
    expect(within(brief).getByRole("link", { name: "late" }).closest("[inert]")).toBeNull();
  });

  it("keeps a code block that opens the brief in its block when collapsed", async () => {
    const text = ["```sh", ...Array.from({ length: 12 }, (_, i) => `echo line ${i + 1}`), "```", "Then run it."].join("\n");
    await open({ events: [{ ...events[0], text }], detail: { ...snapshot.detail, state: "ready" } });
    expect(screen.getByRole("button", { name: /Show full brief/ }).getAttribute("aria-expanded")).toBe("false");
    const code = document.querySelector("[data-event=e-1] .task-body pre code");
    expect(code?.textContent).toContain("echo line 1");
  });

  it("collapses a brief with a very long address quickly", async () => {
    const text = `[x](https://docs.test/${"a".repeat(32 * 1024)}) ${"word ".repeat(400)}`;
    layout(20);
    const started = performance.now();
    await open({ events: [{ ...events[0], text }], detail: { ...snapshot.detail, state: "ready" } });
    expect(screen.getByRole("button", { name: /Show full brief/ })).toBeTruthy();
    expect(performance.now() - started).toBeLessThan(400);
  });

  it("keeps the clipped part of a collapsed brief out of the tab order until it is shown", async () => {
    const user = userEvent.setup();
    const brief = [...Array.from({ length: 11 }, (_, i) => `Line ${i + 1}`), "Follow-up in https://a.test/95."].join("\n");
    layout(12, ["a[href='https://a.test/95']"]);
    await open({ events: [{ ...events[0], text: brief }], detail: { ...snapshot.detail, state: "ready" } });
    const late = document.querySelector("a[href='https://a.test/95']") as HTMLElement;
    expect(late.closest("[inert]")).not.toBeNull();
    await user.click(screen.getByRole("button", { name: /Show full brief/ }));
    expect(late.closest("[inert]")).toBeNull();
  });

  it("takes every link out of reach when the collapsed brief has no layout to measure", async () => {
    const brief = ["See https://a.test/95 first.", ...Array.from({ length: 12 }, (_, i) => `Line ${i + 2}`)].join("\n");
    await open({ events: [{ ...events[0], text: brief }], detail: { ...snapshot.detail, state: "ready" } });
    expect(document.querySelector("a[href='https://a.test/95']")?.closest("[inert]")).not.toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: /Show full brief/ }));
    expect(screen.getByRole("link", { name: "https://a.test/95" }).closest("[inert]")).toBeNull();
  });
});

it("keeps a link below the decision question's three lines out of reach in the card", async () => {
  const question = "Line one\nLine two\nLine three\n[Details](https://docs.test/d)";
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question, recommendation: "" };
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.classList.contains("task-dec-q")) return new DOMRect(0, 0, 600, 3 * 24);
    if (this.matches("a[href$='/d']")) return new DOMRect(0, 3 * 24, 60, 24);
    return new DOMRect(0, 0, 60, 24);
  });
  await open({ detail: { ...snapshot.detail, state: "blocked_owner", open_decisions: [decision], owner_next: true } });
  const card = screen.getByRole("region", { name: "Your decision" });
  expect(within(card).queryByRole("link", { name: "Details" })).toBeNull();
  expect(card.querySelector("a[href$='/d']")?.closest("[inert]")).not.toBeNull();
  vi.restoreAllMocks();
});

it("lists only served facts in the properties rail", async () => {
  const withFile: BoardEvent = {
    id: "e-2160", type: "post", at: "2026-12-04T00:40:00Z", author: "codex-a", text: "Notes.",
    attachments: [{ id: "a-7", filename: "fold-notes.md", media_type: "text/markdown", byte_size: 2100, availability: "available" } as never],
  };
  await open({ events: [...snapshot.events, withFile] });
  const rail = screen.getByRole("complementary", { name: "Properties" });
  expect(within(rail).getByLabelText("Lead: observer")).toBeTruthy();
  expect(within(rail).getByLabelText("Builder: codex-a")).toBeTruthy();
  expect(within(rail).getByLabelText("Reviewer: reviewer-claude-1")).toBeTruthy();
  expect(within(rail).getByRole("region", { name: "Review" }).textContent).toContain("410715bpassed");
  expect(within(rail).getByRole("region", { name: "Pull request" }).textContent).toContain("54bddf8");
  expect(within(rail).getByRole("link", { name: "fold-notes.md" }).getAttribute("href")).toBe("/tasks/T71#m-pr");
  expect(rail.textContent).not.toMatch(/branch|\+\d+ −\d+/i);
});

describe("a long history stays cheap and steady", () => {
  const post = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({ id: `e-${n}`, type: "post", at: `2026-12-04T00:0${n}:00Z`, author: "codex-a", text: `Post ${n}`, ...extra });
  const wide = { id: "a-9", filename: "wide.png", media_type: "image/png", byte_size: 600 * 1024, availability: "available" } as never;
  const notes = { id: "a-7", filename: "notes.md", media_type: "text/markdown", byte_size: 2100, availability: "available" } as never;
  const base: BoardEvent[] = [
    { id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: "Brief." },
    { id: "e-2", type: "claim", at: "2026-12-04T00:02:00Z", author: "codex-a", text: "Claimed the task." },
  ];

  it("re-renders no message body on the clock tick", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const calls = vi.fn((text: string) => <p>{text}</p>);
      render(
        <BodyRenderer.Provider value={calls}>
          <TaskView source={createFixtureSource(snapshot)} taskId="T71" anchor={null} timeZone="UTC" />
        </BodyRenderer.Provider>,
      );
      await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
      const before = calls.mock.calls.length;
      act(() => {
        vi.advanceTimersByTime(15_000);
      });
      expect(calls.mock.calls.length).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps an open image preview open when a live post moves the window of recent events", async () => {
    const source = await open({ events: [...base, post(3), post(4, { attachments: [wide] }), post(5)], detail: { ...snapshot.detail, state: "building" } });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Open image wide.png" }));
    const dialog = screen.getByRole("dialog", { name: "wide.png" });
    act(() => source.push("T71", { events: [post(6)] }));
    expect(screen.getByRole("dialog", { name: "wide.png" })).toBe(dialog);
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("keeps the reply preview and restores focus to its replacement trigger when the parent folds", async () => {
    const source = await open({ events: [...base, post(3), post(4, { cause: "e-3", attachments: [wide] }), post(5)] });
    const user = userEvent.setup();
    const trigger = screen.getByRole("button", { name: "Open image wide.png" });
    expect(trigger.closest(".task-replies")).not.toBeNull();
    await user.click(trigger);
    const dialog = screen.getByRole("dialog");
    act(() => source.push("T71", { events: [post(6)] }));
    expect(screen.queryByRole("dialog")).toBe(dialog);
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    const replacement = screen.getByRole("button", { name: "Open image wide.png" });
    expect(replacement.closest(".task-lone")).not.toBeNull();
    expect(document.activeElement).toBe(replacement);
  });

  it("keeps an open preview open on the first fold, in an ordinary and in a wrapped milestone", async () => {
    const user = userEvent.setup();
    const source = await open({ events: [...base, post(3, { attachments: [wide] }), post(4)], detail: { ...snapshot.detail, state: "building" } });
    await user.click(screen.getByRole("button", { name: "Open image wide.png" }));
    const dialog = screen.getByRole("dialog", { name: "wide.png" });
    act(() => source.push("T71", { events: [post(5)] }));
    expect(screen.getByText("1 earlier event")).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "wide.png" })).toBe(dialog);
    expect(dialog.contains(document.activeElement)).toBe(true);
    cleanup();
    const finding: BoardEvent = { id: "e-3", type: "review_verdict", at: "2026-12-04T00:03:00Z", author: "rev", verdict: "findings", sha: "aaaaaaa", text: "P1." };
    const wrapped = await open({ events: [...base, finding, post(4, { attachments: [wide] }), post(5)], detail: { ...snapshot.detail, state: "fixing" } });
    await user.click(screen.getByRole("button", { name: "Open image wide.png" }));
    const second = screen.getByRole("dialog", { name: "wide.png" });
    act(() => wrapped.push("T71", { events: [post(6)] }));
    expect(screen.getByRole("dialog", { name: "wide.png" })).toBe(second);
    expect(second.contains(document.activeElement)).toBe(true);
  });

  it("opens the fold for a deep link after a file link, even when the reader closed it in between", async () => {
    const events = [...base, { ...post(3), type: "ask", ref: "Q-1", text: "Which?" } as BoardEvent, post(4, { attachments: [notes] }), post(5), post(6), post(7)];
    const detail = { ...snapshot.detail, state: "building" as const };
    const source = createFixtureSource({ ...snapshot, events, detail });
    const view = render(<TaskView source={source} taskId="T71" anchor={null} nowMs={NOW} timeZone="UTC" />);
    await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
    const user = userEvent.setup();
    await user.click(within(screen.getByRole("complementary", { name: "Properties" })).getByRole("link", { name: "notes.md" }));
    const fold = document.querySelector("section[aria-label='Build'] details.task-earlier") as HTMLDetailsElement;
    expect(fold.open).toBe(true);
    await user.click(within(fold).getByText(/earlier events?/));
    expect(fold.open).toBe(false);
    view.rerender(<TaskView source={source} taskId="T71" anchor="m-qa" nowMs={NOW} timeZone="UTC" />);
    const target = document.getElementById("m-qa") as HTMLElement;
    expect(target).not.toBeNull();
    expect(target.closest("details")?.open).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(target));
  });

  it("keeps focus on the milestone when returning to the anchor of a previous file selection", async () => {
    const source = createFixtureSource({ ...snapshot, events: [...base, post(3, { attachments: [wide] }), post(4), post(5), post(6)] });
    const page = (anchor: string) => <TaskView source={source} taskId="T71" anchor={anchor} nowMs={NOW} />;
    const view = render(page("m-brief"));
    const rail = await screen.findByRole("complementary", { name: "Properties" });
    await userEvent.setup().click(within(rail).getByRole("link", { name: "wide.png" }));
    expect(document.activeElement?.closest("[data-file]")).not.toBeNull();
    view.rerender(page("m-claim"));
    expect(document.activeElement?.id).toBe("m-claim");
    view.rerender(page("m-brief"));
    expect(document.activeElement?.id).toBe("m-brief");
  });

  it("opens the fold and focuses the file when its name is picked in the rail", async () => {
    await open({ events: [...base, post(3, { attachments: [notes] }), post(4), post(5), post(6)], detail: { ...snapshot.detail, state: "building" } });
    const fold = screen.getByText("2 earlier events").closest("details") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    const link = within(screen.getByRole("complementary", { name: "Properties" })).getByRole("link", { name: "notes.md" });
    expect(link.getAttribute("href")).toBe("/tasks/T71#m-claim");
    await userEvent.setup().click(link);
    expect(fold.open).toBe(true);
    await waitFor(() => expect(document.activeElement?.closest("[data-file='a-7']")).not.toBeNull());
  });

  it("keeps the brief in view and opens it from #m-brief even when later posts fold", async () => {
    const brief = Array.from({ length: 14 }, (_, i) => `Line ${i + 1}`).join("\n");
    const events: BoardEvent[] = [{ ...base[0], text: brief }, post(3), post(4), post(5), post(6)];
    await open({ events, detail: { ...snapshot.detail, state: "ready" } }, "m-brief");
    const section = document.getElementById("m-brief") as HTMLElement;
    await waitFor(() => expect(document.activeElement).toBe(section));
    const body = section.querySelector("[data-event=e-1] .task-body") as HTMLElement;
    expect(body.closest("details")).toBeNull();
    expect(body.textContent).toContain("Line 14");
    expect(screen.getByRole("button", { name: /Fold brief/ }).getAttribute("aria-expanded")).toBe("true");
  });
});

describe("every chapter renders at most three rows in view", () => {
  /** Rendered rows outside the fold and outside an unopened status run, not counting the brief itself. */
  const rowsInView = (section: Element) =>
    [...section.querySelectorAll("[data-row]")].filter(
      (row) => row.closest("details.task-earlier, .task-chatter-rows") === null && row.getAttribute("data-event") !== "e-1",
    );

  function rowIds(row: Element): string[] {
    return row.hasAttribute("data-event") ? [row.getAttribute("data-event")!]
      : [...row.querySelectorAll("[data-event]")].map((event) => event.getAttribute("data-event")!);
  }

  function toggleFolds(open: boolean) {
    act(() => {
      for (const fold of document.querySelectorAll<HTMLDetailsElement>("details.task-earlier")) {
        fold.open = open;
        fold.dispatchEvent(new Event("toggle"));
      }
    });
  }

  it("renders the newest three of a reference built from raw event order, across random histories and live appends", async () => {
    const sizes = seeded(11);
    for (let seed = 1; seed <= 24; seed++) {
      const events = randomEvents(seed, Math.floor(sizes() * 201));
      const source = await open({ events, detail: { ...snapshot.detail, state: "building" } });
      const parent = events.find((event) => event.type === "post" && !event.cause) ?? events[0];
      const reply: BoardEvent = { ...parent, type: "post", id: `e-${events.length + 1}`, cause: parent.id };
      for (const append of [false, true]) {
        if (append) act(() => source.push("T71", { events: [reply] }));
        const history = append ? [...events, reply] : events;
        // Membership comes from the story model; order and status runs only from the raw history.
        const expected = buildChapters(buildStory(history).groups).map((chapter) => referenceRows(history, chapterMembers(chapter)));
        const sections = [...document.querySelectorAll("section.task-chapter")];
        expect(sections).toHaveLength(expected.length);
        const visible = sections.map((section) => rowsInView(section).map(rowIds));
        toggleFolds(true);
        sections.forEach((section, index) => {
          const context = `seed ${seed}, live ${append}, chapter ${index}`;
          const full = [...section.querySelectorAll("[data-row]")].filter(
            (row) => !row.closest(".task-chatter-rows") && row.getAttribute("data-event") !== "e-1",
          ).map(rowIds);
          expect(full, context).toEqual(expected[index]);
          expect(visible[index], context).toEqual(expected[index].slice(-3));
        });
        toggleFolds(false);
      }
      cleanup();
    }
  });

  it("shows the brief with its three newest replies, and status lines between posts as rows", async () => {
    const post = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({ id: `e-${n}`, type: "post", at: `2026-12-04T01:${String(n % 60).padStart(2, "0")}:00Z`, author: "codex-a", text: `Post ${n}`, ...extra });
    const replies = Array.from({ length: 100 }, (_, i) => post(2 + i, { cause: "e-1" }));
    await open({ events: [{ id: "e-1", type: "created", at: "2026-12-04T01:00:00Z", author: "observer", text: "Brief." }, ...replies], detail: { ...snapshot.detail, state: "ready" } });
    const brief = document.querySelector("section[aria-label='Brief']") as HTMLElement;
    expect(rowsInView(brief).map((row) => row.getAttribute("data-event"))).toEqual(["e-99", "e-100", "e-101"]);
    expect(within(brief).getByText("97 earlier events")).toBeTruthy();
    cleanup();
    const events = eventsFromApi([
      { board: "web", task_id: "T71", id: "e-1", created_at: "2026-12-06T00:01:00Z", type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } },
      { board: "web", task_id: "T71", id: "e-2", created_at: "2026-12-06T00:02:00Z", type: "claim", author: "builder", cause_id: null, payload: {} },
      { board: "web", task_id: "T71", id: "e-3", created_at: "2026-12-06T00:03:00Z", type: "post", author: "builder", cause_id: null, payload: { text: "Starting." } },
      { board: "web", task_id: "T71", id: "e-4", created_at: "2026-12-06T00:04:00Z", type: "pickup", author: "builder", cause_id: null, payload: {} },
      { board: "web", task_id: "T71", id: "e-5", created_at: "2026-12-06T00:05:00Z", type: "post", author: "builder", cause_id: null, payload: { text: "Halfway." } },
      { board: "web", task_id: "T71", id: "e-6", created_at: "2026-12-06T00:06:00Z", type: "state.stale", author: null, cause_id: null, payload: {} },
    ] as PublicEvent[]);
    await open({ events, detail: { ...snapshot.detail, state: "stale" } });
    const claim = document.querySelector("section[aria-label='Claim']") as HTMLElement;
    expect(rowsInView(claim).map((row) => row.getAttribute("data-event"))).toEqual(["e-4", "e-5", "e-6"]);
  });
});

it("renders message bodies as the safe Markdown subset", async () => {
  const text = "Plan:\n\n- first item\n- second `code`\n\nSee [the docs](https://example.test/docs) and https://example.test/raw.\n\n<b>bold</b> [x](javascript:alert(1))";
  const post: BoardEvent = { id: "e-2400", type: "post", at: "2026-12-04T04:00:00Z", author: "codex-a", text };
  await open({ events: [...snapshot.events, post] });
  const body = document.querySelector("[data-event='e-2400'] .task-body") as HTMLElement;
  expect(body.querySelector(".markdown")).not.toBeNull();
  expect(within(body).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["first item", "second code"]);
  expect(body.querySelector("code")?.textContent).toBe("code");
  const docs = within(body).getByRole("link", { name: "the docs" });
  expect(docs.getAttribute("href")).toBe("https://example.test/docs");
  expect(docs.getAttribute("rel")).toBe("noopener noreferrer");
  expect(within(body).getByRole("link", { name: "https://example.test/raw" })).toBeTruthy();
  expect(body.querySelector("b")).toBeNull();
  expect(body.querySelector("a[href^='javascript']")).toBeNull();
  expect(document.querySelector(".task-plain")).toBeNull();
});

it("re-measures the decision question when its text changes in place", async () => {
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "q", recommendation: "" };
  let linkTop = 0;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.classList.contains("task-dec-q")) return new DOMRect(0, 0, 600, 3 * 24);
    if (this.matches("a[href$='/d']")) return new DOMRect(0, linkTop, 60, 24);
    return new DOMRect(0, 0, 60, 24);
  });
  const card = (lead: string) => <DecisionCard decision={decision} more={0} lead={null} body={<p>{lead} <a href="https://docs.test/d">Details</a></p>} />;
  const view = render(card("Short."));
  expect(screen.getByRole("link", { name: "Details" }).closest("[inert]")).toBeNull();
  // Only the text before the link changes: React updates that text node in place, the box keeps its size.
  linkTop = 3 * 24;
  view.rerender(card("A much longer lead that pushes the link below the third line."));
  await waitFor(() => expect(screen.queryByRole("link", { name: "Details" })).toBeNull());
  vi.restoreAllMocks();
});

it("drops the period before the ellipsis when the question's three lines end a paragraph", async () => {
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "Ship it?\n\nThe focus ring.\n\nHidden detail.", recommendation: "" };
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.classList.contains("task-dec-q")) return new DOMRect(0, 0, 600, 3 * 24);
    if (this.closest("p")?.textContent?.startsWith("Hidden")) return new DOMRect(0, 3 * 24, 600, 24);
    return new DOMRect(0, 24, 600, 24);
  });
  await open({ detail: { ...snapshot.detail, state: "blocked_owner", open_decisions: [decision], owner_next: true } });
  const card = screen.getByRole("region", { name: "Your decision" });
  expect(card.querySelector(".markdown-stop[data-cut]")?.parentElement?.textContent).toBe("The focus ring.");
  vi.restoreAllMocks();
});

it("drops the period before the folded brief's ellipsis when its eight lines end a paragraph", async () => {
  const brief = Array.from({ length: 12 }, (_, i) => `Paragraph ${i + 1}.`).join("\n\n");
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("task-fold") ? 12 * 24 : 0;
  });
  const styleFor = window.getComputedStyle;
  vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) =>
    element.classList.contains("task-fold") ? { lineHeight: "24px", fontSize: "15px" } as CSSStyleDeclaration : styleFor(element, pseudo));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const fold = this.closest(".task-fold");
    if (this.classList.contains("task-fold")) return new DOMRect(0, 0, 600, this.getAttribute("data-open") === "false" ? 8 * 24 : 12 * 24);
    const block = this.closest("p");
    const index = fold === null || block === null ? 0 : [...fold.querySelectorAll("p")].indexOf(block);
    return new DOMRect(0, index * 24, 600, 24);
  });
  await open({ events: [{ id: "e-1", type: "created", at: "2026-12-04T00:01:00Z", author: "observer", text: brief }], detail: { ...snapshot.detail, state: "ready" } });
  const fold = document.querySelector(".task-fold") as HTMLElement;
  expect(fold.querySelector(".markdown-stop[data-cut]")?.parentElement?.textContent).toBe("Paragraph 8.");
  await userEvent.setup().click(screen.getByRole("button", { name: /Show full brief/ }));
  expect(fold.querySelector(".markdown-stop[data-cut]")).toBeNull();
  vi.restoreAllMocks();
});

it("renders the decision question as Markdown in a three-line box", async () => {
  const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "Ship **the fold** behind `a setting`?", recommendation: "" };
  await open({ detail: { ...snapshot.detail, state: "blocked_owner", open_decisions: [decision], owner_next: true } });
  const card = screen.getByRole("region", { name: "Your decision" });
  const question = card.querySelector(".task-dec-q .markdown") as HTMLElement;
  expect(question.querySelector("code")?.textContent).toBe("a setting");
  // The card clips with its own box (task.css), so U2's snippet cut never re-parses the question.
  expect(question.hasAttribute("data-clamped")).toBe(false);
});

it("links the pull request to its page in the rail and in its thread row", async () => {
  const pr: BoardEvent = { id: "e-2400", type: "pr", at: "2026-12-04T04:00:00Z", author: "observer", sha: "abc1234ffff", text: "https://example.test/o/r/pull/42" };
  await open({ events: [...snapshot.events, pr] });
  const rail = screen.getByRole("complementary", { name: "Properties" });
  const link = within(rail).getByRole("link", { name: "#42" });
  expect(link.getAttribute("href")).toBe("https://example.test/o/r/pull/42");
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  const row = document.querySelector("[data-event='e-2400']") as HTMLElement;
  expect(within(row).getByRole("link", { name: "#42" }).getAttribute("href")).toBe("https://example.test/o/r/pull/42");
});

it("renders every body through the body slot, so a test renderer can stand in", async () => {
  const source = createFixtureSource(snapshot);
  render(
    <BodyRenderer.Provider value={(text) => <p data-testid="md">{text.slice(0, 12)}</p>}>
      <TaskView source={source} taskId="T71" anchor={null} nowMs={NOW} timeZone="UTC" />
    </BodyRenderer.Provider>,
  );
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  const bodies = screen.getAllByTestId("md");
  expect(bodies.length).toBe(document.querySelectorAll(".task-body").length);
  expect(bodies[0].textContent).toBe("Bind the win");
});

it("shows a pickup or state change as a one-line row with who and when, and opens a run of them into rows", async () => {
  const user = userEvent.setup();
  const events = eventsFromApi([
    { board: "web", task_id: "T71", id: "e-1", created_at: "2026-12-06T00:01:00Z", type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } },
    { board: "web", task_id: "T71", id: "e-2", created_at: "2026-12-06T00:02:00Z", type: "claim", author: "builder", cause_id: null, payload: {} },
    { board: "web", task_id: "T71", id: "e-3", created_at: "2026-12-06T00:03:00Z", type: "pickup", author: "builder", cause_id: null, payload: {} },
    { board: "web", task_id: "T71", id: "e-4", created_at: "2026-12-06T00:04:00Z", type: "post", author: "builder", cause_id: null, payload: { text: "On it." } },
    { board: "web", task_id: "T71", id: "e-5", created_at: "2026-12-06T00:05:00Z", type: "state.stale", author: null, cause_id: null, payload: {} },
    { board: "web", task_id: "T71", id: "e-6", created_at: "2026-12-06T00:06:00Z", type: "claim.reclaimed", author: "builder", cause_id: null, payload: {} },
  ] as PublicEvent[]);
  await open({ events, detail: { ...snapshot.detail, state: "building" } });
  const pickup = document.querySelector("[data-event=e-3]") as HTMLElement;
  expect(pickup.classList.contains("task-sys")).toBe(true);
  expect(pickup.textContent).toBe("BUbuilder pickup00:03");
  expect(pickup.closest("details")).toBeNull();
  await user.click(screen.getByText("2 status lines: went stale, claim reclaimed"));
  expect(document.querySelector("[data-event=e-5]")?.textContent).toBe("BOboard went stale00:05");
  expect(document.querySelector("[data-event=e-6]")?.textContent).toBe("BUbuilder claim reclaimed00:06");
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

it("shows a live post with Markdown formatted at once, never its raw syntax", async () => {
  const source = await open();
  const post: BoardEvent = { id: "e-2301", type: "post", at: "2026-12-04T04:59:00Z", author: "codex-a", text: "[handbook](https://docs.test/book) has the steps for this change" };
  act(() => source.push("T71", { events: [post] }));
  const body = document.querySelector("[data-event=e-2301] .task-body") as HTMLElement;
  expect(within(body).getByRole("link", { name: "handbook" }).getAttribute("href")).toBe("https://docs.test/book");
  expect(body.textContent).not.toContain("[handbook]");
  expect(screen.queryByTestId("live-reveal")).toBeNull();
});

it("formats a live post at once whenever the shared Markdown would format it", async () => {
  const cases: [string, string][] = [
    ["HTTPS://docs.test/book has the steps", "a[href]"],
    [">quoted words from the brief", "blockquote"],
    ["Release title\n=", ".markdown-heading, h1, h2"],
    ["Build &amp; test completed earlier this afternoon.", "p"],
  ];
  for (const [text, selector] of cases) {
    const source = await open();
    act(() => source.push("T71", { events: [{ id: "e-2302", type: "post", at: "2026-12-04T04:59:00Z", author: "codex-a", text }] }));
    const body = document.querySelector("[data-event=e-2302] .task-body") as HTMLElement;
    expect(screen.queryByTestId("live-reveal"), text).toBeNull();
    expect(body.querySelector(selector), text).not.toBeNull();
    expect(body.textContent, text).not.toMatch(/^>|\n=|&amp;/);
    cleanup();
  }
});

it("still reveals plain prose word by word, ampersands included", async () => {
  const source = await open();
  const text = "Build & test completed earlier this afternoon, nothing else to do.";
  act(() => source.push("T71", { events: [{ id: "e-2303", type: "post", at: "2026-12-04T04:59:00Z", author: "codex-a", text }] }));
  expect(await screen.findByTestId("live-reveal")).toBeTruthy();
});

it("reveals a new live message word by word and skips on click", async () => {
  const user = userEvent.setup();
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  const reveal = await screen.findByTestId("live-reveal");
  expect(reveal.textContent).not.toContain("waits for nobody else");
  await user.click(reveal);
  expect(screen.queryByTestId("live-reveal")).toBeNull();
  expect(document.querySelector("[data-event=e-2300] .task-body")?.textContent).toContain("waits for nobody else");
});

it("skips the reveal on a key press", async () => {
  const user = userEvent.setup();
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  const reveal = await screen.findByTestId("live-reveal");
  reveal.focus();
  await user.keyboard("{Enter}");
  expect(screen.queryByTestId("live-reveal")).toBeNull();
  expect(document.querySelector("[data-event=e-2300] .task-body")?.textContent).toContain("waits for nobody else");
  expect(document.activeElement?.closest("[data-event=e-2300]")).not.toBeNull();
});

it("keeps focus in a live post when its reveal ends on its own", async () => {
  const source = await open();
  act(() => source.push("T71", { events: [live] }));
  (await screen.findByTestId("live-reveal")).focus();
  await waitFor(() => expect(screen.queryByTestId("live-reveal")).toBeNull(), { timeout: 2500 });
  expect(document.activeElement?.closest("[data-event=e-2300]")).not.toBeNull();
});

it("hands a live message to the body renderer once its reveal ends, is skipped, or under reduced motion", async () => {
  // A stand-in renderer that shows the whole text as one paragraph, as the real one does for prose.
  const marker = (text: string) => <p data-testid="md">{text}</p>;
  const mount = async () => {
    const source = createFixtureSource(snapshot);
    render(
      <BodyRenderer.Provider value={marker}>
        <TaskView source={source} taskId="T71" anchor={null} nowMs={NOW} timeZone="UTC" />
      </BodyRenderer.Provider>,
    );
    await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
    act(() => source.push("T71", { events: [live] }));
  };
  const body = () => document.querySelector("[data-event=e-2300] .task-body [data-testid=md]");
  await mount();
  expect(screen.getByTestId("live-reveal")).toBeTruthy();
  await waitFor(() => expect(body()?.textContent).toBe(live.text), { timeout: 2500 });
  cleanup();
  await mount();
  await userEvent.setup().click(screen.getByTestId("live-reveal"));
  expect(body()?.textContent).toBe(live.text);
  cleanup();
  mockMotion(true);
  await mount();
  expect(screen.queryByTestId("live-reveal")).toBeNull();
  expect(body()?.textContent).toBe(live.text);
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
  expect(screen.queryByTestId("live-reveal")).toBeNull();
  expect(document.querySelector("[data-event=e-2300] .task-body")?.textContent).toContain("waits for nobody else");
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

describe("the next step follows the task detail, not the events", () => {
  const base = { board: "web", task_id: "T71" };
  const ev = (n: number, rest: Omit<PublicEvent, "id" | "created_at" | "board" | "task_id">): PublicEvent =>
    ({ ...base, ...rest, id: `e-${n}`, created_at: `2026-12-06T00:${String(n % 60).padStart(2, "0")}:00Z` }) as PublicEvent;
  const detail = (patch: Partial<TaskDetail>): TaskDetail => ({ ...(snapshot.detail as TaskDetail), ...patch });
  const next = () => screen.getByRole("note", { name: "What happens next" });
  const current = () => [...screen.getByRole("list", { name: "Story" }).querySelectorAll("[aria-current='step']")].map((item) => item.textContent);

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
    expect(next().textContent).toBe("Next: rev-new reviews d8646bc.");
    expect(document.querySelector("[data-event=e-7] .task-sys-text .agent-name:last-child")?.textContent).toBe("rev-new");
    expect(screen.queryByRole("region", { name: "Your decision" })).toBeNull();
  });

  it("shows a verdict's commit as seven characters, and copies the full id", async () => {
    const sha = "0000000000000000000000000000000000000004";
    const events = eventsFromApi([
      ev(1, { type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } }),
      ev(4, { type: "verdict", author: "rev", cause_id: null, payload: { commit: sha, result: "pass", text: "Checked." } }),
    ]);
    await open({ events, detail: detail({ state: "passed_review", next_to_act: "lead", review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [] }) });
    const tag = document.querySelector("[data-event=e-4] .task-sha") as HTMLElement;
    expect(tag.textContent).toBe("0000000");
    expect(await within(tag).findByRole("button", { name: "Copy full commit id 0000000" })).toBeTruthy();
  });

  it("says nothing in the byline once a task is merged: the replay's last step says it", async () => {
    const events = eventsFromApi([
      ev(1, { type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } }),
      ev(8, { type: "task.done", author: "lead", cause_id: null, payload: { merged_commit: "abc1234ffff" } } as never),
    ]);
    await open({ events, detail: detail({ state: "done", next_to_act: null, review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [] }) });
    expect(screen.getByRole("status").textContent).toContain("Merged");
    expect(screen.queryByRole("note", { name: "What happens next" })).toBeNull();
  });

  it("says cancelled, with a muted line, on a history page that holds only the cancellation", async () => {
    const events = eventsFromApi([ev(9, { type: "task.cancel", author: "lead", cause_id: null, payload: { reason: "Superseded by T95." } })]);
    await open({ events, detail: detail({ state: "cancelled", next_to_act: null, review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [] }) });
    expect(next().textContent).toBe("Cancelled: Superseded by T95.");
    expect(within(next()).getByRole("link", { name: "Open task T95" }).getAttribute("href")).toBe("/tasks/T95");
    expect(document.body.textContent?.match(/Superseded by/g)).toHaveLength(1);
    expect(current()).toEqual([]);
    expect(document.querySelector(".task-line")?.getAttribute("data-tone")).toBe("muted");
    expect(screen.getByRole("list", { name: "Story" }).textContent).toContain("Cancelled");
  });

  it("says a cancellation reason once, in the thread, when the thread holds the cancellation", async () => {
    const events = eventsFromApi([
      ev(1, { type: "task.create", author: "lead", cause_id: null, payload: { text: "Brief." } }),
      ev(9, { type: "task.cancel", author: "lead", cause_id: null, payload: { reason: "Superseded by T95." } }),
    ]);
    await open({ events, detail: detail({ state: "cancelled", next_to_act: null, review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [] }) });
    expect(next().textContent).toBe("Cancelled: nothing left to do.");
    expect(document.body.textContent?.match(/Superseded by/g)).toHaveLength(1);
    expect(document.querySelector("[data-event=e-9]")?.textContent).toContain("Superseded by T95.");
  });

  it("takes the current beat from the state on a page holding only the review request", async () => {
    const events = eventsFromApi([ev(30, { type: "review.request", author: "codex-a", cause_id: null, payload: { commit: "d8646bc" } })]);
    await open({ events, detail: detail({ state: "in_review", next_to_act: "reviewer-claude-1", review_request_id: "e-30", current_verdict: null }) });
    expect(current()).toEqual(["Reviewreviewer-claude-1"]);
    expect(within(screen.getByRole("list", { name: "Story" })).getByRole("link", { name: /^Review/ }).getAttribute("href")).toBe("/tasks/T71#m-review");
  });

  it("names the people from the detail and refreshes them on a live reassignment", async () => {
    const source = await open();
    const rail = screen.getByRole("complementary", { name: "Properties" });
    expect(within(rail).getByLabelText("Reviewer: reviewer-claude-1")).toBeTruthy();
    act(() => source.push("T71", { detail: detail({ state: "in_review", reviewer: "rev-new", next_to_act: "rev-new", current_verdict: null }) }));
    expect(within(rail).getByLabelText("Reviewer: rev-new")).toBeTruthy();
    expect(within(rail).queryByLabelText("Reviewer: reviewer-claude-1")).toBeNull();
    expect(current()).toEqual(["Reviewrev-new"]);
  });

  it("shows a beat with no milestone yet as plain text", async () => {
    const events = eventsFromApi([ev(30, { type: "review.request", author: "codex-a", cause_id: null, payload: { commit: "d8646bc" } })]);
    await open({ events, detail: detail({ state: "in_review", next_to_act: "reviewer-claude-1", review_request_id: "e-30", current_verdict: null }) });
    const line = screen.getByRole("list", { name: "Story" });
    expect(within(line).queryByRole("link", { name: /^Build/ })).toBeNull();
    expect(within(line).queryByRole("link", { name: /^Brief/ })).toBeNull();
  });

});

it("highlights mentions in a task message without replacing its author label", async () => {
  await open();
  const post = document.querySelector("[data-event=e-2102]");
  expect(post?.querySelector(".task-who .agent-name-header")?.textContent).toBe("observer");
  expect(post?.querySelector(".task-body .feed-mention")?.textContent).toBe("@codex-a");
});

describe("task replay", () => {
  const merge: BoardEvent = { id: "e-2150", type: "merge", at: "2026-12-04T03:00:00Z", author: "observer", sha: "9d1e6a0ffff", text: "Merged." };
  const finished = (extra: Partial<TaskSnapshot["detail"]> = {}): Partial<TaskSnapshot> => ({
    events: [...snapshot.events, merge],
    detail: { ...snapshot.detail, state: "done", next_to_act: null, review_request_id: null, current_verdict: null, open_findings: [], open_decisions: [], ...extra },
  });
  const slider = () => screen.getByRole("slider", { name: "Replay position" });
  const step = () => Number(slider().getAttribute("aria-valuenow"));
  const rows = () => [...document.querySelectorAll(".task-thread [data-event]")].map((row) => row.getAttribute("data-event"));

  it("turns the story line of a finished task into a scrubber that opens on the last step", async () => {
    await open(finished());
    expect(screen.getByRole("region", { name: "Task replay" })).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Story" })).toBeNull();
    expect(step()).toBe(Number(slider().getAttribute("aria-valuemax")));
    expect(rows()).toContain("e-2102");
    expect(rows()).toContain("e-2150");
  });

  it("leaves an open task's story line and thread exactly as they were", async () => {
    await open();
    expect(screen.queryByRole("region", { name: "Task replay" })).toBeNull();
    expect(screen.queryByRole("region", { name: "At this point" })).toBeNull();
    expect(screen.getByRole("list", { name: "Story" })).toBeTruthy();
    expect(document.querySelector("[data-replay-latest]")).toBeNull();
  });

  it("does not replay a cancelled task or a discussion", async () => {
    await open({ detail: { ...snapshot.detail, state: "cancelled", next_to_act: null, open_decisions: [] } });
    expect(screen.queryByRole("region", { name: "Task replay" })).toBeNull();
    cleanup();
    await open({ ...finished(), detail: { ...finished().detail!, task_group: "discussion" } });
    expect(screen.queryByRole("region", { name: "Task replay" })).toBeNull();
  });

  it("shows only the events up to the step, and the rail counts as of that step", async () => {
    await open(finished());
    const user = userEvent.setup();
    slider().focus();
    await user.keyboard("{Home}");
    expect(step()).toBe(1);
    expect(rows()).toEqual(["e-2101"]);
    const rail = screen.getByRole("region", { name: "At this point" });
    expect(rail.textContent).toContain("none yet");
    expect(rail.textContent).toContain("not yet");
    await user.keyboard("{ArrowRight}{ArrowRight}{ArrowRight}");
    expect(rows()).toEqual(expect.arrayContaining(["e-2101", "e-2102", "e-2103", "e-2104"]));
    expect(rows()).not.toContain("e-2107");
    await user.keyboard("{End}");
    expect(rows()).toContain("e-2150");
    expect(screen.getByRole("region", { name: "At this point" }).textContent).toContain("9d1e6a0");
  });

  it("highlights the newest event and dims the older ones, until the last step", async () => {
    await open(finished());
    const user = userEvent.setup();
    slider().focus();
    await user.keyboard("{Home}{ArrowRight}{ArrowRight}");
    expect(document.querySelectorAll("[data-replay-latest]")).toHaveLength(1);
    expect(document.querySelector("[data-replay-latest]")?.getAttribute("data-event")).toBe("e-2103");
    expect(document.querySelector(".task-chapters")?.getAttribute("data-replaying")).toBe("true");
    await user.keyboard("{End}");
    expect(document.querySelector("[data-replay-latest]")).toBeNull();
    expect(document.querySelector(".task-chapters")?.getAttribute("data-replaying")).toBe("false");
  });

  it("shows the review trail only at the end of the story", async () => {
    const trail = {
      truncated: false,
      landing: { status: "exact", pass_event_id: "e-2130", close_event_id: "e-2150", reviewed_commit: "410715b", merged_commit: "9d1e6a0ffff" },
      rounds: [{ request_event_id: "e-2108", requested_commit: "c086eba", reviewer: "reviewer-claude-1", outcome: "findings", outcome_event_id: "e-2120", findings_excerpt: "A symlinked lock.", fix_request_event_id: "e-2124", fix_commit: "410715b" }],
    };
    await open(finished({ review_trail: trail as never }));
    expect(screen.getByRole("list", { name: "Review rounds" })).toBeTruthy();
    const user = userEvent.setup();
    slider().focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.queryByRole("list", { name: "Review rounds" })).toBeNull();
  });
  it("shows nothing from the future mid-replay: no later commit, verdict, PR or person", async () => {
    const verdict = { author: "reviewer-claude-1", board: "agent-board", cause_id: "e-2124", created_at: "2026-12-04T02:00:00Z", id: "e-2130", task_id: "T71", type: "verdict", payload: { commit: "feedbee1234567", result: "pass", text: "ok" } };
    await open(finished({ current_verdict: verdict as never }));
    const rail = () => screen.getByRole("complementary", { name: "Properties" });
    expect(rail().textContent).toContain("feedbee");
    const user = userEvent.setup();
    slider().focus();
    await user.keyboard("{Home}");
    expect(document.body.textContent).not.toContain("feedbee");
    expect(within(rail()).queryByRole("group", { name: /^Builder:/ })).toBeNull();
    expect(within(rail()).queryByRole("group", { name: /^Reviewer:/ })).toBeNull();
    expect(rail().textContent).not.toMatch(/passed|requested|Pull request/);
    await user.keyboard("{End}");
    expect(rail().textContent).toContain("feedbee");
    expect(within(rail()).getByRole("group", { name: /^Builder:/ })).toBeTruthy();
  });

  it("labels the round bands on a phone as R1, R2, R3", async () => {
    await open(finished());
    const bands = [...document.querySelectorAll(".task-replay-band-short")];
    expect(bands.map((band) => band.textContent)).toEqual(expect.arrayContaining(["R1"]));
    for (const band of bands) expect(band.textContent).toMatch(/^R\d$/);
  });
});
