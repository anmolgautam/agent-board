// @vitest-environment happy-dom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { act } from "@testing-library/react";
import { ContentSkeleton, EmptyBoard, ErrorPage, NoBoards, quoteArg, StaleNotice } from "./states";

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
  expect(screen.getByText("board task create --brief brief.md -- agent-board")).toBeTruthy();
  expect(screen.getByText(/brief\.md/, { selector: "p" })).toBeTruthy();
});

it("quotes a board name with spaces, an apostrophe and shell syntax as one safe argument", () => {
  render(<EmptyBoard board={"Release Train's $(rm -rf ~); `x` & y"} />);
  expect(screen.getByText(`board task create --brief brief.md -- 'Release Train'\\''s $(rm -rf ~); \`x\` & y'`)).toBeTruthy();
});

it("ends options before the board name, so a name like -x is never read as a flag", () => {
  render(<EmptyBoard board="-x" />);
  expect(screen.getByText("board task create --brief brief.md -- '-x'")).toBeTruthy();
});

it("quoteArg leaves plain names alone and single-quotes everything else", () => {
  expect(quoteArg("agent-board")).toBe("agent-board");
  expect(quoteArg("v0.9_web")).toBe("v0.9_web");
  expect(quoteArg("Release Train")).toBe("'Release Train'");
  expect(quoteArg("it's")).toBe("'it'\\''s'");
  expect(quoteArg("")).toBe("''");
  expect(quoteArg("-x")).toBe("'-x'");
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

it("a load that hangs offers a reload after 15 seconds, still with no spinner", async () => {
  vi.useFakeTimers();
  const onReload = vi.fn();
  render(<ContentSkeleton slow onReload={onReload} />);
  expect(screen.queryByRole("button", { name: "Reload" })).toBeNull();
  act(() => vi.advanceTimersByTime(15_000));
  expect(screen.getByText("Still loading.")).toBeTruthy();
  vi.useRealTimers();
  await userEvent.click(screen.getByRole("button", { name: "Reload" }));
  expect(onReload).toHaveBeenCalledTimes(1);
});

it("no boards: says so and refreshes the board list", async () => {
  const onRefresh = vi.fn();
  render(<NoBoards onRefresh={onRefresh} />);
  expect(screen.getByRole("heading", { level: 1, name: "No boards available" })).toBeTruthy();
  expect(screen.queryByText(/board task create/)).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

it("data the board marked as stale says it is catching up, with the last good time and Refresh", async () => {
  const onRetry = vi.fn();
  render(<StaleNotice offline={false} catchingUp updatedAt={new Date(2026, 11, 13, 12, 31)} onRetry={onRetry} retrying={false} />);
  const note = screen.getByRole("status");
  expect(note.textContent).toContain("Catching up with the board.");
  expect(note.textContent).toContain("Updated 12:31");
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});
