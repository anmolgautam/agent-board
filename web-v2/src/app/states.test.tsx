// @vitest-environment happy-dom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ContentSkeleton, EmptyBoard, ErrorPage, StaleNotice } from "./states";

afterEach(cleanup);

it("loading content is skeleton rows in a status, never a spinner or a sentence", () => {
  render(<ContentSkeleton />);
  const status = screen.getByRole("status", { name: "Loading" });
  expect(status.querySelectorAll("[data-skeleton]").length).toBeGreaterThan(2);
  expect(status.textContent).toBe("");
});

it("a stale feed names the last good update and retries", async () => {
  const onRetry = vi.fn();
  render(<StaleNotice offline={false} updatedAt={new Date(2026, 11, 13, 12, 31)} onRetry={onRetry} retrying={false} />);
  const note = screen.getByRole("status");
  expect(note.textContent).toContain("Could not refresh");
  expect(note.textContent).toContain("Updated 12:31");
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it("offline says so; with no good update yet it names none; a retry in flight ignores presses", async () => {
  const onRetry = vi.fn();
  render(<StaleNotice offline updatedAt={null} onRetry={onRetry} retrying />);
  const note = screen.getByRole("status");
  expect(note.textContent).toContain("Board offline");
  expect(note.textContent).not.toContain("Updated");
  const button = screen.getByRole("button", { name: "Retrying…" });
  expect(button.getAttribute("aria-disabled")).toBe("true");
  await userEvent.click(button);
  expect(onRetry).not.toHaveBeenCalled();
});

it("an empty board says how to open the first task, with the CLI command for that board", () => {
  render(<EmptyBoard board="agent-board" />);
  expect(screen.getByRole("heading", { level: 1, name: "Open your first task" })).toBeTruthy();
  expect(screen.getByText('board task create agent-board --brief "…"')).toBeTruthy();
});

it("an error says what happened and what to do, with Retry", async () => {
  const onRetry = vi.fn();
  render(<ErrorPage title="Board unreachable" detail="Check that the board is running, then retry." onRetry={onRetry} retrying={false} />);
  expect(screen.getByRole("alert").textContent).toContain("Board unreachable");
  expect(screen.getByText("Check that the board is running, then retry.")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it("never reads a board name as markup", () => {
  render(<EmptyBoard board="<b>x</b>" />);
  expect(document.querySelector("b")).toBeNull();
});
