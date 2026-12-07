import { useMemo, type ReactElement } from "react";
import { lineSpan } from "./body";
import { COST } from "./cost";
import { RAW_SLICE_BYTES, utf8Bytes } from "./limits";
import { DocLink } from "./nav";
import { Outline } from "./outline";
import type { Costed } from "./paginate";
import { usePager } from "./pager";
import { docsHref, type RawRange } from "./route";
import type { DocsSource } from "./source";
import { useLoad } from "./use-load";

/** Cuts a line into pieces of at most `max` UTF-8 bytes, never inside a character. */
export function sliceUtf8(line: string, max: number): string[] {
  if (utf8Bytes(line) <= max) return [line];
  const out: string[] = [];
  let start = 0;
  let bytes = 0;
  let index = 0;
  for (const char of line) {
    const size = utf8Bytes(char);
    if (bytes + size > max) {
      out.push(line.slice(start, index));
      start = index;
      bytes = 0;
    }
    bytes += size;
    index += char.length;
  }
  out.push(line.slice(start));
  return out;
}

export interface RawSlice {
  line: number;
  text: string;
  /** Second or later piece of one long line. */
  continued: boolean;
}

/** Lines `start`..`end` of a version's Markdown as slices. Joining a line's slices gives the line back exactly. */
export function rawSlices(markdown: string, start: number, end: number): RawSlice[] {
  const lines = markdown.split("\n");
  const out: RawSlice[] = [];
  for (let line = start; line <= Math.min(end, lines.length); line += 1) {
    sliceUtf8(lines[line - 1], RAW_SLICE_BYTES).forEach((text, i) => out.push({ line, text, continued: i > 0 }));
  }
  return out;
}

const CONTINUED = "continued";

/** A row's text bytes include its line number and "continued" label, as `textContent` counts them. */
const sliceCost = (slice: RawSlice): Costed => ({
  content: COST.rawLine + (slice.continued ? COST.rawContinued : 0),
  extra: 0,
  bytes: String(slice.line).length + (slice.continued ? CONTINUED.length : 0) + utf8Bytes(slice.text),
});

/**
 * The exact Markdown of a block (or a whole version) as text, one numbered line per row. Paged by whole lines and by
 * bytes; a line longer than a slice shows as several rows with the same number, marked as continued.
 */
export function RawView({ source, docId, version, current, range, back }: { source: DocsSource; docId: string; version: number; current: number; range: RawRange; back: string | null }): ReactElement {
  const raw = useLoad(`raw:${docId}:${version}`, () => source.raw(docId, version));
  const backHref = docsHref(docId, { ...(version === current ? {} : { version }), ...(back === null ? {} : { anchor: back }) });
  if (raw.state === "loading") return <p className="docs-note">Loading…</p>;
  if (raw.state === "error" || raw.data === null) return <p className="docs-note" role="alert">That version does not exist.</p>;
  return <RawLines markdown={raw.data} version={version} range={range} backHref={backHref} />;
}

function RawLines({ markdown, version, range, backHref }: { markdown: string; version: number; range: RawRange; backHref: string }): ReactElement {
  const total = useMemo(() => markdown.split("\n").length, [markdown]);
  const span = range === "all" ? { start: 1, end: total } : { start: range.start, end: Math.min(range.end, total) };
  const slices = useMemo(() => rawSlices(markdown, span.start, span.end), [markdown, span.start, span.end]);
  const costs = useMemo(() => slices.map(sliceCost), [slices]);
  const pager = usePager(costs, null);
  return (
    <section className="docs-raw-view" aria-label="Markdown source">
      <div className="docs-raw-head">
        <h3 className="docs-h">Markdown source</h3>
        <p className="docs-note">{span.start > span.end ? `v${version} has no such lines.` : `v${version}, ${lineSpan(span)}, shown exactly as stored.`}</p>
        <DocLink href={backHref} className="docs-btn">Back to the document</DocLink>
      </div>
      {pager.top}
      <div className="docs-raw" role="group" aria-label={`Markdown of v${version}`} data-page-charge={pager.span.charge}>
        {slices.slice(pager.span.start, pager.span.end).map((slice, i) => (
          <div className="docs-raw-line" key={pager.span.start + i} data-line={slice.line}>
            <span className="docs-no" aria-hidden="true">{slice.line}</span>
            {slice.continued ? <span className="docs-raw-cont">{CONTINUED}</span> : null}
            <code>{slice.text}</code>
          </div>
        ))}
      </div>
      {pager.bottom}
      <Outline headings={[]} current={null} pager={null} empty="Raw Markdown has no outline." />
    </section>
  );
}
