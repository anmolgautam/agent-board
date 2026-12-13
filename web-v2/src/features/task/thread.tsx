import type { ReactElement } from "react";
import { BEAT_LABEL } from "./beats";
import { foldChapter, type Block, type Chapter } from "./chapters";
import { EntryView, useMilestoneHref, type EntryContext } from "./entries";
import { formatRange } from "./format";
import { ChevronDown, LinkIcon } from "./icons";

function Permalink({ taskId, anchor, label }: { taskId: string; anchor: string; label: string }): ReactElement {
  const href = useMilestoneHref();
  return (
    <a className="task-anchor" href={href(taskId, anchor)} aria-label={`Link to ${label}`}>
      <LinkIcon className="task-icon" />
    </a>
  );
}

/**
 * A milestone's slice of a chapter. The slice that carries the milestone's anchor puts it on a
 * sub-heading, or on a quiet wrapper when a heading would only repeat the entries.
 */
function BlockView({ block, ctx }: { block: Block; ctx: EntryContext }): ReactElement {
  const { group } = block;
  const entries = block.entries.map((entry, index) => <EntryView key={`${group.anchor}-${index}`} entry={entry} ctx={ctx} />);
  if (block.mark === "wrap") {
    return (
      <div id={group.anchor} tabIndex={-1} className="task-mark" data-target={ctx.target === group.anchor}>
        {entries}
      </div>
    );
  }
  return (
    <>
      {block.mark === "heading" && (
        <h4 id={group.anchor} tabIndex={-1} className="task-sub" data-target={ctx.target === group.anchor}>
          <span>{group.title}</span>
          {group.sha !== undefined && <span className="task-sha">{group.sha}</span>}
          <Permalink taskId={ctx.taskId} anchor={group.anchor} label={group.title} />
        </h4>
      )}
      {entries}
    </>
  );
}

function ChapterView({ chapter, ctx, dim, owner }: { chapter: Chapter; ctx: EntryContext; dim: boolean; owner: boolean }): ReactElement {
  const fold = foldChapter(chapter);
  const label = BEAT_LABEL[chapter.beat];
  const openFold = ctx.target != null && fold.hiddenAnchors.includes(ctx.target);
  const blocks = (list: Block[], key: string) => list.map((block, index) => <BlockView key={`${key}-${index}`} block={block} ctx={ctx} />);
  return (
    <section
      className="task-chapter"
      id={chapter.id}
      tabIndex={chapter.id === undefined ? undefined : -1}
      data-beat={chapter.beat}
      data-dim={dim}
      data-owner={owner}
      data-target={chapter.id !== undefined && ctx.target === chapter.id}
      aria-label={label}
    >
      <span className="task-chapter-dot" aria-hidden="true" />
      <div className="min-w-0">
        <h3 className="task-chapter-h">
          <span>{label}</span>
          <time className="task-mono">{formatRange(chapter.startAt, chapter.endAt, ctx.timeZone)}</time>
          <Permalink taskId={ctx.taskId} anchor={chapter.anchor} label={label} />
        </h3>
        <div className="task-chapter-body">
          {blocks(fold.before, "b")}
          {fold.hiddenCount > 0 && (
            <details className="task-earlier" open={openFold}>
              <summary>
                <ChevronDown className="task-icon task-earlier-chev" />
                {fold.hiddenCount === 1 ? "1 earlier event" : `${fold.hiddenCount} earlier events`}
              </summary>
              <div className="task-earlier-body">{blocks(fold.hidden, "h")}</div>
            </details>
          )}
          {blocks(fold.after, "a")}
        </div>
      </div>
    </section>
  );
}

/**
 * The thread, told in chapters on a quiet left spine. The brief sits in secondary text once the story
 * has moved on; the last chapter carries the owner's ring while a decision of theirs is open.
 */
export function Thread({ chapters, ctx, ownerNext }: { chapters: Chapter[]; ctx: EntryContext; ownerNext: boolean }): ReactElement {
  return (
    <div className="task-chapters">
      {chapters.map((chapter, index) => (
        <ChapterView
          key={chapter.anchor}
          chapter={chapter}
          ctx={ctx}
          dim={chapter.beat === "brief" && chapters.length > 1}
          owner={ownerNext && index === chapters.length - 1}
        />
      ))}
    </div>
  );
}
