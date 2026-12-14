import { useEffect } from "react";
import { paletteKeys } from "../palette/shortcuts";

function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

/** Rows a person can see: not inside `[hidden]`, and not inside a column the layout hides (the phone lane). */
function visibleRows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>("[data-nav-row]")].filter((row) => {
    if (row.closest("[hidden]") !== null) return false;
    const column = row.closest<HTMLElement>("[data-column]");
    return column === null || getComputedStyle(column).display !== "none";
  });
}

/**
 * List keys for the owner page. `j` and `k` move focus through the visible rows (`[data-nav-row]`: lane rows,
 * All tasks rows), starting from the open task's row; Enter on a focused row opens it, as on any link. `/`
 * opens the command palette in the owner shell or focuses the view's search field.
 * Ignored while typing, with a modifier held, and while a dialog or menu is open.
 */
export function useRowKeys({ onSearch, preferPalette = false }: { onSearch?: () => void; preferPalette?: boolean } = {}): void {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "j" && event.key !== "k" && event.key !== paletteKeys.open.key) return;
      if (event.metaKey || event.ctrlKey || event.altKey || typing(event.target)) return;
      if (document.querySelector("[role='dialog'], [role='menu']") !== null) return;
      if (event.key === paletteKeys.open.key) {
        const field = preferPalette ? null : document.querySelector<HTMLElement>("[data-search-input]");
        if (field === null && onSearch === undefined) return;
        event.preventDefault();
        if (field !== null) field.focus();
        else onSearch?.();
        return;
      }
      const rows = visibleRows();
      if (rows.length === 0) return;
      const active = document.activeElement;
      let at = rows.findIndex((row) => row === active);
      if (at === -1) at = rows.findIndex((row) => row.getAttribute("aria-current") === "true");
      const next = at === -1 ? 0 : Math.max(0, Math.min(rows.length - 1, at + (event.key === "j" ? 1 : -1)));
      event.preventDefault();
      rows[next]?.focus();
      rows[next]?.scrollIntoView?.({ block: "nearest" });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onSearch, preferPalette]);
}
