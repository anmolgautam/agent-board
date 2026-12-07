export interface DocsLocation {
  docId: string | null;
  /** Requested version (`?v=N`), or null for the current one. */
  version: number | null;
  /** Requested comparison (`?diff=A..B`), or null for the read view. */
  diff: { from: number; to: number } | null;
  /** Raw Markdown view (`?raw=A-B` lines, or `?raw=all`) of the requested version, or null. */
  raw: RawRange | null;
  anchor: string | null;
}

export type RawRange = { start: number; end: number } | "all";

const DOC_PATH = /^\/docs(?:\/(DOC-\d+))?\/?$/;
const VERSION = /^[1-9]\d{0,5}$/;
const DIFF = /^([1-9]\d{0,5})\.\.([1-9]\d{0,5})$/;
const RAW = /^([1-9]\d{0,5})-([1-9]\d{0,5})$/;
/** Room for render.py's longest heading anchor: `doc-heading-` + 64 slug characters + `-<n>`. */
const ANCHOR = /^[a-z0-9][a-z0-9-]{0,95}$/;

/** Reads `/docs`, `/docs/:id`, `?v=N`, `?diff=A..B` and `#anchor`. Anything else is not ours (null). */
export function parseDocsLocation(pathname: string, search: string, hash: string): DocsLocation | null {
  const match = DOC_PATH.exec(pathname);
  if (match === null) return null;
  const params = new URLSearchParams(search);
  const v = params.get("v");
  const diff = DIFF.exec(params.get("diff") ?? "");
  const anchor = hash.startsWith("#") ? hash.slice(1) : hash;
  const raw = params.get("raw");
  const lines = RAW.exec(raw ?? "");
  const range = lines !== null && Number(lines[1]) <= Number(lines[2]) ? { start: Number(lines[1]), end: Number(lines[2]) } : null;
  return {
    docId: match[1] ?? null,
    version: v !== null && VERSION.test(v) ? Number(v) : null,
    diff: diff === null ? null : { from: Number(diff[1]), to: Number(diff[2]) },
    raw: raw === "all" ? "all" : range,
    anchor: ANCHOR.test(anchor) ? anchor : null,
  };
}

export function docsHref(docId: string, options: { version?: number; diff?: { from: number; to: number }; raw?: RawRange; anchor?: string } = {}): string {
  const raw = options.raw === undefined ? "" : `${options.version !== undefined ? "&" : "?"}raw=${options.raw === "all" ? "all" : `${options.raw.start}-${options.raw.end}`}`;
  const query = options.diff !== undefined ? `?diff=${options.diff.from}..${options.diff.to}` : `${options.version !== undefined ? `?v=${options.version}` : ""}${raw}`;
  return `/docs/${docId}${query}${options.anchor !== undefined ? `#${options.anchor}` : ""}`;
}

const TASK_ID = /^T\d{1,6}$/;
const DOC_ID = /^DOC-\d{1,6}$/;

/** Link target for a board id run. Only ids we can route become links; the href is built here, never taken from data. */
export function boardIdHref(id: string): string | null {
  if (TASK_ID.test(id)) return `/tasks/${id}`;
  if (DOC_ID.test(id)) return `/docs/${id}`;
  return null;
}
