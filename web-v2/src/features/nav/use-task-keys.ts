import { useEffect } from "react";

/** Only from the page itself or from inside the task list, never from another control. */
function fromTaskList(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement) || target === document.body) return true;
  return target.closest("[data-pane='tasks']") !== null;
}

function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

/**
 * j and k move through the task rows that are on screen, in order, skipping collapsed groups.
 * Ignored while typing, from another control, with a modifier held, while a dialog is open, and while
 * the task list is hidden (a phone showing another column).
 */
export function useTaskKeys(selectedId: string | null, onSelect: (id: string) => void): void {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "j" && event.key !== "k") return;
      if (event.metaKey || event.ctrlKey || event.altKey || typing(event.target) || !fromTaskList(event.target)) return;
      const list = document.querySelector("[data-pane='tasks']");
      if (list === null || getComputedStyle(list).display === "none") return;
      if (document.querySelector("[role='dialog'], [role='menu']") !== null) return;
      const rows = [...document.querySelectorAll<HTMLElement>("a[data-task]")].filter((row) => row.closest("[hidden]") === null);
      const ids = rows.map((row) => row.dataset.task ?? "");
      if (ids.length === 0) return;
      const at = selectedId === null ? -1 : ids.indexOf(selectedId);
      const next = Math.max(0, Math.min(ids.length - 1, at + (event.key === "j" ? 1 : -1)));
      const id = ids[next];
      if (id === undefined) return;
      event.preventDefault();
      onSelect(id);
      rows[next]?.scrollIntoView?.({ block: "nearest" });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedId, onSelect]);
}
