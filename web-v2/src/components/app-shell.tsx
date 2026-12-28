import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { PHONE_QUERY } from "../app/use-narrow";
import {
  CENTRE_MAX,
  CENTRE_MIN,
  CENTRE_STEP,
  centreFromDrag,
  clampCentre,
  readCentre,
  readRail,
  readStored,
  storeChoice,
} from "../shell-size";
import "../features/lane/lane.css";

export type Pane = "tasks" | "workspace" | "board";

export type RailState = { collapsed: boolean; toggle: () => void };

type Props = {
  left: (rail: RailState) => ReactNode;
  centre: ReactNode;
  right: ReactNode;
  /** Which column a phone shows. Desktop shows all three. */
  pane: Pane;
};

/**
 * The three-column shell of the first owner page (rail, task list, selected view). Kept while the
 * component gallery still mounts it; the app mounts `LaneShell` below.
 *
 * Three columns: the rail, the task list and the selected view.
 * The centre width is a pixel value held in the CSS variable `--centre-w` and written through
 * the CSSOM, which the strict content security policy allows. A style attribute it would not.
 */
function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const media = matchMedia(PHONE_QUERY);
    const apply = () => setNarrow(media.matches);
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);
  return narrow;
}

export function AppShell({ left, centre, right, pane }: Props): ReactElement {
  const [open, setOpen] = useState(() => readRail(readStored("ab-rail")));
  const [width, setWidth] = useState(() => readCentre(readStored("ab-centre")));
  const layoutRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ startX: number; start: number; pointerId: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const narrow = useNarrow();

  useLayoutEffect(() => {
    layoutRef.current?.style.setProperty("--centre-w", `${width}px`);
  }, [width]);

  useEffect(() => {
    storeChoice("ab-rail", open ? "open" : "closed");
  }, [open]);

  const toggle = useCallback(() => setOpen((value) => !value), []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        toggle();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [toggle]);

  function commit(next: number): void {
    setWidth(next);
    storeChoice("ab-centre", String(next));
  }

  function endDrag(target: HTMLElement, pointerId: number): void {
    if (typeof target.hasPointerCapture === "function" && target.hasPointerCapture(pointerId)) {
      target.releasePointerCapture(pointerId);
    }
    drag.current = null;
    setDragging(false);
  }

  return (
    <div
      ref={layoutRef}
      className="layout"
      data-rail={open ? "open" : "closed"}
      data-has-splitter=""
    >
      <aside data-pane="board" data-active={pane === "board"} aria-label="Board, spaces and who is here" className="scroll min-w-0">
        {left({ collapsed: !open && !narrow, toggle })}
      </aside>
      <div data-pane="tasks" data-active={pane === "tasks"} className="centre-wrap">
        <section aria-label="Tasks and activity" className="panel scroll h-full">
          {centre}
        </section>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize task list"
          aria-valuemin={CENTRE_MIN}
          aria-valuemax={CENTRE_MAX}
          aria-valuenow={width}
          tabIndex={0}
          className="splitter"
          data-dragging={dragging}
          onKeyDown={(event) => {
            const next =
              event.key === "ArrowRight" ? width + CENTRE_STEP
              : event.key === "ArrowLeft" ? width - CENTRE_STEP
              : event.key === "Home" ? CENTRE_MIN
              : event.key === "End" ? CENTRE_MAX
              : null;
            if (next === null) return;
            event.preventDefault();
            commit(clampCentre(next));
          }}
          onPointerDown={(event) => {
            if (drag.current !== null || event.button !== 0) return;
            if (typeof event.currentTarget.setPointerCapture === "function") {
              event.currentTarget.setPointerCapture(event.pointerId);
            }
            drag.current = { startX: event.clientX, start: width, pointerId: event.pointerId };
            setDragging(true);
          }}
          onPointerMove={(event) => {
            const state = drag.current;
            if (state === null || event.pointerId !== state.pointerId) return;
            if (event.buttons === 0) {
              endDrag(event.currentTarget, state.pointerId);
              setWidth(state.start);
              return;
            }
            setWidth(centreFromDrag(state.start, event.clientX - state.startX));
          }}
          onPointerUp={(event) => {
            const state = drag.current;
            if (state === null || event.pointerId !== state.pointerId) return;
            endDrag(event.currentTarget, state.pointerId);
            commit(centreFromDrag(state.start, event.clientX - state.startX));
          }}
          onPointerCancel={(event) => {
            const state = drag.current;
            if (state === null || event.pointerId !== state.pointerId) return;
            endDrag(event.currentTarget, state.pointerId);
            setWidth(state.start);
          }}
          onLostPointerCapture={(event) => {
            const state = drag.current;
            if (state === null || state.pointerId !== event.pointerId) return;
            drag.current = null;
            setDragging(false);
            setWidth(state.start);
          }}
        />
      </div>
      <main data-pane="workspace" data-active={pane === "workspace"} aria-label="Selected view" className="panel scroll min-w-0">
        {right}
      </main>
    </div>
  );
}
type LaneShellProps = {
  /** The lane slot: the only navigation on a desktop. Hidden on a phone, where the tab bar takes over. */
  lane: ReactNode;
  /** The contextual header, sticky at the top of the content. */
  header: ReactNode;
  /** The content slot: the open task, the all-clear page, Activity, All tasks, Agents or Dashboard. */
  content: ReactNode;
  /** The phone tab bar. Hidden on a desktop. */
  tabBar: ReactNode;
};

/**
 * Owner page v2: two columns, the lane and the content. The content column scrolls on its own and keeps the
 * tab bar's height plus 32 px clear at the bottom on a phone. The layout lives in `features/lane/lane.css`.
 */
export function LaneShell({ lane, header, content, tabBar }: LaneShellProps): ReactElement {
  const shell = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const root = shell.current;
    const scroller = main.current;
    if (root === null || scroller === null) return;
    const measure = () => {
      let height = 0;
      for (const node of scroller.querySelectorAll<HTMLElement>(":scope > .ab-stale, :scope > .ab-note")) {
        height += node.getBoundingClientRect().height;
      }
      root.style.setProperty("--notice-h", `${height}px`);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    watch.observe(scroller);
    for (const node of scroller.children) watch.observe(node);
    return () => watch.disconnect();
  }, [content, header]);
  return (
    <div ref={shell} className="ab-shell">
      <aside className="ab-lane" aria-label="Navigation" data-column="lane">
        {lane}
      </aside>
      <main ref={main} className="ab-main" data-column="content">
        {header}
        {content}
      </main>
      {tabBar}
    </div>
  );
}
