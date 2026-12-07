import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { COST, FOLD_COST } from "./cost";
import { foldDiff, type DiffRow, type FoldRow, type LineRow } from "./fold";
import { LINE_EXCERPT_BYTES, utf8Bytes } from "./limits";
import { DocLink, useNavigate } from "./nav";
import { Outline } from "./outline";
import type { Costed } from "./paginate";
import { focusTarget, usePager, type PagerTarget } from "./pager";
import { sliceUtf8 } from "./raw-view";
import { defaultDiff } from "./format";
import { docsHref } from "./route";
import type { DocsSource } from "./source";
import type { DocDiff, DocSummary } from "./types";
import { useLoad } from "./use-load";
import { VersionPicker } from "./version-picker";

const MARK = { add: "+", del: "−", same: " " } as const;
const LABEL = { add: "Added", del: "Removed" } as const;

export function DiffControls({ source, doc, from, to }: { source: DocsSource; doc: DocSummary; from: number; to: number }): ReactElement {
  const navigate = useNavigate();
  const previous = defaultDiff(doc, "previous");
  const approved = defaultDiff(doc, "approved");
  const go = (range: { from: number; to: number }) => navigate(docsHref(doc.id, { diff: range }));
  const picker = { source, docId: doc.id, current: doc.current_version, approved: doc.approved_version };
  return (
    <div className="docs-controls" role="group" aria-label="Compare versions">
      <VersionPicker {...picker} label="From" value={from} onPick={(n) => go({ from: n, to })} />
      <VersionPicker {...picker} label="To" value={to} onPick={(n) => go({ from, to: n })} />
      <button type="button" className="docs-btn" disabled={previous === null} onClick={() => previous && go(previous)}>Latest vs previous</button>
      <button type="button" className="docs-btn" disabled={approved === null} onClick={() => approved && go(approved)}>Latest vs approved</button>
    </div>
  );
}

const long = (row: LineRow) => utf8Bytes(row.text) > LINE_EXCERPT_BYTES;

const EXCERPT_TEXT = " … excerpt";
const FULL_LINE = "Full line";

/** A row's text bytes include its numbers, mark, label and excerpt link, as `textContent` counts them. */
function lineCost(row: LineRow): Costed {
  const excerpt = long(row);
  const chrome = `${row.oldNo ?? ""}${row.newNo ?? ""}${MARK[row.tag]}${row.tag === "same" ? "" : LABEL[row.tag]}${excerpt ? `${EXCERPT_TEXT} ${FULL_LINE}` : ""}`;
  return {
    content: COST.sourceLine + (row.tag === "same" ? 0 : COST.sourceLineLabel) + (excerpt ? COST.excerpt : 0),
    extra: 0,
    bytes: utf8Bytes(chrome) + (excerpt ? LINE_EXCERPT_BYTES : utf8Bytes(row.text)),
  };
}

export interface SourcePair {
  docId: string;
  from: number;
  to: number;
}

function DiffLineRow({ row, pair }: { row: LineRow; pair: SourcePair }): ReactElement {
  const excerpt = long(row);
  const side = row.tag === "del" ? { version: pair.from, line: row.oldNo ?? 1 } : { version: pair.to, line: row.newNo ?? 1 };
  return (
    <div className="docs-line" data-tag={row.tag} data-old={row.oldNo ?? undefined} data-new={row.newNo ?? undefined}>
      <span className="docs-no" aria-hidden="true">{row.oldNo ?? ""}</span>
      <span className="docs-no" aria-hidden="true">{row.newNo ?? ""}</span>
      <span className="docs-mark"><span aria-hidden="true">{MARK[row.tag]}</span>{row.tag !== "same" ? <span className="sr-only">{LABEL[row.tag]}</span> : null}</span>
      <code>
        {excerpt ? sliceUtf8(row.text, LINE_EXCERPT_BYTES)[0] : row.text}
        {excerpt ? (
          <>
            <span className="docs-excerpt">{EXCERPT_TEXT}</span>{" "}
            <DocLink href={docsHref(pair.docId, { version: side.version, raw: { start: side.line, end: side.line } })}>{FULL_LINE}</DocLink>
          </>
        ) : null}
      </code>
    </div>
  );
}

function rawLinks({ docId, from, to }: SourcePair): ReactElement {
  return (
    <>
      <DocLink href={docsHref(docId, { version: from, raw: "all" })}>Markdown of v{from}</DocLink>
      {" · "}
      <DocLink href={docsHref(docId, { version: to, raw: "all" })}>Markdown of v{to}</DocLink>
    </>
  );
}

const normalizeLineEndings = (text: string) => text.replace(/^\ufeff/, "").replace(/\r\n?/g, "\n");

function SourceEquality({ source, pair }: { source: Pick<DocsSource, "raw">; pair: SourcePair }): ReactElement {
  const { docId, from, to } = pair;
  const originals = useLoad(`raws:${docId}:${from}:${to}`, () => Promise.all([source.raw(docId, from), source.raw(docId, to)]));
  if (originals.state === "loading") return <p className="docs-note">Loading…</p>;
  const [before, after] = originals.state === "ready" ? originals.data : [null, null];
  if (before === null || after === null) {
    return <p role="status" className="docs-note">Could not verify whether the original files match. {rawLinks(pair)}</p>;
  }
  if (before === after) return <p role="status" className="docs-note">No differences between v{from} and v{to}.</p>;
  const message = normalizeLineEndings(before) === normalizeLineEndings(after)
    ? "The files differ only in line endings or encoding."
    : "The files differ, but the line comparison shows no edit.";
  return <p role="status" className="docs-note">{message} {rawLinks(pair)}</p>;
}

interface LineTarget {
  side: "old" | "new";
  number: number;
}

interface NavigationTarget {
  anchor: string | null;
  key: unknown;
}

function parseLineTarget(anchor: string | null): LineTarget | null {
  const match = anchor === null ? null : /^(old|new)-(\d+)$/.exec(anchor);
  return match === null ? null : { side: match[1] === "old" ? "old" : "new", number: Number(match[2]) };
}

const matchesLine = (row: LineRow, target: LineTarget) => (target.side === "old" ? row.oldNo : row.newNo) === target.number;

function focusLine(target: LineTarget): void {
  focusTarget(document.querySelector(`.docs-diff [data-${target.side}="${target.number}"]`));
}

/** The source line diff: whole numbered rows, one bounded page at a time. */
export function DiffView({ source, diff, pair, target }: {
  source: Pick<DocsSource, "raw">;
  diff: DocDiff;
  pair: SourcePair;
  target?: NavigationTarget;
}): ReactElement {
  const folded = useMemo(() => (diff.too_large ? null : foldDiff(diff.hunks)), [diff]);
  const outline = <Outline headings={[]} current={null} pager={null} empty="The source view has no outline." />;
  if (folded === null) {
    return (
      <>
        {outline}
        <p role="status" className="docs-note">This comparison is too large to show. Read each version’s Markdown instead: {rawLinks(pair)}</p>
      </>
    );
  }
  if (folded.added + folded.removed === 0) return <>{outline}<SourceEquality source={source} pair={pair} /></>;
  return <>{outline}<SourceRows rows={folded.rows} added={folded.added} removed={folded.removed} pair={pair} target={target ?? { anchor: null, key: null }} /></>;
}

interface ContextChoice {
  key: unknown;
  fold: FoldRow | null;
  returnTo: number | null;
}

function SourceRows({ rows, added, removed, pair, target }: {
  rows: DiffRow[];
  added: number;
  removed: number;
  pair: SourcePair;
  target: NavigationTarget;
}): ReactElement {
  const costs = useMemo(() => rows.map((row) => (row.kind === "line" ? lineCost(row) : FOLD_COST)), [rows]);
  const line = useMemo(() => parseLineTarget(target.anchor), [target.anchor]);
  const at = useMemo(() => line === null ? -1 : rows.findIndex((row) => (
    row.kind === "line" ? matchesLine(row, line) : row.rows.some((entry) => matchesLine(entry, line))
  )), [rows, line]);
  const linkedRow = rows[at];
  const linkedFold = linkedRow?.kind === "fold" ? linkedRow : null;
  const [choice, setChoice] = useState<ContextChoice | null>(null);
  const manual = choice?.key === target.key ? choice : null;
  const context = manual === null ? linkedFold : manual.fold;
  const returnTo = manual?.returnTo ?? null;
  const pager = usePager(costs, at < 0 ? null : { index: at, key: target.key });
  useEffect(() => {
    if (context !== null) return;
    if (returnTo !== null) document.getElementById(`sfold-${returnTo}`)?.focus();
    else if (line !== null && linkedRow?.kind === "line") focusLine(line);
  }, [context, returnTo, line, linkedRow, target.key]);
  const stats = <p className="docs-diff-stats"><span>+{added} added</span> <span>−{removed} removed</span></p>;
  if (context !== null) {
    return (
      <>
        {stats}
        <SourceContext key={context.id} rows={context.rows} pair={pair}
          target={manual === null && line !== null ? { line, key: target.key } : null}
          onBack={() => setChoice({ key: target.key, fold: null, returnTo: context.id })} />
      </>
    );
  }
  return (
    <>
      {stats}
      {pager.top}
      <div className="docs-diff" role="group" aria-label={`Changes from v${pair.from} to v${pair.to}`} data-page-charge={pager.span.charge}>
        {rows.slice(pager.span.start, pager.span.end).map((row) =>
          row.kind === "line" ? (
            <DiffLineRow key={`${row.oldNo}-${row.newNo}-${row.tag}`} row={row} pair={pair} />
          ) : (
            <div key={`fold-${row.id}`} className="docs-fold-row">
              <button type="button" className="docs-fold" id={`sfold-${row.id}`} onClick={() => setChoice({ key: target.key, fold: row, returnTo: null })}>Show {row.rows.length} unchanged lines</button>
            </div>
          ),
        )}
      </div>
      {pager.bottom}
    </>
  );
}

function SourceContext({ rows, pair, target, onBack }: {
  rows: LineRow[];
  pair: SourcePair;
  target: { line: LineTarget; key: unknown } | null;
  onBack: () => void;
}): ReactElement {
  const costs = useMemo(() => rows.map(lineCost), [rows]);
  const line = target?.line;
  const key = target?.key;
  const at = line === undefined ? -1 : rows.findIndex((row) => matchesLine(row, line));
  const jump: PagerTarget | null = at === -1 ? null : { index: at, key };
  const pager = usePager(costs, jump, "Unchanged page");
  const status = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (line === undefined) status.current?.focus();
    else focusLine(line);
  }, [line, key]);
  return (
    <>
      <div className="docs-context-head">
        <p className="docs-pager-status" tabIndex={-1} ref={status}>{rows.length.toLocaleString("en-US")} unchanged lines</p>
        <button type="button" className="docs-btn" onClick={onBack}>Back to changes</button>
      </div>
      {pager.top}
      <div className="docs-diff" role="group" aria-label="Unchanged lines" data-page-charge={pager.span.charge}>
        {rows.slice(pager.span.start, pager.span.end).map((row) => <DiffLineRow key={`${row.oldNo}-${row.newNo}`} row={row} pair={pair} />)}
      </div>
      {pager.bottom}
    </>
  );
}
