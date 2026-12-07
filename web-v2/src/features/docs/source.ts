import type { BlockComments, DocBody, DocDiff, DocReply, DocSummary, DocThread, DocVersion, Page, PageRequest } from "./types";

/**
 * Everything the Docs tab reads. The REST adapter (D2) implements this; v1 uses the fixture. Every collection is a
 * cursor page with a caller-given limit, plus a direct lookup of the one item the view has pinned (the selected doc,
 * the selected version), so nothing ever needs the whole collection.
 *
 * `diff()` feeds the Source line diff, and `raw()` the raw Markdown view and the "No differences" check.
 */
export interface DocsSource {
  /** Docs ordered by space, then id. */
  docs(page: PageRequest): Promise<Page<DocSummary>>;
  doc(id: string): Promise<DocSummary | null>;
  /** Versions, newest first. */
  versions(id: string, page: PageRequest): Promise<Page<DocVersion>>;
  version(id: string, version: number): Promise<DocVersion | null>;
  body(id: string, version: number): Promise<DocBody | null>;
  /** The version's Markdown exactly as stored, or null when the version does not exist. */
  raw(id: string, version: number): Promise<string | null>;
  diff(id: string, from: number, to: number): Promise<DocDiff | null>;
  /** Threads oldest first; by status, by anchor, or both. */
  threads(id: string, query: PageRequest & { status?: "open" | "resolved"; anchor?: string }): Promise<Page<DocThread>>;
  replies(id: string, thread: number, page: PageRequest): Promise<Page<DocReply>>;
  /** Per-block comment counts for one version, for the margin markers. */
  blockComments(id: string, version: number): Promise<BlockComments[]>;
}
