// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { BoardChoices, BoardSwitcher } from "./board-switcher";

afterEach(cleanup);

it("names each board's lead in muted text, never in the agent's identity colour", async () => {
  const boards = [{ id: "agent-board", label: "agent-board", lead: "claude-lead", needs_you: { count: 0, capped: false } }];
  render(<BoardSwitcher boards={boards} current={boards[0]!} onBoard={() => undefined} />);
  await userEvent.click(screen.getByRole("button", { name: "Board: agent-board" }));
  const item = within(screen.getByRole("menu", { name: "Boards" })).getByRole("menuitemradio");
  expect(within(item).getByText("claude-lead").className).toBe("ln-lead-name");
  expect(item.querySelector(".agent-name, [class*='ac-']")).toBeNull();
});

it("BoardChoices lists the boards as plain buttons, marks the current one, and chooses another", async () => {
  const boards = [{ id: "a", label: "Alpha", lead: "lead-a", needs_you: { count: 0, capped: false } }, { id: "b", label: "Beta", lead: "lead-b", needs_you: { count: 0, capped: false } }];
  const onBoard = vi.fn();
  render(<BoardChoices boards={boards} current="a" onBoard={onBoard} />);
  const group = screen.getByRole("group", { name: "Boards" });
  expect(within(group).getByRole("button", { name: /Alpha/ }).getAttribute("aria-pressed")).toBe("true");
  expect(within(group).getByRole("button", { name: /Beta/ }).getAttribute("aria-pressed")).toBe("false");
  await userEvent.click(within(group).getByRole("button", { name: /Beta/ }));
  expect(onBoard).toHaveBeenCalledWith("b");
});
