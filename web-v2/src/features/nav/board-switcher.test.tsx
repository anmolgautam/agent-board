// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import { BoardSwitcher } from "./board-switcher";

afterEach(cleanup);

it("names each board's lead in muted text, never in the agent's identity colour", async () => {
  const boards = [{ id: "agent-board", label: "agent-board", lead: "claude-lead" }];
  render(<BoardSwitcher boards={boards} current={boards[0]!} onBoard={() => undefined} />);
  await userEvent.click(screen.getByRole("button", { name: "Board: agent-board" }));
  const item = within(screen.getByRole("menu", { name: "Boards" })).getByRole("menuitemradio");
  expect(within(item).getByText("claude-lead").className).toBe("ln-lead-name");
  expect(item.querySelector(".agent-name, [class*='ac-']")).toBeNull();
});
