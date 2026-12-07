import { BoardText } from "../../components/ui/board-text";
import { AgentName } from "../../components/ui/agent-name";
import { useState, type ReactElement } from "react";
import { commentLabel, formatTime } from "./format";
import { clip, FIELD, REPLIES_PAGE, THREADS_MOUNTED, THREADS_PAGE } from "./limits";
import { DocLink } from "./nav";
import { docsHref } from "./route";
import type { DocsSource } from "./source";
import type { DocSummary, DocThread, Page } from "./types";
import { useLoad, useLoadedPageFocus, type Loaded } from "./use-load";

/** Earlier and later controls for one cursor page; nothing when it is the only page. */
function PageButtons({ page, noun, onCursor }: { page: Page<unknown>; noun: string; onCursor: (cursor: string | null) => void }): ReactElement | null {
  if (page.prev === null && page.next === null) return null;
  return (
    <div className="docs-list-pages">
      <button type="button" className="docs-btn" disabled={page.prev === null} onClick={() => onCursor(page.prev)}>Earlier {noun}</button>
      <button type="button" className="docs-btn" disabled={page.next === null} onClick={() => onCursor(page.next)}>Later {noun}</button>
    </div>
  );
}

function Replies({ source, docId, thread }: { source: DocsSource; docId: string; thread: DocThread }): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const page = useLoad(`replies:${docId}:${thread.id}:${cursor ?? ""}`, () => source.replies(docId, thread.id, { cursor, limit: REPLIES_PAGE }));
  const focus = useLoadedPageFocus(page.state);
  const turn = (next: string | null) => {
    focus.requestFocus();
    setCursor(next);
  };
  if (page.state !== "ready") return <div className="docs-note" ref={focus.region} tabIndex={-1}>{page.state === "error" ? "Could not load replies." : "Loading replies…"}</div>;
  return (
    <div className="docs-replies" ref={focus.region} tabIndex={-1}>
      {page.data.items.map((reply) => (
        <div className="docs-reply" key={reply.id}>
          <header>
            <AgentName name={clip(reply.author, FIELD.author)} header />
            <time dateTime={new Date(reply.created_at * 1000).toISOString()}>{formatTime(reply.created_at)}</time>
          </header>
          <p><BoardText limit={8} text={clip(reply.text, FIELD.comment)} /></p>
        </div>
      ))}
      <PageButtons page={page.data} noun="replies" onCursor={turn} />
    </div>
  );
}

interface ThreadProps {
  source: DocsSource;
  docId: string;
  thread: DocThread;
  active: boolean;
  anchorHref: string | null;
  readVersion: number | null;
  expanded: boolean;
  onExpand: (id: number | null) => void;
}

function Thread({ source, docId, thread, active, anchorHref, readVersion, expanded, onExpand }: ThreadProps): ReactElement {
  const outdated = thread.outdated && thread.version !== readVersion;
  return (
    <article className="docs-thread" id={`thread-${thread.id}`} data-active={active ? "true" : undefined} data-outdated={outdated ? "true" : undefined}>
      <header>
        <AgentName name={clip(thread.author, FIELD.author)} header />
        <time dateTime={new Date(thread.created_at * 1000).toISOString()}>{formatTime(thread.created_at)}</time>
      </header>
      <p className="docs-label">
        <span>{commentLabel({ ...thread, outdated })}</span>
        {anchorHref !== null ? <> · <DocLink href={anchorHref}>Go to section</DocLink></> : null}
      </p>
      {thread.quote !== null ? <blockquote>{clip(thread.quote, FIELD.quote)}</blockquote> : null}
      <p><BoardText limit={8} text={clip(thread.text, FIELD.comment)} /></p>
      {thread.reply_count > 0 ? (
        <button type="button" className="docs-link-btn" aria-expanded={expanded} onClick={() => onExpand(expanded ? null : thread.id)}>
          {expanded ? "Hide replies" : `Show ${thread.reply_count} ${thread.reply_count === 1 ? "reply" : "replies"}`}
        </button>
      ) : null}
      {expanded ? <Replies source={source} docId={docId} thread={thread} /> : null}
    </article>
  );
}

interface ListProps {
  source: DocsSource;
  docId: string;
  anchors: ReadonlySet<string>;
  activeAnchor: string | null;
  readVersion: number | null;
  expanded: number | null;
  onExpand: (id: number | null) => void;
}

function threadHref({ docId, anchors, readVersion }: ListProps, thread: DocThread): string | null {
  if (thread.anchor === null) return null;
  if (readVersion === thread.version && anchors.has(thread.anchor)) return `#${thread.anchor}`;
  return docsHref(docId, { version: thread.version, anchor: thread.anchor });
}

/** One cursor page of threads. Replies load only for the one expanded thread. */
function ThreadPage({ load, props, noun, empty, onCursor }: { load: Loaded<Page<DocThread>>; props: ListProps; noun: string; empty: string; onCursor: (cursor: string | null) => void }): ReactElement {
  const focus = useLoadedPageFocus(load.state);
  const turn = (next: string | null) => {
    focus.requestFocus();
    onCursor(next);
  };
  if (load.state !== "ready") return <div className="docs-note" ref={focus.region} tabIndex={-1}>{load.state === "error" ? "Could not load comments." : "Loading comments…"}</div>;
  if (load.data.items.length === 0) return <div className="docs-note" ref={focus.region} tabIndex={-1}>{empty}</div>;
  return (
    <div ref={focus.region} tabIndex={-1}>
      {load.data.items.map((thread) => (
        <Thread key={thread.id} source={props.source} docId={props.docId} thread={thread} active={thread.anchor !== null && thread.anchor === props.activeAnchor}
          anchorHref={threadHref(props, thread)} readVersion={props.readVersion} expanded={props.expanded === thread.id} onExpand={props.onExpand} />
      ))}
      <PageButtons page={load.data} noun={noun} onCursor={turn} />
    </div>
  );
}

function OpenThreads(props: ListProps): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const load = useLoad(`threads:${props.docId}:open:${cursor ?? ""}`, () => props.source.threads(props.docId, { status: "open", cursor, limit: THREADS_PAGE }));
  return <ThreadPage load={load} props={props} noun="threads" empty="No open comments." onCursor={setCursor} />;
}

function ResolvedThreads(props: ListProps): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const load = useLoad(`threads:${props.docId}:resolved:${cursor ?? ""}`, () => props.source.threads(props.docId, { status: "resolved", cursor, limit: THREADS_PAGE }));
  return <ThreadPage load={load} props={props} noun="resolved" empty="No resolved comments." onCursor={setCursor} />;
}

function AnchorThreads({ anchor, ...props }: ListProps & { anchor: string }): ReactElement {
  const [cursor, setCursor] = useState<string | null>(null);
  const load = useLoad(`threads:${props.docId}:at:${anchor}:${cursor ?? ""}`, () => props.source.threads(props.docId, { anchor, cursor, limit: THREADS_MOUNTED }));
  return <ThreadPage load={load} props={props} noun="threads" empty="No comments on this section." onCursor={setCursor} />;
}

/**
 * Read-only in v1 (writing waits for B16). At most `THREADS_MOUNTED` threads are mounted: one page of open threads and,
 * only while expanded, one page of resolved ones; or one page of the threads on a selected block.
 */
export function CommentsPanel({ source, summary, anchors, activeAnchor, readVersion, selected, onClear }: {
  source: DocsSource;
  summary: DocSummary;
  anchors: ReadonlySet<string>;
  activeAnchor: string | null;
  readVersion: number | null;
  /** A block whose marker was chosen: show only its threads. */
  selected: { anchor: string; key: number } | null;
  onClear: () => void;
}): ReactElement {
  const [resolvedOpen, setResolvedOpen] = useState(false);
  const [expanded, setExpanded] = useState<number | null>(null);
  const props: ListProps = { source, docId: summary.id, anchors, activeAnchor, readVersion, expanded, onExpand: setExpanded };
  return (
    <section className="docs-comments" aria-label="Comments">
      <h3 className="docs-side-title">Comments <span className="docs-count">{summary.open_comments} open</span></h3>
      {selected !== null ? (
        <>
          <div className="docs-comments-at">
            <span>On this section</span>
            <button type="button" className="docs-btn" onClick={onClear}>All comments</button>
          </div>
          <AnchorThreads key={`${selected.anchor}:${selected.key}`} {...props} anchor={selected.anchor} />
        </>
      ) : (
        <>
          {summary.open_comments + summary.resolved_comments === 0 ? <p className="docs-note">No comments yet.</p> : <OpenThreads {...props} />}
          {summary.resolved_comments > 0 ? (
            <div className="docs-resolved">
              <button type="button" className="docs-link-btn" aria-expanded={resolvedOpen} onClick={() => setResolvedOpen(!resolvedOpen)}>
                Resolved ({summary.resolved_comments})
              </button>
              {resolvedOpen ? <ResolvedThreads {...props} /> : null}
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
