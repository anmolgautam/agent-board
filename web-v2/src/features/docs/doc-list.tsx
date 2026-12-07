import { useState, type ReactElement } from "react";
import { clip, DOCS_PAGE, FIELD } from "./limits";
import { DocLink } from "./nav";
import { docsHref } from "./route";
import type { DocsSource } from "./source";
import type { DocStatus, DocSummary } from "./types";
import { useLoad, useLoadedPageFocus } from "./use-load";

export const STATUS_LABEL: Record<DocStatus, string> = { draft: "Draft", in_review: "In review", approved: "Approved", superseded: "Superseded" };

export function StatusChip({ status }: { status: DocStatus }): ReactElement {
  return <span className="docs-status" data-status={status}><span className="docs-dot" aria-hidden="true" />{STATUS_LABEL[status]}</span>;
}

/** Groups one page of docs by space, keeping the server's order (space, then id). */
export function groupBySpace(docs: DocSummary[]): Array<[string, DocSummary[]]> {
  const groups = new Map<string, DocSummary[]>();
  for (const doc of docs) groups.set(doc.space, [...(groups.get(doc.space) ?? []), doc]);
  return [...groups.entries()];
}

/** One cursor page of 40 docs, grouped by space. A collapsed space mounts only its heading. */
export function DocList({ source, selected }: { source: DocsSource; selected: string | null }): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const page = useLoad(`docs:${cursor ?? ""}`, () => source.docs({ cursor, limit: DOCS_PAGE }));
  const focus = useLoadedPageFocus(page.state, ".docs-row");
  const turn = (next: string | null) => {
    focus.requestFocus();
    setCursor(next);
  };
  const toggle = (space: string) => setCollapsed((current) => {
    const next = new Set(current);
    if (next.has(space)) next.delete(space);
    else next.add(space);
    return next;
  });
  if (page.state !== "ready") return <p className="docs-note docs-list" ref={focus.region} tabIndex={-1}>{page.state === "error" ? "Could not load docs." : "Loading docs…"}</p>;
  const { items, prev, next, total } = page.data;
  return (
    <nav className="docs-list" aria-label="Docs" ref={focus.region} tabIndex={-1}>
      <h2 className="docs-side-title">Docs <span className="docs-count">{total}</span></h2>
      {groupBySpace(items).map(([space, docs]) => {
        const open = !collapsed.has(space);
        return (
          <section key={space} role="group" aria-label={space}>
            <h3 className="docs-space">
              <button type="button" className="docs-space-btn" aria-expanded={open} onClick={() => toggle(space)}>{clip(space, FIELD.space)}</button>
            </h3>
            {open ? (
              <ul>
                {docs.map((doc) => (
                  <li key={doc.id}>
                    <DocLink href={docsHref(doc.id)} current={doc.id === selected} className="docs-row">
                      <span className="docs-row-title">{clip(doc.title, FIELD.title)}</span>
                      <span className="docs-row-meta">
                        <StatusChip status={doc.status} />
                        <span className="docs-badge">v{doc.current_version}</span>
                        {doc.open_comments > 0 ? <span className="docs-open">{doc.open_comments} open</span> : null}
                      </span>
                    </DocLink>
                  </li>
                ))}
              </ul>
            ) : null}
          </section>
        );
      })}
      {prev !== null || next !== null ? (
        <div className="docs-list-pages">
          <button type="button" className="docs-btn" disabled={prev === null} onClick={() => turn(prev)}>Previous docs</button>
          <button type="button" className="docs-btn" disabled={next === null} onClick={() => turn(next)}>More docs</button>
        </div>
      ) : null}
    </nav>
  );
}
