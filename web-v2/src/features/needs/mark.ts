import { createContext, useContext, useEffect, useRef, type RefObject } from "react";

/** The anchor in the page's address: what a row of the side list, or a link, points to. */
export const Pointed = createContext("");

/** Brings it on the screen and moves the reader there, so that the next Tab is its first control. */
function show(node: HTMLElement): void {
  // A whole section can be taller than the window: its heading is what has to be seen.
  (node.querySelector("h2") ?? node).scrollIntoView?.({ block: "nearest" });
  node.focus({ preventScroll: true });
}

/** For a click on a link whose address may be open already: then nothing changes, and it leads there all the same. */
export function showAnchor(anchor: string): void {
  const node = document.getElementById(anchor);
  if (node !== null) show(node);
}

/** What the element with this anchor needs, to be marked while the address points to it. */
export function useMark<T extends HTMLElement>(anchor: string): {
  ref: RefObject<T | null>; id: string; tabIndex: number; "data-marked"?: ""; "aria-current"?: "true";
} {
  const ref = useRef<T>(null);
  const marked = useContext(Pointed) === anchor;
  useEffect(() => { if (marked && ref.current !== null) show(ref.current); }, [marked]);
  return { ref, id: anchor, tabIndex: -1, ...(marked ? { "data-marked": "", "aria-current": "true" } as const : {}) };
}
