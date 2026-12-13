// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it } from "vitest";
import { AppShell } from "./app-shell";
import { CommandMenu } from "./command-menu";
import { ThemeToggle } from "./theme-toggle";
import { WordReveal } from "./word-reveal";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs";

beforeEach(() => {
  localStorage.clear();
  window.matchMedia = (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
  });
});

afterEach(() => {
  cleanup();
});

it("selects the highlighted task when Enter is pressed", async () => {
  const user = userEvent.setup();
  render(<CommandMenu />);
  await user.click(screen.getByRole("button", { name: "Jump" }));
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "gallery");
  await user.keyboard("{Enter}");
  expect(screen.getByText("Opened T78")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("closes on Escape and keeps Tab inside the dialog", async () => {
  const user = userEvent.setup();
  render(<CommandMenu />);
  await user.click(screen.getByRole("button", { name: "Jump" }));
  const dialog = screen.getByRole("dialog", { name: "Jump" });
  const last = dialog.querySelectorAll("button");
  last[last.length - 1]?.focus();
  await user.tab();
  expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Filter tasks" }));
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Jump" }));
});

function renderShell(): ReturnType<typeof render> {
  return render(
    <AppShell
      left={({ collapsed, toggle }) => (
        <button type="button" onClick={toggle}>{collapsed ? "Expand" : "Collapse"}</button>
      )}
      centre={<p>centre</p>}
      right={<p>right</p>}
      pane="tasks"
    />,
  );
}

const layout = (): HTMLElement => document.querySelector(".layout") as HTMLElement;
const centreWidth = (): string => layout().style.getPropertyValue("--centre-w");

it("folds the rail with the button and Command-B, and remembers it", async () => {
  const user = userEvent.setup();
  const { unmount } = renderShell();
  expect(layout().getAttribute("data-rail")).toBe("open");
  await user.click(screen.getByRole("button", { name: "Collapse" }));
  expect(layout().getAttribute("data-rail")).toBe("closed");
  await user.keyboard("{Meta>}b{/Meta}");
  expect(layout().getAttribute("data-rail")).toBe("open");
  await user.keyboard("{Control>}b{/Control}");
  expect(layout().getAttribute("data-rail")).toBe("closed");
  unmount();
  renderShell();
  expect(layout().getAttribute("data-rail")).toBe("closed");
});

it("resizes the centre column by keyboard in whole steps and remembers it", async () => {
  const user = userEvent.setup();
  const { unmount } = renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  expect(bar.getAttribute("aria-valuenow")).toBe("364");
  bar.focus();
  await user.keyboard("{ArrowRight}");
  expect(bar.getAttribute("aria-valuenow")).toBe("380");
  expect(centreWidth()).toBe("380px");
  await user.keyboard("{End}");
  expect(centreWidth()).toBe("640px");
  await user.keyboard("{Home}");
  expect(centreWidth()).toBe("300px");
  await user.keyboard("{ArrowRight}{ArrowRight}");
  unmount();
  renderShell();
  expect(centreWidth()).toBe("332px");
});

it("follows the pointer to the pixel, not in steps", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 137, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("401px");
  fireEvent.pointerMove(bar, { clientX: 141, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("405px");
  fireEvent.pointerUp(bar, { clientX: 141, pointerId: 1 });
  expect(localStorage.getItem("ab-centre")).toBe("405");
});

it("gives the width back when the pointer is cancelled mid-resize", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 160, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("424px");
  fireEvent.pointerCancel(bar, { pointerId: 1 });
  expect(centreWidth()).toBe("364px");
  fireEvent.pointerMove(bar, { clientX: 220, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("364px");
  expect(localStorage.getItem("ab-centre")).toBeNull();
});

it("clamps what the pointer and the stored value can write to the CSS variable", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 99999, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("640px");
  fireEvent.pointerMove(bar, { clientX: -99999, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("300px");
  fireEvent.pointerUp(bar, { clientX: -99999, pointerId: 1 });
  cleanup();
  localStorage.setItem("ab-centre", "99999");
  renderShell();
  expect(centreWidth()).toBe("640px");
  cleanup();
  localStorage.setItem("ab-centre", "<script>");
  renderShell();
  expect(centreWidth()).toBe("364px");
});

it("ignores another pointer while one is dragging", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerDown(bar, { clientX: 500, pointerId: 2, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 400, pointerId: 2, buttons: 1 });
  expect(centreWidth()).toBe("364px");
  fireEvent.pointerCancel(bar, { pointerId: 2 });
  fireEvent.pointerMove(bar, { clientX: 120, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("384px");
  fireEvent.pointerUp(bar, { clientX: 400, pointerId: 2 });
  expect(localStorage.getItem("ab-centre")).toBeNull();
  fireEvent.pointerUp(bar, { clientX: 120, pointerId: 1 });
  expect(localStorage.getItem("ab-centre")).toBe("384");
});

it("rolls back, and does not store, when the button is lost mid-drag", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 160, pointerId: 1, buttons: 1 });
  expect(centreWidth()).toBe("424px");
  fireEvent.pointerMove(bar, { clientX: 170, pointerId: 1, buttons: 0 });
  expect(centreWidth()).toBe("364px");
  expect(localStorage.getItem("ab-centre")).toBeNull();
});

it("stops resizing when the button was released out of sight", () => {
  renderShell();
  const bar = screen.getByRole("separator", { name: "Resize task list" });
  fireEvent.pointerDown(bar, { clientX: 100, pointerId: 1, buttons: 1 });
  fireEvent.pointerMove(bar, { clientX: 120, pointerId: 1, buttons: 0 });
  expect(centreWidth()).toBe("364px");
});

it("moves tabs with the arrow keys, Home, and End", async () => {
  const user = userEvent.setup();
  render(
    <Tabs defaultValue="workspace">
      <TabsList label="Views">
        <TabsTrigger value="workspace">workspace</TabsTrigger>
        <TabsTrigger value="dashboard">dashboard</TabsTrigger>
        <TabsTrigger value="agents">agents</TabsTrigger>
      </TabsList>
      <TabsContent value="workspace">Showing workspace</TabsContent>
      <TabsContent value="dashboard">Showing dashboard</TabsContent>
      <TabsContent value="agents">Showing agents</TabsContent>
    </Tabs>,
  );
  screen.getByRole("tab", { name: "workspace" }).focus();
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tab", { name: "dashboard" }).getAttribute("aria-selected")).toBe("true");
  await user.keyboard("{End}");
  expect(screen.getByRole("tab", { name: "agents" }).getAttribute("aria-selected")).toBe("true");
  await user.keyboard("{Home}");
  expect(screen.getByRole("tab", { name: "workspace" }).getAttribute("aria-selected")).toBe("true");
});

it("shows the rest of a live post on click and on a key", async () => {
  const user = userEvent.setup();
  render(<WordReveal text="one two three four" live />);
  const post = screen.getByTestId("live-reveal");
  expect(post.textContent).not.toContain("four");
  await user.click(post);
  expect(post.textContent).toContain("four");
  cleanup();
  render(<WordReveal text="one two three four" live />);
  const again = screen.getByTestId("live-reveal");
  again.focus();
  await user.keyboard("x");
  expect(again.textContent).toContain("four");
});

it("lists tasks and agents, filters across both and reports the chosen item", async () => {
  const user = userEvent.setup();
  const chosen: string[] = [];
  render(
    <CommandMenu
      label="Search tasks and agents"
      triggerText="Search or jump to"
      items={[
        { id: "T71", title: "Bind the window", kind: "task" },
        { id: "codex-a", title: "codex-a", kind: "agent" },
      ]}
      onChoose={(item) => chosen.push(`${item.kind}:${item.id}`)}
    />,
  );
  await user.keyboard("{Meta>}k{/Meta}");
  expect(screen.getByRole("dialog", { name: "Search tasks and agents" })).toBeTruthy();
  expect(screen.getAllByRole("option")).toHaveLength(2);
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "codex");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  await user.keyboard("{Enter}");
  expect(chosen).toEqual(["agent:codex-a"]);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("keeps Tab inside the dialog from the only tabbable control", async () => {
  const user = userEvent.setup();
  render(<CommandMenu />);
  await user.click(screen.getByRole("button", { name: "Jump" }));
  const input = screen.getByRole("textbox", { name: "Filter tasks" });
  expect(document.activeElement).toBe(input);
  await user.tab();
  expect(document.activeElement).toBe(input);
  await user.tab({ shift: true });
  expect(document.activeElement).toBe(input);
});

it("draws System in the theme switch as the mock's half-filled circle", () => {
  render(<ThemeToggle />);
  const icon = screen.getByRole("button", { name: "System" }).querySelector("svg") as SVGElement;
  expect(icon.querySelector("circle")).not.toBeNull();
  expect(icon.querySelector("path[fill='currentColor']")).not.toBeNull();
});
