import { useLayoutEffect, type RefObject } from "react";

const FOCUSABLE = "a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex='-1'])";

/**
 * Takes what a clipped box hides out of reach. The box clips itself by whole lines in CSS; while
 * `active`, every element whose top lies at or below the box's bottom edge becomes `inert`, so it
 * leaves the tab order and the accessibility tree. Partly visible elements stay usable. Without
 * layout to measure (a zero-height box), every focusable element inside is taken out instead.
 * Marks follow resizes, node changes and text edits, and are removed when the box opens or unmounts.
 */
export function useClipped(ref: RefObject<HTMLElement | null>, active: boolean, content: unknown): void {
  useLayoutEffect(() => {
    const box = ref.current;
    if (box === null || !active) return;
    const marked: Element[] = [];
    const clear = () => {
      for (const element of marked.splice(0)) {
        element.removeAttribute("inert");
        element.removeAttribute("aria-hidden");
      }
    };
    const mark = () => {
      clear();
      const edge = box.getBoundingClientRect();
      const measured = edge.height > 0;
      let covered: Element | null = null;
      for (const element of box.querySelectorAll("*")) {
        if (covered?.contains(element) || element.hasAttribute("aria-hidden")) continue;
        const hidden = measured ? element.getBoundingClientRect().top >= edge.bottom - 0.5 : element.matches(FOCUSABLE);
        if (!hidden) continue;
        // Inert takes it out of the tab order and the accessibility tree; aria-hidden says so to older readers.
        element.setAttribute("inert", "");
        element.setAttribute("aria-hidden", "true");
        marked.push(element);
        covered = element;
      }
    };
    mark();
    // A new width rewraps the lines; new nodes and in-place text edits move what sits below the edge.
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
