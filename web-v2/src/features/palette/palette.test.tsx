// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { CommandMenu, type CommandItem } from "../../components/command-menu";
import { ThemeToggle } from "../../components/theme-toggle";
import { createFixtureAdapter, DataProvider, type PendingItem, type PendingPage } from "../../data";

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

it("focuses search when the board finishes loading with the palette open", async () => {
  const user = userEvent.setup();
  const adapter = createFixtureAdapter();
  const menu = (board?: string) => <DataProvider adapter={adapter}><CommandMenu items={[]} board={board} /></DataProvider>;
  const { rerender } = render(menu());
  await user.click(screen.getByRole("button", { name: "Jump" }));
  expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Filter tasks" }));
  rerender(menu("web"));
  expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Filter tasks" }));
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
  expect(write).toHaveBeenCalledWith("Ship it");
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
  expect(write).toHaveBeenCalledWith("Use the smaller change");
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
