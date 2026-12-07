import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { PAGE } from "./cost";
import { pageOf, paginate, type Costed, type PageSpan } from "./paginate";

/** A navigation to one item: its index and an identity that is new on every navigation (the location object). */
export interface PagerTarget {
  index: number;
  key: unknown;
}

export interface Pager {
  span: PageSpan;
  page: number;
  pages: number;
  go: (page: number) => void;
  /** Status and previous/next controls above the page, when there is more than one page. */
  top: ReactElement | null;
  /** "Next page" below the page, until the last page. */
  bottom: ReactElement | null;
}

/**
 * The one paging control every Docs view uses. The page map comes from `paginate` over the view's whole items, so it
 * never changes while the view is open. A new navigation target shows the page that holds it; the view resolves the
 * exact element after that page commits. A user page turn moves focus to the status line.
 */
export function usePager(costs: readonly Costed[], target: PagerTarget | null, noun = "Page"): Pager {
  const spans = useMemo(() => paginate(costs, PAGE), [costs]);
  const [state, setState] = useState(() => ({ page: target === null ? 0 : pageOf(spans, target.index), key: target?.key, focus: 0 }));
  let current = state;
  if (target !== null && target.key !== state.key) {
    current = { ...state, page: pageOf(spans, target.index), key: target.key };
    setState(current);
  }
  const page = Math.min(current.page, spans.length - 1);
  const status = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (current.focus > 0) status.current?.focus();
  }, [current.focus]);
  const go = (to: number) => setState((s) => ({ ...s, page: Math.max(0, Math.min(to, spans.length - 1)), focus: s.focus + 1 }));
  const base = { span: spans[page], page, pages: spans.length, go };
  if (spans.length === 1) return { ...base, top: null, bottom: null };
  return {
    ...base,
    top: (
      <div className="docs-pager">
        <p className="docs-pager-status" ref={status} tabIndex={-1}>{noun} {page + 1} of {spans.length}</p>
        <button type="button" className="docs-btn" disabled={page === 0} onClick={() => go(page - 1)}>Previous page</button>
        <button type="button" className="docs-btn" disabled={page === spans.length - 1} onClick={() => go(page + 1)}>Next page</button>
      </div>
    ),
    bottom: page < spans.length - 1 ? (
      <div className="docs-pager">
        <button type="button" className="docs-btn" onClick={() => go(page + 1)}>Next page</button>
      </div>
    ) : null,
  };
}

/** Scrolls to and focuses an element by id once it is mounted. Elements without a tab index get -1 (script focus only). */
export function focusTarget(element: Element | null): void {
  if (!(element instanceof HTMLElement)) return;
  if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "-1");
  element.scrollIntoView?.({ block: "start" });
  element.focus({ preventScroll: true });
}
