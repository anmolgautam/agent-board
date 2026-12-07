import type { DocsSource } from "../source";
import type { Block, BlockComments, DocBody, DocReply, DocStatus, DocSummary, DocThread, DocVersion, Page, PageRequest } from "../types";
import { blockText } from "../block-text";
import { diffMarkdown, parseMarkdown } from "./parse";
import { DOCS_V1, DOCS_V2, DOCS_V3, DOCS_V4, JOIN_V1, JOIN_V2, NOTES_V1, PRESENCE_V1 } from "./sources";

const T0 = 1_796_000_000;
const HOUR = 3600;

/** One fixture doc: its versions' Markdown and its comment threads with all replies. Tests build their own. */
export interface RawDoc {
  id: string;
  title: string;
  board: string;
  space: string;
  status: DocStatus;
  approved: number | null;
  review: number | null;
  reviewer: string | null;
  versions: Array<DocVersion & { markdown: string }>;
  comments: RawComment[];
}

export interface RawComment {
  id: number;
  version: number;
  anchor: string | null;
  quote: string | null;
  author: string;
  text: string;
  created_at: number;
  status: "open" | "resolved";
  replies: DocReply[];
}

const RAW: RawDoc[] = [
  {
    id: "DOC-5",
    title: "Docs and attachments",
    board: "board",
    space: "design",
    status: "in_review",
    approved: 3,
    review: 4,
    reviewer: "reviewer-claude-1",
    versions: [
      { version: 1, author: "claude-lead", reason: "First draft from the model doc", cause: null, created_at: T0, source: "upload", markdown: DOCS_V1 },
      { version: 2, author: "claude-lead", reason: "Add the caps table", cause: "Q-41", created_at: T0 + 6 * HOUR, source: "upload", markdown: DOCS_V2 },
      { version: 3, author: "claude-lead", reason: "Fold in the first review round", cause: "D-7", created_at: T0 + 30 * HOUR, source: "upload", markdown: DOCS_V3 },
      {
        version: 4,
        author: "codex-rev-3",
        reason: "Line-pair budget, attachments section, restore",
        cause: "Q-51",
        created_at: T0 + 52 * HOUR,
        source: "repo",
        repo: "agent-board",
        path: "docs/design/boards-spaces-model.md",
        commit_sha: "e21a96b4c0d8f7a1b2c3d4e5f60718293a4b5c6d",
        markdown: DOCS_V4,
      },
    ],
    comments: [
      {
        id: 1,
        version: 3,
        anchor: "p4",
        quote: "Over a cap, the answer is `too_large`.",
        author: "codex-rev-3",
        text: "What counts as over a cap when only the line-pair budget is exceeded? Say so here.",
        created_at: T0 + 34 * HOUR,
        status: "open",
        replies: [{ id: 2, author: "claude-lead", text: "Agreed. The budget joins the caps in the next version.", created_at: T0 + 40 * HOUR }],
      },
      {
        id: 3,
        version: 4,
        anchor: "doc-heading-versions",
        quote: "Versions",
        author: "reviewer-claude-1",
        text: "Please state what happens to approved_version when a restore is written.",
        created_at: T0 + 56 * HOUR,
        status: "open",
        replies: [],
      },
      {
        id: 4,
        version: 3,
        anchor: "p7",
        quote: "keeps approved_version",
        author: "owner",
        text: "Good. Keep it that way: the last approved text must stay readable.",
        created_at: T0 + 33 * HOUR,
        status: "resolved",
        replies: [{ id: 5, author: "claude-lead", text: "Done in v4, one click away.", created_at: T0 + 52 * HOUR }],
      },
      {
        id: 6,
        version: 4,
        anchor: "p10",
        quote: "Images and PDFs attach to a version.",
        author: "reviewer-claude-1",
        text: "Link the attachment caps (OD-S21) from here.",
        created_at: T0 + 57 * HOUR,
        status: "open",
        replies: [],
      },
    ],
  },
  {
    id: "DOC-3",
    title: "Self-join design",
    board: "board",
    space: "design",
    status: "approved",
    approved: 2,
    review: null,
    reviewer: null,
    versions: [
      {
        version: 1,
        author: "claude-lead",
        reason: "Snapshot of join-design.md",
        cause: null,
        created_at: T0 - 70 * HOUR,
        source: "repo",
        repo: "agent-board",
        path: "docs/design/join-design.md",
        commit_sha: "9c8b7a6f5e4d3c2b1a09f8e7d6c5b4a392817060",
        markdown: JOIN_V1,
      },
      {
        version: 2,
        author: "claude-lead",
        reason: "Leased coordinator, resume rules",
        cause: "T63",
        created_at: T0 - 20 * HOUR,
        source: "repo",
        repo: "agent-board",
        path: "docs/design/join-design.md",
        commit_sha: "e21a96b4c0d8f7a1b2c3d4e5f60718293a4b5c6d",
        markdown: JOIN_V2,
      },
    ],
    comments: [
      {
        id: 7,
        version: 1,
        anchor: "doc-heading-decisions",
        quote: "Decisions",
        author: "codex-rev-3",
        text: "Who holds the coordinator slot when the lease lapses?",
        created_at: T0 - 60 * HOUR,
        status: "resolved",
        replies: [{ id: 8, author: "claude-lead", text: "D4 added in v2.", created_at: T0 - 20 * HOUR }],
      },
    ],
  },
  {
    id: "DOC-4",
    title: "Web v2 docs tab notes",
    board: "board",
    space: "web",
    status: "draft",
    approved: null,
    review: null,
    reviewer: null,
    versions: [{ version: 1, author: "builder-sonnet-d3", reason: "Notes", cause: "T93", created_at: T0 + 60 * HOUR, source: "upload", markdown: NOTES_V1 }],
    comments: [],
  },
  {
    id: "DOC-2",
    title: "Presence design",
    board: "board",
    space: "design",
    status: "superseded",
    approved: 1,
    review: null,
    reviewer: null,
    versions: [{ version: 1, author: "claude-lead", reason: "Initial", cause: null, created_at: T0 - 200 * HOUR, source: "upload", markdown: PRESENCE_V1 }],
    comments: [],
  },
];

const parsed = new WeakMap<object, DocBody>();

function bodyOf(raw: RawDoc, version: number): DocBody | null {
  const found = raw.versions.find((candidate) => candidate.version === version);
  if (found === undefined) return null;
  let body = parsed.get(found);
  if (body === undefined) {
    body = parseMarkdown(version, found.markdown);
    parsed.set(found, body);
  }
  return body;
}

function textAt(blocks: Block[], anchor: string): string | null {
  const block = blocks.find((candidate) => candidate.anchor === anchor);
  return block === undefined ? null : blockText(block);
}

/** A comment is outdated when its anchor is gone or its block's text differs in the requested revision. */
export function isOutdated(raw: RawDoc, comment: { version: number; anchor: string | null }, viewing = raw.versions[raw.versions.length - 1].version): boolean {
  if (comment.anchor === null || comment.version === viewing) return false;
  const then = bodyOf(raw, comment.version);
  const now = bodyOf(raw, viewing);
  if (then === null || now === null) return true;
  const before = textAt(then.blocks, comment.anchor);
  return before === null || before !== textAt(now.blocks, comment.anchor);
}

function summary(raw: RawDoc): DocSummary {
  const last = raw.versions[raw.versions.length - 1];
  return {
    id: raw.id,
    title: raw.title,
    board: raw.board,
    space: raw.space,
    status: raw.status,
    current_version: last.version,
    approved_version: raw.approved,
    review_version: raw.review,
    reviewer: raw.reviewer,
    updated_at: last.created_at,
    open_comments: raw.comments.filter((comment) => comment.status === "open").length,
    resolved_comments: raw.comments.filter((comment) => comment.status === "resolved").length,
  };
}

/** Offset cursors, opaque to the UI. */
function page<T>(all: readonly T[], { cursor, limit }: PageRequest): Page<T> {
  const at = cursor === null ? 0 : Number(cursor);
  const end = at + limit;
  return {
    items: all.slice(at, end),
    next: end < all.length ? String(end) : null,
    prev: at > 0 ? String(Math.max(0, at - limit)) : null,
    total: all.length,
  };
}

function thread(raw: RawDoc, comment: RawComment): DocThread {
  const { replies, ...rest } = comment;
  return { ...rest, outdated: isOutdated(raw, comment), reply_count: replies.length };
}

const versionMeta = ({ markdown: _markdown, ...version }: RawDoc["versions"][number]): DocVersion => version;

export function createFixtureSource(docs: readonly RawDoc[] = RAW): DocsSource {
  const find = (id: string) => docs.find((candidate) => candidate.id === id);
  const ordered = [...docs].sort((a, b) => a.space.localeCompare(b.space) || a.id.localeCompare(b.id));
  const markdown = (id: string, version: number) => find(id)?.versions.find((candidate) => candidate.version === version)?.markdown ?? null;
  return {
    docs: async (request) => page(ordered.map(summary), request),
    doc: async (id) => {
      const raw = find(id);
      return raw === undefined ? null : summary(raw);
    },
    versions: async (id, request) => page([...(find(id)?.versions ?? [])].reverse().map(versionMeta), request),
    version: async (id, version) => {
      const found = find(id)?.versions.find((candidate) => candidate.version === version);
      return found === undefined ? null : versionMeta(found);
    },
    body: async (id, version) => {
      const raw = find(id);
      return raw === undefined ? null : bodyOf(raw, version);
    },
    raw: async (id, version) => markdown(id, version),
    diff: async (id, from, to) => {
      const a = markdown(id, from);
      const b = markdown(id, to);
      return a === null || b === null ? null : diffMarkdown(from, to, a, b);
    },
    threads: async (id, { status, anchor, ...request }) => {
      const raw = find(id);
      if (raw === undefined) return page([], request);
      const matching = raw.comments.filter((comment) => (status === undefined || comment.status === status) && (anchor === undefined || comment.anchor === anchor));
      return page(matching.map((comment) => thread(raw, comment)), request);
    },
    replies: async (id, threadId, request) => page(find(id)?.comments.find((comment) => comment.id === threadId)?.replies ?? [], request),
    blockComments: async (id, version) => {
      const raw = find(id);
      const body = raw === undefined ? null : bodyOf(raw, version);
      if (raw === undefined || body === null) return [];
      const anchors = new Set(body.blocks.map((block) => block.anchor));
      const counts = new Map<string, BlockComments>();
      for (const comment of raw.comments) {
        if (comment.anchor === null || !anchors.has(comment.anchor) || comment.version > version || isOutdated(raw, comment, version)) continue;
        const entry = counts.get(comment.anchor) ?? { anchor: comment.anchor, open: 0, total: 0 };
        entry.total += 1;
        if (comment.status === "open") entry.open += 1;
        counts.set(comment.anchor, entry);
      }
      return [...counts.values()];
    },
  };
}
