// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, render, screen } from "@testing-library/react";
import { StoppedLine } from "../components/stopped";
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
  render(<StaleNotice updatedAt={new Date(2026, 11, 13, 12, 31)} onRetry={onRetry} retrying={false} />);
  const note = screen.getByRole("status");
  expect(note.textContent).toContain("Could not refresh");
  expect(note.textContent).toContain("Updated 12:31");
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it("a stopped board says so; with no good update yet it names none; a retry in flight ignores presses", async () => {
  const onRetry = vi.fn();
  render(<StoppedLine readAt={null} onRetry={onRetry} retrying />);
  expect(screen.getAllByRole("status")[0]?.textContent).toBe("The board does not answer. Start it in your terminal:");
  expect(document.body.textContent).not.toContain("This page is from");
  const button = screen.getByRole("button", { name: "Retrying…" });
  expect(button.getAttribute("aria-disabled")).toBe("true");
  await userEvent.click(button);
  expect(onRetry).not.toHaveBeenCalled();
});

const README = readFileSync(resolve(__dirname, "../../../README.md"), "utf8");

const boxes = () => screen.getAllByText(/^Use the agent-board skill\./).map((node) => node.textContent ?? "");

/** Holds the page to the README. There the lead has already joined with its invitation; an empty board gave none, so the page says it. */
function expectReadmeInstructions(claude: string, codex: string, channel: string) {
  const joins = `Use the agent-board skill. Join channel ${channel} as lead and create team docs.`;
  expect(claude.slice(0, joins.length)).toBe(joins);
  expect(README).toContain(`> Create team docs.${claude.slice(joins.length)}\n`);
  expect(codex).toContain(`Join channel ${channel} as a builder on team docs`);
  expect(README).toContain(`> ${codex.replace(`Join channel ${channel} as`, "Join channel demo as")}\n`);
}

it("an empty board gives both README instructions, first for Claude Code, then for Codex", async () => {
  const user = userEvent.setup();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  render(<EmptyBoard board="demo" />);
  expect(screen.getByRole("heading", { level: 1, name: "Open your first task" })).toBeTruthy();
  const [claude, codex, ...rest] = boxes();
  expect(rest).toEqual([]);
  expectReadmeInstructions(claude, codex, "demo");
  expect(screen.getByText(/Claude Code, Codex, Grok Build or OpenCode/)).toBeTruthy();
  expect(screen.getByText(/Give Claude Code this instruction first/)).toBeTruthy();
  expect(screen.getByText("Once Claude has created the team, give Codex this.")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Copy the instruction for Claude Code" }));
  expect(writeText).toHaveBeenLastCalledWith(claude);
  await user.click(screen.getByRole("button", { name: "Copy the instruction for Codex" }));
  expect(writeText).toHaveBeenLastCalledWith(codex);
});

it.each([["web-2", "web-2"], ["Release Train", '"Release Train"']])("sends both agents to the channel on the page: %s", (board, named) => {
  render(<EmptyBoard board={board} />);
  const [claude, codex, ...rest] = boxes();
  expect(rest).toEqual([]);
  expectReadmeInstructions(claude, codex, named);
  expect(document.body.textContent).not.toMatch(/demo|README has|board task|brief\.md/);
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
  const command = "board init";
  expect(screen.getByText(command)).toBeTruthy();
  const setup = README.split("3. **Set up your project")[1].split("```bash\n")[1].split("```")[0];
  expect(setup).toContain(command);
  expect(setup).not.toContain("board init --channel");
  expect(screen.getByText(/run this in your own terminal as step 3 of the README shows/)).toBeTruthy();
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
  render(<StaleNotice catchingUp updatedAt={new Date(2026, 11, 13, 12, 31)} onRetry={onRetry} retrying={false} />);
  const note = screen.getByRole("status");
  expect(note.textContent).toContain("Catching up with the board.");
  expect(note.textContent).toContain("Updated 12:31");
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});
