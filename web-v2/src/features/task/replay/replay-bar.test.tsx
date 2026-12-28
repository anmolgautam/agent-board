// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { at, story } from "./fixture";
import { buildReplay } from "./model";
import { ReplayBar } from "./replay-bar";
import { useReplay } from "./use-replay";

const NOW = Date.parse("2026-12-14T15:00:00Z");

function Harness({ events = story(), resetKey = "T1", ...rest }: { events?: ReturnType<typeof story>; resetKey?: string; onStep?: (index: number) => void }) {
  const replay = buildReplay(events, null);
  const control = useReplay(replay.steps.length, resetKey);
  rest.onStep?.(control.index);
  return <ReplayBar replay={replay} control={control} nowMs={NOW} timeZone="UTC" />;
}

const slider = () => screen.getByRole("slider", { name: "Replay position" });
const now = () => Number(slider().getAttribute("aria-valuenow"));

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("ReplayBar", () => {
  it("starts on the last step as a slider with a text value for every step", () => {
    render(<Harness />);
    expect(slider().getAttribute("aria-valuemin")).toBe("1");
    expect(slider().getAttribute("aria-valuemax")).toBe("12");
    expect(now()).toBe(12);
    expect(slider().getAttribute("aria-valuetext")).toBe("Yesterday 13:24, Merged. claude-lead merged it as 9d1e6a0");
    expect(slider().tabIndex).toBe(0);
  });

  it("rebuilds the status header: state word, one line, clock and time since the brief", () => {
    render(<Harness />);
    const header = screen.getByRole("status");
    expect(header.textContent).toContain("Merged");
    expect(header.textContent).toContain("claude-lead merged it as 9d1e6a0");
    expect(screen.getByText("Yesterday 13:24", { selector: ".task-replay-clock" })).toBeTruthy();
    expect(screen.getByText("4h 22m in")).toBeTruthy();
    expect(screen.getByText("Step 12 of 12")).toBeTruthy();
  });

  it("draws one tick per step, review round bands, and the beat labels", () => {
    const { container } = render(<Harness />);
    const ticks = [...container.querySelectorAll<HTMLElement>("[data-tick]")];
    expect(ticks).toHaveLength(12);
    expect(ticks.map((tick) => tick.dataset.tone)).toEqual(["n", "n", "n", "n", "find", "n", "find", "n", "pass", "you", "you", "done"]);
    expect(ticks.every((tick) => tick.getAttribute("aria-hidden") === "true")).toBe(true);
    expect(within(container).getAllByText(/^Round \d$/).map((band) => band.textContent)).toEqual(["Round 1", "Round 2", "Round 3"]);
    expect([...container.querySelectorAll("[data-beat]")].map((beat) => beat.textContent)).toEqual(["Brief", "Claim", "Build", "Review", "Merge"]);
  });

  it("marks beat labels that have no room so they are not printed over each other", () => {
    const { container } = render(<Harness />);
    const beats = [...container.querySelectorAll<HTMLElement>("[data-beat]")];
    expect(beats.length).toBeGreaterThan(0);
    expect(beats.every((beat) => beat.dataset.fit === "true" || beat.dataset.fit === "false")).toBe(true);
  });

  it("keeps long tracks legible while every step remains selectable", () => {
    const events = [
      ...story().slice(0, 3),
      ...Array.from({ length: 496 }, (_, index) => ({ id: `p-${index}`, type: "post" as const, at: at(index + 4), author: "a", text: "x" })),
      story().at(-1)!,
    ];
    render(<Harness events={events} />);
    const scrub = slider();
    expect(scrub.getAttribute("aria-valuemax")).toBe("500");
    fireEvent.keyDown(scrub, { key: "Home" });
    expect(scrub.querySelectorAll("[data-tick]").length).toBeLessThan(24);
    expect(scrub.querySelector('[data-tick="3"]')).toBeNull();
    for (let step = 0; step < 3; step++) fireEvent.keyDown(scrub, { key: "ArrowRight" });
    expect(now()).toBe(4);
    expect(scrub.querySelector('[data-tick="3"][data-cur="true"]')).toBeTruthy();
    fireEvent.keyDown(scrub, { key: "End" });
    expect(now()).toBe(500);
  });

  it("steps with the previous and next buttons and disables them at the ends", () => {
    render(<Harness />);
    const next = screen.getByRole("button", { name: /^Next step/ }) as HTMLButtonElement;
    const prev = screen.getByRole("button", { name: /^Previous step/ }) as HTMLButtonElement;
    expect(next.disabled).toBe(true);
    fireEvent.click(prev);
    expect(now()).toBe(11);
    expect(screen.getByRole("status").textContent).toContain("Answered");
    expect(next.disabled).toBe(false);
    for (let i = 0; i < 10; i++) fireEvent.click(prev);
    expect(now()).toBe(1);
    expect(prev.disabled).toBe(true);
    expect(screen.getByText("start")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("Ready");
  });

  it("moves with Left, Right, Home and End on the slider", () => {
    render(<Harness />);
    fireEvent.keyDown(slider(), { key: "ArrowLeft" });
    fireEvent.keyDown(slider(), { key: "ArrowLeft" });
    expect(now()).toBe(10);
    fireEvent.keyDown(slider(), { key: "ArrowRight" });
    expect(now()).toBe(11);
    fireEvent.keyDown(slider(), { key: "Home" });
    expect(now()).toBe(1);
    fireEvent.keyDown(slider(), { key: "End" });
    expect(now()).toBe(12);
  });

  it("answers keys only while focus is inside the replay, so the page still scrolls", () => {
    render(<><Harness /><input aria-label="note" /></>);
    for (const key of [" ", "Home", "End", "ArrowLeft"]) {
      const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
      document.body.dispatchEvent(event);
      expect(event.defaultPrevented, key).toBe(false);
    }
    expect(now()).toBe(12);
    fireEvent.keyDown(slider(), { key: "ArrowLeft", metaKey: true });
    expect(now()).toBe(12);
    fireEvent.keyDown(slider(), { key: "ArrowLeft" });
    expect(now()).toBe(11);
  });

  it("plays one step every 1.5 seconds from the start, pauses, and stops at the end", () => {
    render(<Harness />);
    const play = screen.getByRole("button", { name: /^Play replay/ });
    fireEvent.click(play);
    expect(now()).toBe(1);
    expect(screen.getByRole("button", { name: /^Pause replay/ })).toBeTruthy();
    act(() => vi.advanceTimersByTime(1499));
    expect(now()).toBe(1);
    act(() => vi.advanceTimersByTime(1));
    expect(now()).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: /^Pause replay/ }));
    act(() => vi.advanceTimersByTime(10_000));
    expect(now()).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: /^Play replay/ }));
    act(() => vi.advanceTimersByTime(1500 * 20));
    expect(now()).toBe(12);
    expect(screen.getByRole("button", { name: /^Play replay/ })).toBeTruthy();
  });

  it("toggles play with Space, except on a button where Space presses it", () => {
    render(<Harness />);
    fireEvent.keyDown(slider(), { key: " " });
    expect(now()).toBe(1);
    act(() => vi.advanceTimersByTime(1500));
    expect(now()).toBe(2);
    fireEvent.keyDown(slider(), { key: " " });
    act(() => vi.advanceTimersByTime(5000));
    expect(now()).toBe(2);
  });

  it("stops playing when the reader steps or scrubs", () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /^Play replay/ }));
    fireEvent.keyDown(slider(), { key: "ArrowRight" });
    act(() => vi.advanceTimersByTime(5000));
    expect(now()).toBe(2);
  });

  it("snaps a pointer press or drag to the nearest tick", () => {
    render(<Harness />);
    const scrub = slider();
    const axis = scrub.querySelector<HTMLElement>(".task-replay-axis")!;
    axis.getBoundingClientRect = () => ({ left: 100, width: 1100, top: 0, height: 46, right: 1200, bottom: 46, x: 100, y: 0, toJSON: () => ({}) });
    fireEvent.pointerDown(scrub, { clientX: 100, pointerId: 1 });
    expect(now()).toBe(1);
    fireEvent.pointerMove(scrub, { clientX: 100 + 1100 * (5 / 11), pointerId: 1 });
    expect(now()).toBe(6);
    fireEvent.pointerMove(scrub, { clientX: 100 + 1100 * (5.4 / 11), pointerId: 1 });
    expect(now()).toBe(6);
    fireEvent.pointerUp(scrub, { pointerId: 1 });
    fireEvent.pointerMove(scrub, { clientX: 1200, pointerId: 1 });
    expect(now()).toBe(6);
    fireEvent.pointerDown(scrub, { clientX: 5000, pointerId: 1 });
    expect(now()).toBe(12);
  });

  it("measures time since the brief from the created event, and omits it when the brief is past the cap", () => {
    const events = story();
    const many = [events[0], ...Array.from({ length: 510 }, (_, index) => ({ id: `p-${index}`, type: "post" as const, at: at(index + 1), author: "a", text: "x" }))];
    const { unmount } = render(<Harness events={many} />);
    expect(screen.getByText("8h 30m in")).toBeTruthy();
    unmount();
    render(<Harness events={many.slice(1)} />);
    expect(screen.queryByText(/ in$/)).toBeNull();
  });

  it("says when the cap left earlier steps out", () => {
    const events = story();
    const many = [events[0], ...Array.from({ length: 510 }, (_, index) => ({ id: `p-${index}`, type: "post" as const, at: at(index + 1), author: "a", text: "x" }))];
    render(<Harness events={many} />);
    expect(screen.getByText("Showing the last 500 steps")).toBeTruthy();
    expect(slider().getAttribute("aria-valuemax")).toBe("500");
  });

  it("marks the first step when the earlier history was not loaded", () => {
    render(<Harness events={story().slice(1)} />);
    fireEvent.keyDown(slider(), { key: "Home" });
    expect(screen.getByText("Earlier history not loaded")).toBeTruthy();
    expect(slider().getAttribute("aria-valuetext")).toContain("Earlier history not loaded");
    fireEvent.keyDown(slider(), { key: "ArrowRight" });
    expect(screen.queryByText("Earlier history not loaded")).toBeNull();
  });

  it("returns to the last step when another task is replayed", () => {
    const { rerender } = render(<Harness resetKey="T1" />);
    fireEvent.keyDown(slider(), { key: "Home" });
    expect(now()).toBe(1);
    rerender(<Harness resetKey="T2" />);
    expect(now()).toBe(12);
  });
});
