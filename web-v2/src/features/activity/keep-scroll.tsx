import { Component, createRef, type ReactNode } from "react";

type Anchor = { id: string; top: number };

interface Scroller {
  top: () => number;
  viewTop: () => number;
  by: (delta: number) => void;
}

function scrollerOf(element: HTMLElement): Scroller {
  for (let node = element.parentElement; node !== null; node = node.parentElement) {
    const overflow = window.getComputedStyle(node).overflowY;
    if (overflow === "auto" || overflow === "scroll" || overflow === "overlay") {
      const box = node;
      return {
        top: () => box.scrollTop,
        viewTop: () => box.getBoundingClientRect().top,
        by: (delta) => { box.scrollTop = box.scrollTop + delta; },
      };
    }
  }
  return { top: () => window.scrollY, viewTop: () => 0, by: (delta) => window.scrollBy(0, delta) };
}

/** The first row whose bottom is below the top of the visible area: the row the reader is on. */
function anchorIn(root: HTMLElement, scroller: Scroller): Anchor | null {
  const edge = scroller.viewTop();
  for (const row of root.querySelectorAll<HTMLElement>("[data-anchor]")) {
    const box = row.getBoundingClientRect();
    if (box.bottom > edge) return { id: row.dataset.anchor ?? "", top: box.top };
  }
  return null;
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
 * React changes the DOM. Where the browser's own scroll anchoring already held the row, the measured shift is zero.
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
    const row = [...element.querySelectorAll<HTMLElement>("[data-anchor]")].find((node) => node.dataset.anchor === anchor.id);
    if (row === undefined) return;
    const shift = row.getBoundingClientRect().top - anchor.top;
    if (shift !== 0) scrollerOf(element).by(shift);
  }

  override render(): ReactNode {
    return <div ref={this.root} className={this.props.className}>{this.props.children}</div>;
  }
}
