import { createContext, useContext, type ReactElement } from "react";
import { createPortal } from "react-dom";
import { DocLink } from "./nav";
import type { Pager } from "./pager";

/** Where the active view mounts its outline (the side column). Set by the doc page. */
export const OutlineSlot = createContext<HTMLElement | null>(null);

export interface OutlineHeading {
  /** Unique within the outline: version and anchor. */
  key: string;
  anchor: string;
  level: number;
  text: string;
  /** The fragment of a heading in the current Read view. */
  href: string;
}

/**
 * The outline of the mounted page only (each entry is charged to that page as `COST.outlineEntry`), with the same
 * page navigation as the view, so every heading is reachable through its page. `current` marks only a mounted heading.
 */
export function Outline({ headings, current, pager, empty }: {
  headings: OutlineHeading[];
  current: string | null;
  pager: Pick<Pager, "page" | "pages" | "go"> | null;
  empty: string;
}): ReactElement | null {
  const slot = useContext(OutlineSlot);
  if (slot === null) return null;
  const paged = pager !== null && pager.pages > 1 ? pager : null;
  return createPortal(
    <nav className="docs-outline" aria-label="Outline">
      <h3 className="docs-side-title">Outline</h3>
      {paged !== null ? (
        <div className="docs-outline-pages">
          <span>Page {paged.page + 1} of {paged.pages}</span>
          <button type="button" className="docs-btn" disabled={paged.page === 0} onClick={() => paged.go(paged.page - 1)}>Previous page</button>
          <button type="button" className="docs-btn" disabled={paged.page === paged.pages - 1} onClick={() => paged.go(paged.page + 1)}>Next page</button>
        </div>
      ) : null}
      {headings.length === 0 ? <p className="docs-note">{empty}</p> : (
        <ul>
          {headings.map((heading) => (
            <li key={heading.key} data-level={heading.level}>
              <DocLink href={heading.href} current={current === heading.anchor ? "location" : undefined}>{heading.text}</DocLink>
            </li>
          ))}
        </ul>
      )}
    </nav>,
    slot,
  );
}
