import { useLayoutEffect, type RefObject } from "react";

/** The next element after `node` in document order, outside it and inside `box`. */
function nextAfter(node: Element, box: Element): Element | null {
  let current: Element | null = node;
  while (current !== null && current !== box) {
    if (current.nextElementSibling !== null) return current.nextElementSibling;
    current = current.parentElement;
  }
  return null;
}

/**
 * A line clamp draws its ellipsis right after the last line it shows. When that line ends a block (a paragraph,
 * a heading, a list item), the ellipsis would follow the block's full stop and read as four dots ("ring.…").
 * While `active`, this marks that block's closing stops (the Markdown renderer's `.markdown-stop`) with `data-cut`,
 * which CSS hides, so the clamp reads "ring…". It measures again on resizes, node changes and text edits, and
 * removes the mark when the box opens or unmounts. Without layout to measure (a zero-height box) it marks nothing.
 */
export function useClampEnd(ref: RefObject<HTMLElement | null>, active: boolean, content: unknown): void {
  useLayoutEffect(() => {
    const box = ref.current;
    if (box === null || !active) return;
    let marked: Element | null = null;
    const clear = () => {
      marked?.removeAttribute("data-cut");
      marked = null;
    };
    const mark = () => {
      clear();
      const edge = box.getBoundingClientRect();
      if (edge.height <= 0) return;
      // The last stop the box shows whole; only its block can end on the clamp's last line.
      const shown = [...box.querySelectorAll(".markdown-stop")].reverse().find((stop) => stop.getBoundingClientRect().bottom <= edge.bottom + 0.5);
      if (shown === undefined) return;
      // The clamp cut right after it: what follows starts on or below the edge (none follows: nothing is cut).
      const next = nextAfter(shown, box);
      if (next === null || next.getBoundingClientRect().top < edge.bottom - 0.5) return;
      shown.setAttribute("data-cut", "");
      marked = shown;
    };
    mark();
    const resized = typeof ResizeObserver === "function" ? new ResizeObserver(mark) : undefined;
    resized?.observe(box);
    const changed = typeof MutationObserver === "function" ? new MutationObserver(mark) : undefined;
    changed?.observe(box, { childList: true, characterData: true, subtree: true });
    return () => {
      resized?.disconnect();
      changed?.disconnect();
      clear();
    };
  }, [ref, active, content]);
}
