// @vitest-environment happy-dom
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PageBeats } from "./beats";
import { DecisionCard } from "./decision-card";
import { FragmentLinks } from "./entries";
import { StoryGlyph } from "./story-glyph";
import { StoryLine } from "./story-line";

afterEach(cleanup);

describe("StoryGlyph, the five-dot row glyph", () => {
  const marks = (root: HTMLElement) => [...root.querySelectorAll("i")].map((mark) => mark.getAttribute("data-state"));

  it("draws five marks from the state and hides itself from assistive tech by default", () => {
    const { container } = render(<StoryGlyph state="in_review" />);
    const glyph = container.firstElementChild as HTMLElement;
    expect(marks(glyph)).toEqual(["done", "done", "done", "current", "upcoming"]);
    expect(glyph.getAttribute("aria-hidden")).toBe("true");
    expect(glyph.getAttribute("data-tone")).toBe("normal");
  });

  it("takes the owner tone only when the owner is next, and a label makes it an image", () => {
    render(<StoryGlyph state="blocked_owner" ownerNext label="Build, waiting on you" />);
    const glyph = screen.getByRole("img", { name: "Build, waiting on you" });
    expect(glyph.getAttribute("data-tone")).toBe("owner");
  });

  it("is complete when done and muted when cancelled", () => {
    const { container, rerender } = render(<StoryGlyph state="done" />);
    expect(container.firstElementChild?.getAttribute("data-tone")).toBe("complete");
    rerender(<StoryGlyph state="cancelled" />);
    expect(container.firstElementChild?.getAttribute("data-tone")).toBe("muted");
  });
});

const BEATS: PageBeats = {
  tone: "normal",
  nodes: [
    { beat: "brief", state: "done", anchor: "m-brief", fact: { text: "09:02", mono: true } },
    { beat: "claim", state: "done", anchor: "m-claim", fact: { text: "09:12", mono: true } },
    { beat: "build", state: "current", anchor: "m-qa", fact: { text: "2 fix rounds" } },
    { beat: "review", state: "upcoming" },
    { beat: "merge", state: "upcoming" },
  ],
};

describe("StoryLine", () => {
  it("lists the five beats with their facts and marks the current one", () => {
    render(<StoryLine beats={BEATS} taskId="T251" />);
    const line = screen.getByRole("list", { name: "Story" });
    const items = within(line).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["Brief09:02", "Claim09:12", "Build2 fix rounds", "Review", "Merge"]);
    expect(items[2].getAttribute("aria-current")).toBe("step");
    expect(line.closest("[data-fill]")?.getAttribute("data-fill")).toBe("1");
    expect(line.closest("[data-fill]")?.getAttribute("data-pending")).toBe("2");
  });

  it("links reached beats to their first milestone and keeps upcoming beats plain", () => {
    render(
      <FragmentLinks.Provider value>
        <StoryLine beats={BEATS} taskId="T251" />
      </FragmentLinks.Provider>,
    );
    expect(screen.getByRole("link", { name: /^Brief/ }).getAttribute("href")).toBe("#m-brief");
    expect(screen.getByRole("link", { name: /^Build/ }).getAttribute("href")).toBe("#m-qa");
    expect(screen.queryByRole("link", { name: /^Review/ })).toBeNull();
  });

  it("reads You on the owner's node", () => {
    const owner: PageBeats = {
      tone: "owner",
      nodes: BEATS.nodes.map((node) => (node.state === "current" ? { ...node, fact: { text: "Your decision", short: "You", owner: true } } : node)),
    };
    render(<StoryLine beats={owner} taskId="T251" />);
    const current = screen.getByRole("list", { name: "Story" }).querySelector("[aria-current='step']") as HTMLElement;
    expect(current.textContent).toContain("Your decision");
    expect(current.getAttribute("data-owner")).toBe("true");
  });

  it("ripples once when the task merges while open, and not on a fresh load of a merged task", () => {
    const complete: PageBeats = { tone: "complete", nodes: BEATS.nodes.map((node) => ({ ...node, state: "done" as const })) };
    const fresh = render(<StoryLine beats={complete} taskId="T251" />);
    expect(fresh.container.querySelector("[data-ripple='true']")).toBeNull();
    fresh.unmount();
    const { container, rerender } = render(<StoryLine beats={BEATS} taskId="T251" />);
    rerender(<StoryLine beats={complete} taskId="T251" />);
    expect(container.querySelector("[data-ripple='true']")).not.toBeNull();
    expect(container.querySelector("[data-fill]")?.getAttribute("data-fill")).toBe("4");
  });
});

describe("DecisionCard", () => {
  const decision = { decision_id: "D-12", event_id: "e-9", options: ["yes", "no"], question: "Ship the fold behind a setting?", recommendation: "yes" };

  it("shows the title, the question slot, who asked and when, and one copy button for the lead", () => {
    render(
      <DecisionCard decision={decision} more={0} lead="claude-lead" asked={{ author: "claude-lead", at: "2026-12-13T12:55:00Z" }} timeZone="UTC" body={<p>Ship the fold behind a setting?</p>} />,
    );
    const card = screen.getByRole("region", { name: "Your decision" });
    expect(within(card).getByText("Ship the fold behind a setting?")).toBeTruthy();
    expect(within(card).getByText("D-12")).toBeTruthy();
    expect(card.textContent).toContain("claude-lead asked");
    expect(card.textContent).toContain("12:55");
    expect(within(card).getAllByRole("button").map((button) => button.textContent)).toEqual(["Copy answer for claude-lead"]);
    expect(card.textContent).not.toMatch(/checks|approve|merge/i);
  });

  it("copies the answer prefix and says so", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<DecisionCard decision={decision} more={0} lead="claude-lead" body={<p>q</p>} />);
    await user.click(screen.getByRole("button", { name: "Copy answer for claude-lead" }));
    expect(writeText).toHaveBeenCalledWith("Answer D-12: ");
    expect(await screen.findByText("Copied")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("Answer D-12:");
  });

  it("says what to type when the clipboard refuses", async () => {
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn(async () => Promise.reject(new Error("denied"))) }, configurable: true });
    render(<DecisionCard decision={decision} more={0} lead="claude-lead" body={<p>q</p>} />);
    await act(async () => user.click(screen.getByRole("button", { name: "Copy answer for claude-lead" })));
    expect(screen.getByRole("status").textContent).toContain("Copy failed");
    expect(screen.getByRole("status").textContent).toContain("Answer D-12:");
  });

  it("folds the related verdict and reviewed SHA behind Details, and has no Details without them", () => {
    const verdict = { author: "codex-coordinator", result: "pass" as const, commit: "a1c94e7", at: "2026-12-13T12:52:00Z" };
    const { rerender } = render(<DecisionCard decision={decision} more={0} lead="claude-lead" verdict={verdict} timeZone="UTC" body={<p>q</p>} />);
    const details = screen.getByText("Details").closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("Review passed by codex-coordinator on a1c94e7");
    rerender(<DecisionCard decision={{ ...decision, recommendation: "" }} more={0} lead="claude-lead" body={<p>q</p>} />);
    expect(screen.queryByText("Details")).toBeNull();
  });

  it("counts further open decisions", () => {
    render(<DecisionCard decision={decision} more={2} lead={null} body={<p>q</p>} />);
    expect(screen.getByText("2 more open decisions")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy answer for the lead" })).toBeTruthy();
  });
});
