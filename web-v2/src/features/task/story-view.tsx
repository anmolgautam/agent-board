import type { ReactElement } from "react";
import { EntryView, useMilestoneHref, type EntryContext } from "./entries";
import { formatRange } from "./format";
import { LinkIcon, MergeIcon, Tick } from "./icons";
import type { StoryGroup } from "./story-model";

function Node({ group }: { group: StoryGroup }): ReactElement {
  const open = group.stage === "findings" && group.entries.some((entry) => entry.type === "finding" && entry.fix === undefined);
  return (
    <span className="task-node" aria-hidden="true">
      {group.stage === "findings" ? <span className="task-dot task-dot-find" /> : open ? null : <Tick className="task-icon task-pass" />}
    </span>
  );
}

export function Milestone({ group, ctx, target }: { group: StoryGroup; ctx: EntryContext; target: boolean }): ReactElement {
  const milestoneHref = useMilestoneHref();
  return (
    <section id={group.anchor} tabIndex={-1} className="task-group" data-emphasis={group.emphasis} data-target={target}>
      <Node group={group} />
      <h3 className="task-ms">
        <span>{group.title}</span>
        {group.sha !== undefined && <span className="task-sha">{group.sha}</span>}
        <time>{formatRange(group.startAt, group.endAt, ctx.timeZone)}</time>
        <a className="task-anchor" href={milestoneHref(ctx.taskId, group.anchor)} aria-label={`Link to ${group.title}`}>
          <LinkIcon className="task-icon" />
        </a>
      </h3>
      <div className="task-entries">
        {group.entries.map((entry, index) => (
          <EntryView key={index} entry={entry} ctx={ctx} />
        ))}
      </div>
    </section>
  );
}

export function PendingOwner(): ReactElement {
  return (
    <section className="task-group task-pending-wrap">
      <span className="task-node task-node-owner" aria-hidden="true">
        <MergeIcon className="task-icon" />
      </span>
      <div className="task-pending">
        <p className="task-ms task-owner">Your merge</p>
        <span>Waiting for you</span>
      </div>
    </section>
  );
}
