// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { act } from "@testing-library/react";
import { ContentSkeleton, EmptyBoard, ErrorPage, NoBoards, StaleNotice } from "./states";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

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

const README = readFileSync(resolve(__dirname, "../../../README.md"), "utf8");

it("an empty board gives the sentence to paste into Claude Code, in the README's words", async () => {
  const user = userEvent.setup();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  render(<EmptyBoard board="demo" />);
  expect(screen.getByRole("heading", { level: 1, name: "Open your first task" })).toBeTruthy();
  const sentence = screen.getByText(/^Use the agent-board skill\./).textContent ?? "";
  expect(sentence).toContain("Join channel demo as lead");
  expect(README).toContain(`> ${sentence}\n`);
  expect(screen.getByText(/Give Claude Code this instruction first/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Copy the instruction" }));
  expect(writeText).toHaveBeenCalledWith(sentence);
  expect(screen.getByRole("status").textContent).toBe("Copied");
});

it("an empty board names its own channel, and shows no command that the owner cannot run", () => {
  render(<EmptyBoard board="web-2" />);
  expect(screen.getByText(/Join channel web-2 as lead and create team docs\./)).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/board task|brief\.md/);
});

it("puts a channel name with spaces in quotes, so that the sentence stays clear", () => {
  render(<EmptyBoard board="Release Train" />);
  expect(screen.getByText(/Join channel "Release Train" as lead/)).toBeTruthy();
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

it("no project yet: gives the owner the README's command, says what comes before it, and refreshes", async () => {
  const user = userEvent.setup();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  const onRefresh = vi.fn();
  render(<NoBoards onRefresh={onRefresh} />);
  expect(screen.getByRole("heading", { level: 1, name: "No project yet" })).toBeTruthy();
  const command = "board init --channel demo --branch demo-work --create-branch";
  expect(screen.getByText(command)).toBeTruthy();
  expect(README).toContain(command);
  // Without the committed gate files the command is refused.
  expect(screen.getByText(/commit the gate files as step 3 of the README shows/)).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/lead/i);
  await user.click(screen.getByRole("button", { name: "Copy the command" }));
  expect(writeText).toHaveBeenCalledWith(command);
  await user.click(screen.getByRole("button", { name: "Refresh" }));
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

it("says when the copy did not work", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
  render(<NoBoards onRefresh={() => {}} />);
  await user.click(screen.getByRole("button", { name: "Copy the command" }));
  expect(screen.getByRole("status").textContent).toBe("Could not copy. Select the text.");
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
