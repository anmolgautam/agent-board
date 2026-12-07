// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { parseRoute } from "../../app/router";
import { useWorkspace } from "../../app/shim/fixture-workspace";
import type { Workspace } from "../../app/shim/types";
import { Rail } from "./rail";

function data(space = "all", board = "board"): Workspace {
  let out: Workspace | null = null;
  function Grab(): null {
    out = useWorkspace(board, space).data;
    return null;
  }
  render(<Grab />);
  cleanup();
  if (out === null) throw new Error("no data");
  return out;
}

const setup = (over: Partial<React.ComponentProps<typeof Rail>> = {}) => {
  const props = {
    data: data(),
    route: parseRoute("/tasks/T71", ""),
    collapsed: false,
    onToggle: vi.fn(),
    onSpace: vi.fn(),
    onBoard: vi.fn(),
    ...over,
  };
  render(<Rail {...props} />);
  return props;
};

beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(cleanup);

it("shows the three views as links and marks the current one", () => {
  setup({ route: parseRoute("/dashboard", "") });
  const nav = screen.getByRole("navigation", { name: "Views" });
  expect(within(nav).getByRole("link", { name: "Dashboard" }).getAttribute("aria-current")).toBe("page");
  expect(within(nav).getByRole("link", { name: "Workspace" }).getAttribute("aria-current")).toBeNull();
  expect(within(nav).getByRole("link", { name: "Agents" }).getAttribute("href")).toBe("/agents");
});

it("lists spaces with open counts and an unread dot, and selects one", async () => {
  const props = setup();
  const spaces = screen.getByRole("list", { name: "Spaces" });
  const web = within(spaces).getByRole("button", { name: /web-v2/ });
  expect(within(web).getByText("8")).toBeTruthy();
  expect(within(web).getByLabelText("unread")).toBeTruthy();
  expect(within(spaces).getByRole("button", { name: /^General/ }).querySelector("[aria-label='unread']")).toBeNull();
  expect(within(spaces).getByRole("button", { name: /All spaces/ }).getAttribute("aria-pressed")).toBe("true");
  await userEvent.click(web);
  expect(props.onSpace).toHaveBeenCalledWith("web-v2");
});

it("shows a capped open total as a lower bound, expanded and folded", () => {
  setup({ data: data("all") });
  expect(within(screen.getByRole("list", { name: "Spaces" })).getByRole("button", { name: /^General/ }).textContent).toContain("4+");
  cleanup();
  setup({ collapsed: true });
  expect(screen.getByRole("button", { name: "General, 4+ open" })).toBeTruthy();
});

it("switches board from a menu and closes it on Escape", async () => {
  const user = userEvent.setup();
  const props = setup();
  const trigger = screen.getByRole("button", { name: /Board: board/ });
  expect(trigger.getAttribute("aria-expanded")).toBe("false");
  await user.click(trigger);
  const menu = screen.getByRole("menu", { name: "Boards" });
  expect(within(menu).getAllByRole("menuitemradio")).toHaveLength(2);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  await user.click(trigger);
  await user.click(screen.getByRole("menuitemradio", { name: /claude-dev/ }));
  expect(props.onBoard).toHaveBeenCalledWith("claude-dev");
  expect(screen.queryByRole("menu")).toBeNull();
});

it("lists who is here, who is quiet and how many are inactive", () => {
  setup();
  const who = screen.getByRole("list", { name: "Active agents" });
  expect(within(who).getAllByRole("listitem")).toHaveLength(8);
  expect(within(who).getByText("codex-a").closest("li")?.textContent).toContain("T71");
  expect(screen.getByText("lead")).toBeTruthy();
  expect(screen.getByText("8 active")).toBeTruthy();
  expect(screen.getByRole("list", { name: "Quiet agents" })).toBeTruthy();
  expect(screen.getByText("Inactive").parentElement?.textContent).toContain("16");
});

it("links the owner's pending item to its task", () => {
  setup();
  const link = screen.getByRole("link", { name: /Merge the T71 PR/ });
  expect(link.getAttribute("href")).toBe("/tasks/T71");
  expect(link.textContent).toContain("1 needs you");
});

it("folds to icon buttons and an avatar stack, with the same facts in labels", async () => {
  const props = setup({ collapsed: true });
  expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "web-v2, 8 open, unread" })).toBeTruthy();
  const stack = screen.getByRole("img", { name: "Who is here, 8 active" });
  expect(within(stack).getAllByTitle(/./).length).toBeGreaterThan(0);
  expect(stack.textContent).toContain("+2");
  await userEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
  expect(props.onToggle).toHaveBeenCalled();
});

it("renders agent and task names as text", () => {
  const base = data();
  setup({ data: { ...base, who: [{ ...base.who[0]!, name: "<i>x</i>" }] } });
  expect(document.querySelector("i")).toBeNull();
});
