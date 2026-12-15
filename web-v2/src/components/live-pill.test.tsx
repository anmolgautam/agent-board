// @vitest-environment happy-dom
/// <reference types="node" />
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Properties } from "../features/task/properties";
import type { TaskDetail } from "../features/task/api-types";
import { elapsed, LivePill, type LiveActivity } from "./live-pill";

const css = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "live-pill.css"), "utf8");
const T0 = Date.parse("2026-12-14T10:00:00Z");

const running: LiveActivity = {
  agent: "codex-builder", phrase: "running the suite", source: "slot", freshness: "active", since: "2026-12-14T09:58:00Z",
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
});

it("shows the agent, the phrase and the elapsed time", () => {
  render(<LivePill activity={running} />);
  const pill = screen.getByText("codex-builder").closest(".live-pill") as HTMLElement;
  expect(pill.textContent).toContain("running the suite");
  expect(pill.textContent).toContain("2m");
  expect(pill.getAttribute("data-freshness")).toBe("active");
  expect(pill.getAttribute("aria-label")).toBe("codex-builder: running the suite, 2 minutes");
});

it("keeps the timer current without a reload", () => {
  render(<LivePill activity={running} />);
  expect(screen.getByText("2m")).toBeTruthy();
  act(() => { vi.advanceTimersByTime(3 * 60_000); });
  expect(screen.getByText("5m")).toBeTruthy();
});

it("a waiting pill is still and shows the wait; a quiet pill shows no time", () => {
  const { rerender } = render(<LivePill activity={{ ...running, phrase: "waiting for suite", freshness: "waiting" }} />);
  expect(document.querySelector(".live-pill")?.getAttribute("data-freshness")).toBe("waiting");
  rerender(<LivePill activity={{ ...running, phrase: "quiet", freshness: "quiet", since: null }} />);
  const pill = document.querySelector(".live-pill") as HTMLElement;
  expect(pill.getAttribute("data-freshness")).toBe("quiet");
  expect(pill.querySelector(".live-pill-time")).toBeNull();
  expect(pill.getAttribute("aria-label")).toBe("codex-builder: quiet");
});

it("pauses the animation while the tab is hidden", () => {
  render(<LivePill activity={running} />);
  const pill = document.querySelector(".live-pill") as HTMLElement;
  expect(pill.hasAttribute("data-paused")).toBe(false);
  act(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(pill.hasAttribute("data-paused")).toBe(true);
  expect(css).toMatch(/\.live-pill\[data-paused\][^{]*\{[^}]*animation-play-state:\s*paused/s);
});

it("staggers each agent's sweep so pills never pulse together", () => {
  render(<><LivePill activity={running} /><LivePill activity={{ ...running, agent: "claude-reviewer" }} /></>);
  const [a, b] = Array.from(document.querySelectorAll<HTMLElement>(".live-pill")).map((el) => el.getAttribute("data-stagger"));
  expect(a).toBeTruthy();
  expect(a).not.toBe(b);
  expect(css).toMatch(new RegExp(`data-stagger="${a}"\\] \\{ --live-delay: ${Number(a) * 230}ms`));
});

it("animates only the active state and gives reduced motion a static ring", () => {
  expect(css).toMatch(/\.live-pill\[data-freshness="active"\]::after[^{]*\{[^}]*animation:/s);
  expect(css).not.toMatch(/\.live-pill\[data-freshness="(waiting|quiet)"\][^{]*\{[^}]*animation:/s);
  const reduced = /@media \(prefers-reduced-motion: reduce\)\s*\{([\s\S]*?)\n\}/.exec(css)?.[1] ?? "";
  expect(reduced).toMatch(/animation:\s*none/);
  expect(reduced).toMatch(/box-shadow/);
});

it("formats elapsed time", () => {
  const now = new Date(T0);
  const ago = (s: number) => new Date(T0 - s * 1000).toISOString();
  expect([elapsed(ago(5), now), elapsed(ago(95), now), elapsed(ago(3700), now), elapsed(ago(2 * 86_400), now)]).toEqual(["5s", "1m", "1h", "2d"]);
  expect(elapsed(null, now)).toBe("");
  expect(elapsed("nonsense", now)).toBe("");
});

it("hides the name when asked, for places that already show it", () => {
  render(<LivePill activity={running} showName={false} />);
  expect(document.querySelector(".live-pill-name")).toBeNull();
  expect(screen.getByLabelText("codex-builder: running the suite, 2 minutes")).toBeTruthy();
});

it("puts a pill beside each person in the task rail who has an activity", () => {
  const detail = {
    coordinator: "claude-lead", builder: "codex-builder", reviewer: "claude-reviewer", current_verdict: null,
    activity: [running, { ...running, agent: "claude-reviewer", phrase: "reviewing 4e1c2a9", source: "review" }],
  } as unknown as TaskDetail;
  render(<Properties taskId="T9" detail={detail} files={[]} />);
  const people = screen.getByRole("region", { name: "People" });
  const after = (name: string) => screen.getByRole("group", { name }).nextElementSibling;
  const builder = after("Builder: codex-builder")?.querySelector(".live-pill");
  expect(builder?.getAttribute("aria-label")).toBe("codex-builder: running the suite, 2 minutes");
  expect(builder?.querySelector(".live-pill-name")).toBeNull();
  expect(after("Reviewer: claude-reviewer")?.querySelector(".live-pill")).toBeTruthy();
  expect(after("Lead: claude-lead")?.querySelector(".live-pill")).toBeNull();
  expect(people).toBeTruthy();
});

it("never truncates the phrase or the time; only the agent name gives way", () => {
  const rule = (selector: string) => new RegExp(`${selector.replace(/[.\[\]"=]/g, "\\$&")}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  const phrase = rule(".live-pill-phrase");
  expect(phrase).toMatch(/flex:\s*none/);
  expect(phrase).not.toMatch(/text-overflow|overflow:\s*hidden|min-inline-size:\s*0/);
  expect(rule(".live-pill-time")).toMatch(/flex:\s*none/);
  const name = rule(".live-pill-name");
  expect(name).toMatch(/flex:\s*0 1 auto/);
  expect(name).toMatch(/min-inline-size:\s*2ch/);
  expect(name).toMatch(/overflow:\s*hidden/);
  expect(name).toMatch(/text-overflow:\s*ellipsis/);
});
