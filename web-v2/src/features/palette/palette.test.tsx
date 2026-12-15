// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../../app/app";
import { CommandMenu, type CommandItem } from "../../components/command-menu";
import { ThemeToggle } from "../../components/theme-toggle";
import { createFixtureAdapter, DataProvider, type PendingItem, type PendingPage } from "../../data";
import { agentHue } from "../../lib/agent-colour";
import { parseAllTasksSearch } from "../all-tasks/query";

const sha = "b".repeat(40);
const decision: PendingItem = {
  board: "web", id: "D-1", kind: "decision.ask", question: "Ship the fold?\n\n[Decision appendix](https://example.invalid/appendix)",
  thread_id: "T71", event_id: "e-12", asked_at: "2026-12-14T12:00:00Z",
};
const question: PendingItem = { ...decision, id: "Q-2", kind: "question.ask", question: "What do you suggest?" };

function mount(onFilter = vi.fn(), pending?: Promise<PendingPage>, items: CommandItem[] = [], onChoose?: (item: CommandItem) => void) {
  const adapter = createFixtureAdapter();
  const task = adapter.taskDetail;
  adapter.pending = async () => pending ?? { items: [decision, question], next_cursor: null };
  adapter.taskDetail = async (id) => ({
    ...await task(id),
    state: "done",
    merged_commit: sha,
    open_decisions: [{ decision_id: "D-1", event_id: "e-12", options: ["Ship it", "Wait"], question: decision.question, recommendation: "Ship it" }],
  });
  render(
    <DataProvider adapter={adapter}>
      <ThemeToggle />
      <CommandMenu items={items} board="web" taskId="T71" onFilter={onFilter} onChoose={onChoose} />
    </DataProvider>,
  );
  return onFilter;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete document.documentElement.dataset.theme;
  document.documentElement.classList.remove("dark");
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});

async function search(user: ReturnType<typeof userEvent.setup>, term: string) {
  await user.click(screen.getByRole("button", { name: "Jump" }));
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), term);
}

it("previews and copies the full recorded SHA with a toast", async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  mount();
  await search(user, "copy full");
  await screen.findByRole("option", { name: /Copy full SHA/ });
  expect(within(screen.getByRole("region", { name: "Action preview" })).getByText(sha)).toBeTruthy();
  expect(write).not.toHaveBeenCalled();
  await user.keyboard("{Enter}");
  expect(write).toHaveBeenCalledOnce();
  expect(write).toHaveBeenCalledWith(sha);
  expect(await screen.findByText("Full SHA copied")).toBeTruthy();
});

it("uses the new Backlog scope when the filter action runs", async () => {
  const user = userEvent.setup();
  const filter = mount();
  await search(user, "backlog");
  await user.keyboard("{Enter}");
  expect(filter).toHaveBeenCalledWith("backlog", undefined);
});

it("keeps the agent colour on its jump row", async () => {
  const user = userEvent.setup();
  mount(vi.fn(), undefined, [{ kind: "agent", id: "studio-lead", title: "studio-lead" }]);
  await search(user, "studio");
  const row = screen.getByRole("option", { name: /Open agent/ });
  const name = row.querySelector(".palette-label");
  expect(name?.classList.contains("agent-name")).toBe(true);
  expect(name?.classList.contains(agentHue("studio-lead"))).toBe(true);
});

it("retains the search and focus when the board finishes loading with the palette open", async () => {
  const user = userEvent.setup();
  const adapter = createFixtureAdapter();
  const menu = (board?: string) => <DataProvider adapter={adapter}><CommandMenu items={[]} board={board} /></DataProvider>;
  const { rerender } = render(menu());
  await search(user, "backlog");
  expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Filter tasks" }));
  rerender(menu("web"));
  const input = screen.getByRole<HTMLInputElement>("textbox", { name: "Filter tasks" });
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe("backlog");
  expect(screen.getByRole("option", { name: /Backlog/ })).toBeTruthy();
});

it("keeps slash on the All tasks field", async () => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/all?board=web#old-row");
  render(<DataProvider adapter={createFixtureAdapter()}><App /></DataProvider>);
  const field = await screen.findByRole("searchbox", { name: "Filter tasks" });
  await user.keyboard("/");
  expect(document.activeElement).toBe(field);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("clears a stale anchor when opening a scoped task list from the palette", async () => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/all?board=web#old-row");
  render(<DataProvider adapter={createFixtureAdapter()}><App /></DataProvider>);
  await screen.findByRole("searchbox", { name: "Filter tasks" });
  await user.keyboard("{Meta>}k{/Meta}");
  await user.type(screen.getByRole("textbox", { name: "Filter tasks" }), "backlog");
  await user.keyboard("{Enter}");
  expect(window.location.hash).toBe("");
  expect(new URLSearchParams(window.location.search).get("board")).toBe("web");
  expect(parseAllTasksSearch(window.location.search)).toEqual({ group: "backlog", q: "", sort: "updated" });
});

it("leaves Ctrl-K to the reply field", async () => {
  const user = userEvent.setup();
  mount();
  await search(user, "suggest");
  await screen.findByRole("option", { name: /suggest/ });
  await user.keyboard("{Enter}");
  await user.type(screen.getByRole("textbox", { name: "Reply" }), "Use the smaller change");
  await user.keyboard("{Control>}k{/Control}");
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Reply" }).value).toBe("Use the smaller change");
});

it("takes Escape back to the commands first and keeps the reply", async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  mount();
  await search(user, "suggest");
  await screen.findByRole("option", { name: /suggest/ });
  await user.keyboard("{Enter}");
  await user.type(screen.getByRole("textbox", { name: "Reply" }), "Use the smaller change");
  await user.keyboard("{Escape}");
  const searchBox = screen.getByRole<HTMLInputElement>("textbox", { name: "Filter tasks" });
  expect(searchBox.value).toBe("suggest");
  expect(document.activeElement).toBe(searchBox);
  await user.keyboard("{Enter}");
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Reply" }).value).toBe("Use the smaller change");
  await user.click(screen.getByRole("button", { name: "Copy answer" }));
  expect(write).toHaveBeenCalledWith("Answer Q-2: Use the smaller change");
});

it("announces match counts and copy results from existing live regions", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  mount();
  const toast = screen.getByRole("status");
  await search(user, "no such command");
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByRole("status").textContent).toBe("0 matches");
  expect(dialog.querySelector("[role=listbox] [role=status]")).toBeNull();
  const field = screen.getByRole("textbox", { name: "Filter tasks" });
  await user.clear(field);
  await user.type(field, "copy full");
  await screen.findByRole("option", { name: /Copy full SHA/ });
  expect(within(dialog).getByRole("status").textContent).toBe("1 match");
  await user.keyboard("{Enter}");
  expect(screen.getByRole("status")).toBe(toast);
  expect(toast.textContent).toBe("Full SHA copied");
});

it("opens a fresh relay with the question expandable and its Markdown rendered", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(120);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(60);
  mount();
  await search(user, "copy full");
  await screen.findByRole("option", { name: /Copy full SHA/ });
  await user.keyboard("{Enter}");
  await screen.findByText("Full SHA copied");

  await search(user, "ship");
  expect(screen.queryByText("Full SHA copied")).toBeNull();
  await user.keyboard("{Enter}");
  const expand = screen.getByRole("button", { name: "Show full question" });
  expect(expand.getAttribute("aria-expanded")).toBe("false");
  await user.click(expand);
  expect(expand.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByRole("link", { name: /Decision appendix/ }).getAttribute("href")).toBe("https://example.invalid/appendix");
});

it("copies a decision option for relay only after selection and confirmation", async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  mount();
  await search(user, "ship");
  await screen.findByRole("option", { name: /Ship the fold/ });
  expect(screen.getByText("Copy an answer to relay to the coordinator.")).toBeTruthy();
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("radio", { name: "Ship it" }));
  expect(write).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Copy answer" }));
  expect(write).toHaveBeenCalledWith("Answer D-1: Ship it");
  expect(await screen.findByText("Copied to relay to the coordinator")).toBeTruthy();

  await search(user, "ship");
  expect(await screen.findByRole("option", { name: /Ship the fold/ })).toBeTruthy();
});

it("keeps a typed question reply when clipboard permission is denied", async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
  mount();
  await search(user, "suggest");
  await screen.findByRole("option", { name: /suggest/ });
  await user.keyboard("{Enter}");
  const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Reply" });
  await user.type(input, "Use the smaller change");
  await user.click(screen.getByRole("button", { name: "Copy answer" }));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Could not copy"));
  expect(write).toHaveBeenCalledWith("Answer Q-2: Use the smaller change");
  expect(input.value).toBe("Use the smaller change");
});

it("wraps arrow keys between matches and updates the current theme", async () => {
  const user = userEvent.setup();
  mount();
  await search(user, "theme");
  const rows = screen.getAllByRole("option");
  expect(rows).toHaveLength(3);
  await user.keyboard("{ArrowUp}");
  expect(rows[2]?.getAttribute("aria-selected")).toBe("true");
  await user.keyboard("{ArrowDown}{ArrowDown}{Enter}");
  expect(localStorage.getItem("ab-theme")).toBe("dark");
  expect(screen.getByRole("button", { name: "Dark", pressed: true })).toBeTruthy();
});


it("keeps a highlighted action selected when pending work finishes loading", async () => {
  const user = userEvent.setup();
  let deliver!: (page: PendingPage) => void;
  const pending = new Promise<PendingPage>((resolve) => { deliver = resolve; });
  mount(vi.fn(), pending);
  await user.click(screen.getByRole("button", { name: "Jump" }));
  const backlog = screen.getByRole("option", { name: /Backlog/ });
  fireEvent.pointerMove(backlog);
  expect(backlog.getAttribute("aria-selected")).toBe("true");

  await act(async () => deliver({ items: [decision], next_cursor: null }));
  expect(await screen.findByRole("option", { name: /Ship the fold/ })).toBeTruthy();
  expect(backlog.getAttribute("aria-selected")).toBe("true");
});


it("an exact task ID selects the jump even when a pending decision names the same task", async () => {
  const user = userEvent.setup();
  const choose = vi.fn();
  const task: CommandItem = { id: "T71", title: "Fold long briefs", kind: "task" };
  mount(vi.fn(), undefined, [task], choose);
  await search(user, "T71");
  await screen.findByRole("option", { name: /Ship the fold/ });
  await user.keyboard("{Enter}");
  expect(choose).toHaveBeenCalledWith(task);
});
