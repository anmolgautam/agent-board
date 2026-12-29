import { useState, type ReactElement } from "react";
import { CommitId } from "../../components/ui/commit-id";
import { BEAT_LABEL } from "./beats";
import type { Chapter } from "./chapters";
import { foldChapter, type Block, type Fold } from "./fold";
import { EntryView, LoneReply, useMilestoneHref, type EntryContext } from "./entries";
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

/** A reply right after another reply to the same parent shares that reply's context line. */
function continues(items: Block["items"], index: number): boolean {
  const item = items[index];
  const previous = items[index - 1];
  return item.type === "reply" && previous?.type === "reply" && previous.parent === item.parent;
}

/**
 * A milestone's slice of a chapter, always one wrapper element, so its rows stay mounted when the
 * slice gains or loses the milestone's anchor. The slice that carries the anchor puts it on a
 * sub-heading, or on the wrapper itself when a heading would only repeat the entries.
 */
function BlockView({ block, ctx }: { block: Block; ctx: EntryContext }): ReactElement {
  const { group } = block;
  const wrap = block.mark === "wrap";
  return (
    <div
      className="task-block"
      data-mark={block.mark}
      id={wrap ? group.anchor : undefined}
      tabIndex={wrap ? -1 : undefined}
      data-target={wrap && ctx.target === group.anchor}
    >
      {block.mark === "heading" && (
        <h4 id={group.anchor} tabIndex={-1} className="task-sub" data-target={ctx.target === group.anchor}>
          <span>{group.title}</span>
          {group.sha !== undefined && <CommitId sha={group.sha} words className="task-sha" />}
          <Permalink taskId={ctx.taskId} anchor={group.anchor} label={group.title} />
        </h4>
      )}
      {block.items.map((item, index) =>
        item.type === "entry" ? (
          <EntryView key={item.key} entry={item.entry} ctx={ctx} />
        ) : (
          <LoneReply key={item.key} event={item.event} parent={item.parent} answer={item.answer} continued={continues(block.items, index)} ctx={ctx} />
        ),
      )}
    </div>
  );
}

const blocks = (list: Block[], ctx: EntryContext) => list.map((block) => <BlockView key={block.key} block={block} ctx={ctx} />);

/**
 * The "N earlier events" disclosure. Its events mount only while it is open, so a long history costs
 * nothing until asked for. A deep link or a file link to something inside opens it.
 */
function Earlier({ fold, ctx }: { fold: Fold; ctx: EntryContext }): ReactElement {
  const wanted = (ctx.target != null && fold.hiddenAnchors.includes(ctx.target)) || (ctx.reveal != null && fold.hiddenEvents.includes(ctx.reveal.id));
  // The reader's own toggle wins until the next deep link or file link.
  const [toggled, setToggled] = useState<{ cause: unknown; open: boolean } | null>(null);
  const cause = ctx.reveal ?? ctx.target;
  const open = toggled !== null && toggled.cause === cause ? toggled.open : wanted || (toggled?.open ?? false);
  return (
    <details className="task-earlier" open={open} onToggle={(event) => {
      const now = event.currentTarget.open;
      if (now !== open) setToggled({ cause, open: now });
    }}>
      <summary>
        <ChevronDown className="task-icon task-earlier-chev" />
        {fold.hiddenCount === 1 ? "1 earlier event" : `${fold.hiddenCount} earlier events`}
      </summary>
      {open && <div className="task-earlier-body">{blocks(fold.hidden, ctx)}</div>}
    </details>
  );
}

function ChapterView({ chapter, ctx, dim, owner }: { chapter: Chapter; ctx: EntryContext; dim: boolean; owner: boolean }): ReactElement {
  const fold = foldChapter(chapter);
  const label = BEAT_LABEL[chapter.beat];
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
          {blocks(fold.before, ctx)}
          {fold.hiddenCount > 0 && <Earlier fold={fold} ctx={ctx} />}
          {blocks(fold.after, ctx)}
        </div>
      </div>
    </section>
  );
}

/**
 * The thread, told in chapters on a quiet left spine. The brief sits in secondary text once the story
 * has moved on; the last chapter carries the owner's ring while a decision of theirs is open.
 * `replaying` is set only on a finished task: true while the replay is before its last step,
 * when the newest row is lifted and the earlier ones are dimmed.
 */
export function Thread({ chapters, ctx, ownerNext, replaying }: { chapters: Chapter[]; ctx: EntryContext; ownerNext: boolean; replaying?: boolean }): ReactElement {
  return (
    <div className="task-chapters" data-replaying={replaying === undefined ? undefined : replaying}>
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
