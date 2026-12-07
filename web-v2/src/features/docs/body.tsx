import { useEffect, useMemo, type ReactElement } from "react";
import { outlineLabel, readItem } from "./cost";
import { FIELD } from "./limits";
import { DocLink } from "./nav";
import { Outline } from "./outline";
import { focusTarget, usePager } from "./pager";
import { boardIdHref, docsHref } from "./route";
import type { Block, BlockComments, DocBody, InlineRun } from "./types";

/**
 * Everything below renders server data as React text nodes. There is no HTML path.
 * The markup is what `COST` in cost.ts counts; `cost-table.test.tsx` holds the two together.
 */

export function RunView({ run }: { run: InlineRun }): ReactElement {
  switch (run.kind) {
    case "text":
      return <>{run.text}</>;
    case "code":
      return <code>{run.text}</code>;
    case "bold":
      return <strong>{run.text}</strong>;
    case "italic":
      return <em>{run.text}</em>;
    case "id": {
      const href = boardIdHref(run.id);
      return href === null ? <span className="docs-id">{run.id}</span> : <a className="docs-id" href={href}>{run.id}</a>;
    }
  }
}

function Runs({ runs }: { runs: InlineRun[] }): ReactElement {
  return <>{runs.map((run, i) => <RunView key={i} run={run} />)}</>;
}

/**
 * One block, whole. Lists and tables are native so the browser provides numbering and header associations.
 */
export function BlockContent({ block, id }: { block: Block; id?: string }): ReactElement {
  switch (block.kind) {
    case "heading": {
      const Tag = `h${Math.min(block.level + 2, 6)}` as "h3" | "h4" | "h5" | "h6";
      return <Tag id={id} className="docs-h">{block.text}</Tag>;
    }
    case "paragraph":
      return <p id={id}><Runs runs={block.runs} /></p>;
    case "list": {
      const items = block.items.map((item, i) => <li key={i}><Runs runs={item} /></li>);
      return block.ordered ? <ol id={id}>{items}</ol> : <ul id={id}>{items}</ul>;
    }
    case "code":
      return (
        <figure id={id} className="docs-code">
          {block.lang !== "" ? <figcaption className="docs-code-lang">{block.lang}</figcaption> : null}
          <pre data-lang={block.lang}>
            <code>{block.text}</code>
          </pre>
        </figure>
      );
    case "table":
      return (
        <div className="docs-table-wrap" id={id} tabIndex={0} role="region" aria-label="Table">
          <table>
            <thead><tr>{block.header.map((cell, i) => <th key={i} scope="col">{cell}</th>)}</tr></thead>
            <tbody>{block.rows.map((row, r) => <tr key={r}>{row.map((cell, c) => <td key={c}>{cell}</td>)}</tr>)}</tbody>
          </table>
        </div>
      );
  }
}

const KIND = { heading: "Heading", paragraph: "Paragraph", list: "List", code: "Code block", table: "Table" } as const;

export function lineSpan(range: { start: number; end: number }): string {
  return range.start === range.end ? `line ${range.start}` : `lines ${range.start}–${range.end}`;
}

/**
 * A block too large for one page: keeps its anchor (and, around it, its comment marker), says what it is, and opens
 * its exact Markdown in the raw view, which pages by line and byte.
 */
export function ReadCard({ docId, version, block }: { docId: string; version: number; block: Block }): ReactElement {
  const lines = block.source.end - block.source.start + 1;
  return (
    <div className="docs-card" id={block.anchor}>
      <p className="docs-card-title">{KIND[block.kind]} too large to show here</p>
      <p className="docs-card-meta">{lines.toLocaleString("en-US")} {lines === 1 ? "line" : "lines"} of Markdown, {lineSpan(block.source)}</p>
      <DocLink href={docsHref(docId, { version, raw: block.source, anchor: block.anchor })}>View Markdown source</DocLink>
    </div>
  );
}

function CommentIcon(): ReactElement {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" />
    </svg>
  );
}

/** Opens the comment list for this section. */
export function CommentMarker({ count, onClick }: { count: BlockComments; onClick: () => void }): ReactElement {
  return (
    <button type="button" className="docs-marker" onClick={onClick}
      aria-label={`${count.total} ${count.total === 1 ? "comment" : "comments"} on this section, ${count.open} open`}>
      <CommentIcon />{count.total}
    </button>
  );
}

/** A deep link: the anchor, and the navigation it came from (a new object on every navigation). */
export interface AnchorTarget {
  anchor: string | null;
  key: unknown;
}

/** Moves a repeated H1 anchor to the header when the header keeps the whole title text. */
export function titleHeadingAnchor(body: DocBody | null, title: string): string | undefined {
  const first = body?.blocks[0];
  if (title.length <= FIELD.title && first?.kind === "heading" && first.level === 1 && first.text === title) return first.anchor;
  return undefined;
}

/** The header replaces a leading H1 only when it can show that title in full. */
export function visibleBlocks(body: DocBody, title: string): Block[] {
  return titleHeadingAnchor(body, title) === undefined ? body.blocks : body.blocks.slice(1);
}

export function ReadView({ docId, body, title, counts, activeAnchor, target, onMarker }: {
  docId: string;
  body: DocBody;
  title: string;
  counts: ReadonlyMap<string, BlockComments>;
  activeAnchor: string | null;
  target: AnchorTarget;
  onMarker: (anchor: string) => void;
}): ReactElement {
  const blocks = useMemo(() => visibleBlocks(body, title), [body, title]);
  // Priced once per body: the page map never depends on comments, which arrive later.
  const items = useMemo(() => blocks.map(readItem), [blocks]);
  const costs = useMemo(() => items.map((item) => item.cost), [items]);
  const at = target.anchor === null ? -1 : blocks.findIndex((block) => block.anchor === target.anchor);
  const pager = usePager(costs, at < 0 ? null : { index: at, key: target.key });
  const { start, end } = pager.span;
  // Resolve the deep link after its page has committed, on every navigation (also a repeat into the same page).
  useEffect(() => {
    if (target.anchor !== null) focusTarget(document.getElementById(target.anchor));
  }, [target.key, target.anchor]);
  const mounted = blocks.slice(start, end);
  const headings = mounted.flatMap((block) => (block.kind === "heading" && block.level > 1 ? [{ key: `${body.version}:${block.anchor}`, anchor: block.anchor, level: block.level, text: outlineLabel(block.text), href: `#${block.anchor}` }] : []));
  const current = target.anchor !== null && headings.some((heading) => heading.anchor === target.anchor) ? target.anchor : null;
  return (
    <>
      {pager.top}
      <article className="docs-body" aria-label="Document body" data-page-charge={pager.span.charge}>
        {mounted.map((block, i) => {
          const count = counts.get(block.anchor);
          return (
            <div key={`${body.version}:${block.anchor}`} className="docs-block" data-active={activeAnchor === block.anchor ? "true" : undefined}>
              <div className="docs-block-main">
                {items[start + i].card ? <ReadCard docId={docId} version={body.version} block={block} /> : <BlockContent block={block} id={block.anchor} />}
              </div>
              {count !== undefined && count.total > 0 ? (
                <CommentMarker count={count} onClick={() => onMarker(block.anchor)} />
              ) : null}
            </div>
          );
        })}
      </article>
      {pager.bottom}
      <Outline headings={headings} current={current} pager={pager} empty={pager.pages > 1 ? "No headings on this page." : "No headings."} />
    </>
  );
}
