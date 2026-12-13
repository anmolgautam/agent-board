import { Component, createRef, type ReactNode } from "react";

/** A place to hold: the row being read, and its group as a fallback when a refresh folds the row away. */
type Anchor = { row: string; rowTop: number; group: string | null; groupTop: number };

export interface Scroller {
  top: () => number;
  viewTop: () => number;
  by: (delta: number) => void;
  /** Where scroll events fire: the scrolling element, or the window. */
  target: EventTarget;
}

/** The nearest scrolling ancestor, or the window. */
export function scrollerOf(element: HTMLElement): Scroller {
  for (let node = element.parentElement; node !== null; node = node.parentElement) {
    const overflow = window.getComputedStyle(node).overflowY;
    if (overflow === "auto" || overflow === "scroll" || overflow === "overlay") {
      const box = node;
      return {
        top: () => box.scrollTop,
        viewTop: () => box.getBoundingClientRect().top,
        by: (delta) => { box.scrollTop = box.scrollTop + delta; },
        target: box,
      };
    }
  }
  return { top: () => window.scrollY, viewTop: () => 0, by: (delta) => window.scrollBy(0, delta), target: window };
}

/** The first row whose bottom is below the top of the visible area: the row the reader is on. */
function anchorIn(root: HTMLElement, scroller: Scroller): Anchor | null {
  const edge = scroller.viewTop();
  for (const row of root.querySelectorAll<HTMLElement>("[data-anchor]")) {
    const box = row.getBoundingClientRect();
    if (box.bottom <= edge) continue;
    const group = row.closest<HTMLElement>("[data-anchor-group]");
    return {
      row: row.dataset.anchor ?? "",
      rowTop: box.top,
      group: group?.dataset.anchorGroup ?? null,
      groupTop: group === null ? 0 : group.getBoundingClientRect().top,
    };
  }
  return null;
}

function find(root: HTMLElement, selector: string, key: "anchor" | "anchorGroup", id: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>(selector)].find((node) => node.dataset[key] === id);
}

/** How far the held place moved: by its row, else by its group (the row may now be folded inside it). */
function shiftOf(root: HTMLElement, anchor: Anchor): number {
  const row = find(root, "[data-anchor]", "anchor", anchor.row);
  if (row !== undefined) return row.getBoundingClientRect().top - anchor.rowTop;
  const group = anchor.group === null ? undefined : find(root, "[data-anchor-group]", "anchorGroup", anchor.group);
  return group === undefined ? 0 : group.getBoundingClientRect().top - anchor.groupTop;
}

interface Props {
  /** Changes when the rows change; other renders are left alone. */
  version: unknown;
  className?: string;
  children: ReactNode;
}

/**
 * Keeps the row being read in place when rows are added above it (new events at the top). At the very top, new rows
 * push in normally so they are seen; rows added below (older pages) never move the view. Rows carry
 * `data-anchor="<unique id>"`. A class because only `getSnapshotBeforeUpdate` can measure the old layout just before
 * React changes the DOM. Groups carry `data-anchor-group="<stable key>"`, the fallback when the row itself is folded
 * away. Where the browser's own scroll anchoring already held the row, the measured shift is zero.
 */
export class KeepScroll extends Component<Props> {
  private readonly root = createRef<HTMLDivElement>();

  override getSnapshotBeforeUpdate(previous: Props): Anchor | null {
    const element = this.root.current;
    if (element === null || previous.version === this.props.version) return null;
    const scroller = scrollerOf(element);
    return scroller.top() > 0 ? anchorIn(element, scroller) : null;
  }

  override componentDidUpdate(_previous: Props, _state: unknown, anchor: Anchor | null): void {
    const element = this.root.current;
    if (element === null || anchor === null) return;
    const shift = shiftOf(element, anchor);
    if (shift !== 0) scrollerOf(element).by(shift);
  }

  override render(): ReactNode {
    return <div ref={this.root} className={this.props.className}>{this.props.children}</div>;
  }
}
