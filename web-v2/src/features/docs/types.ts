/** Wire shapes for docs. The server parses Markdown to blocks; no HTML ever crosses the wire. */

export type DocStatus = "draft" | "in_review" | "approved" | "superseded";

export interface DocSummary {
  id: string;
  title: string;
  board: string;
  space: string;
  status: DocStatus;
  current_version: number;
  approved_version: number | null;
  review_version: number | null;
  reviewer: string | null;
  updated_at: number;
  open_comments: number;
  resolved_comments: number;
}

export type VersionSource = "upload" | "repo" | "restore";

export interface DocVersion {
  version: number;
  author: string;
  reason: string;
  cause: string | null;
  created_at: number;
  source: VersionSource;
  repo?: string;
  path?: string;
  commit_sha?: string;
}

export type InlineRun =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "bold"; text: string }
  | { kind: "italic"; text: string }
  | { kind: "id"; id: string };

/** Lines of the version's raw Markdown a block came from: 1-based, inclusive. Ranges are in body order. */
export interface SourceRange {
  start: number;
  end: number;
}

/**
 * Anchors are unique across one revision. Headings use render.py's spelling (`doc-heading-<slug>`, reserved globally
 * as `_DocAnchors.reserve` does); every other block is `p<N>`. The two namespaces never meet.
 */
export type Block =
  | { kind: "heading"; anchor: string; source: SourceRange; level: 1 | 2 | 3 | 4 | 5 | 6; text: string }
  | { kind: "paragraph"; anchor: string; source: SourceRange; runs: InlineRun[] }
  | { kind: "list"; anchor: string; source: SourceRange; ordered: boolean; items: InlineRun[][] }
  | { kind: "code"; anchor: string; source: SourceRange; lang: string; text: string }
  | { kind: "table"; anchor: string; source: SourceRange; header: string[]; rows: string[][] };

export interface DocBody {
  version: number;
  blocks: Block[];
}

export type DiffTag = "same" | "add" | "del";

export interface DiffLine {
  tag: DiffTag;
  text: string;
}

export interface DiffHunk {
  lines: DiffLine[];
}

export interface DocDiff {
  from: number;
  to: number;
  /** Set when the server refused to compute the diff (line, byte or line-pair cap). */
  too_large: boolean;
  hunks: DiffHunk[];
}

/** A comment thread without its replies; replies are paged separately (`DocsSource.replies`). */
export interface DocThread {
  id: number;
  version: number;
  anchor: string | null;
  quote: string | null;
  author: string;
  text: string;
  created_at: number;
  status: "open" | "resolved";
  outdated: boolean;
  reply_count: number;
}

export interface DocReply {
  id: number;
  author: string;
  text: string;
  created_at: number;
}

/** Comment counts for one block of one version: what the margin markers show. Outdated threads are not counted. */
export interface BlockComments {
  anchor: string;
  open: number;
  total: number;
}

/** One cursor page of a collection. Cursors are opaque; `total` is the size of the whole collection. */
export interface Page<T> {
  items: T[];
  next: string | null;
  prev: string | null;
  total: number;
}

export interface PageRequest {
  cursor: string | null;
  limit: number;
}
