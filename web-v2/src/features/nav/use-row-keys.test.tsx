// @vitest-environment happy-dom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useRowKeys } from "./use-row-keys";

function Rows({ onSearch, current = null, input = false, preferPalette = false }: { onSearch?: () => void; current?: string | null; input?: boolean; preferPalette?: boolean }) {
  useRowKeys({ onSearch, preferPalette });
  return (
    <div>
      {input ? <input aria-label="Filter" data-search-input="" /> : null}
      <input aria-label="Note" />
      <a href="/tasks/T1" data-nav-row="" aria-current={current === "T1" ? "true" : undefined}>One</a>
      <div hidden>
        <a href="/tasks/T9" data-nav-row="">Hidden</a>
      </div>
      <a href="/tasks/T2" data-nav-row="" aria-current={current === "T2" ? "true" : undefined}>Two</a>
      <a href="/tasks/T3" data-nav-row="">Three</a>
    </div>
  );
}

const focused = () => document.activeElement?.textContent;

beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(cleanup);

it("j and k move focus through the visible rows, skipping hidden ones, and stop at the ends", async () => {
  const user = userEvent.setup();
  render(<Rows />);
  await user.keyboard("j");
  expect(focused()).toBe("One");
  await user.keyboard("j");
  expect(focused()).toBe("Two");
  await user.keyboard("jj");
  expect(focused()).toBe("Three");
  await user.keyboard("kkkk");
  expect(focused()).toBe("One");
});

it("starts from the open task's row", async () => {
  const user = userEvent.setup();
  render(<Rows current="T2" />);
  await user.keyboard("j");
  expect(focused()).toBe("Three");
});

it("Enter on a focused row opens it", async () => {
  const user = userEvent.setup();
  const opened = vi.fn((event: MouseEvent) => event.preventDefault());
  render(<Rows />);
  document.addEventListener("click", opened);
  await user.keyboard("jj{Enter}");
  expect(opened).toHaveBeenCalledTimes(1);
  expect((opened.mock.calls[0]![0].target as HTMLElement).textContent).toBe("Two");
  document.removeEventListener("click", opened);
});

it("is ignored while typing, with a modifier held, and while a dialog or menu is open", async () => {
  const user = userEvent.setup();
  render(<Rows />);
  await user.click(screen.getByRole("textbox", { name: "Note" }));
  await user.keyboard("j");
  expect(focused()).toBe("");
  (document.activeElement as HTMLElement).blur();
  await user.keyboard("{Control>}j{/Control}");
  expect(document.activeElement).toBe(document.body);
  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  document.body.append(dialog);
  await user.keyboard("j");
  expect(document.activeElement).toBe(document.body);
  dialog.remove();
});

it("/ focuses the view's search field when there is one, else opens search", async () => {
  const user = userEvent.setup();
  const onSearch = vi.fn();
  const { unmount } = render(<Rows onSearch={onSearch} />);
  await user.keyboard("/");
  expect(onSearch).toHaveBeenCalledTimes(1);
  unmount();
  render(<Rows onSearch={onSearch} input />);
  await user.keyboard("/");
  expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Filter" }));
  expect(onSearch).toHaveBeenCalledTimes(1);
});


it("opens the command palette on slash when the owner shell reserves that key", async () => {
  const user = userEvent.setup();
  const onSearch = vi.fn();
  render(<Rows input preferPalette onSearch={onSearch} />);
  await user.keyboard("/");
  expect(onSearch).toHaveBeenCalledOnce();
  const field = screen.getByRole("textbox", { name: "Filter" });
  await user.click(field);
  await user.keyboard("/");
  expect(onSearch).toHaveBeenCalledOnce();
  expect((field as HTMLInputElement).value).toBe("/");
});
