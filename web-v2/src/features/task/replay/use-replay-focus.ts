import { useLayoutEffect, useRef } from "react";

const THREAD = ".task-thread";

function reducedMotion(): boolean {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Marks the thread row of the step on screen, `data-replay-latest="enter"` when the reader moved
 * forward (it rises in) and `"still"` otherwise, and scrolls it into view when it is off screen.
 * Off while the replay is at its end, so a finished task reads as it always did. A step whose event
 * has no row of its own (a folded status line) marks the newest row instead.
 */
export function useReplayFocus(eventId: string | null, active: boolean, index: number): void {
  const previous = useRef(index);
  useLayoutEffect(() => {
    const forward = index > previous.current;
    previous.current = index;
    if (!active || eventId === null) return;
    const rows = [...document.querySelectorAll<HTMLElement>(`${THREAD} [data-event]`)];
    const latest = rows.find((row) => row.dataset.event === eventId) ?? rows.at(-1);
    if (latest === undefined) return;
    latest.dataset.replayLatest = forward ? "enter" : "still";
    const bar = document.querySelector<HTMLElement>(".task-replay");
    const top = (bar?.getBoundingClientRect().bottom ?? 0) + 16;
    const box = latest.getBoundingClientRect();
    if (box.bottom > window.innerHeight - 80 || box.top < top) latest.scrollIntoView?.({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
    return () => {
      delete latest.dataset.replayLatest;
    };
  }, [eventId, active, index]);
}
