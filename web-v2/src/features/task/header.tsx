import { TaskLink } from "../../components/ui/task-link";
import { BoardText } from "../../components/ui/board-text";
import type { ReactElement } from "react";
import type { TaskDetail } from "./api-types";
import { Person } from "./message";
import { MergeIcon, Tick } from "./icons";
import type { Next } from "./next";
import type { Chip, Story } from "./story-model";
import { STAGE_LABEL, type Stage, type TaskSummary } from "./types";

const RING_LENGTH = 2 * Math.PI * 8;

function StageRing({ done, total }: { done: number; total: number }): ReactElement {
  const filled = total === 0 ? 0 : (RING_LENGTH * done) / total;
  return (
    <span className="task-ring" role="img" aria-label={`${done} of ${total} stages done`}>
      <svg viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="10" cy="10" r="8" className="task-ring-track" />
        <circle cx="10" cy="10" r="8" className="task-ring-fill" strokeDasharray={`${filled.toFixed(1)} ${(RING_LENGTH - filled).toFixed(1)}`} />
      </svg>
      <span className="task-mono">
        {done}/{total}
      </span>
    </span>
  );
}

function ChipView({ chip, current, owner }: { chip: Chip; current: boolean; owner: boolean }): ReactElement {
  const label = chip.label ?? STAGE_LABEL[chip.stage];
  if (current) {
    const icon = chip.stage === "merge" ? <MergeIcon className="task-chip-icon" /> : null;
    // A current step that already has a milestone keeps its link.
    return chip.anchor === undefined ? (
      <span className="task-chip" data-state="current" data-owner={owner} aria-current="step">
        {icon}
        {label}
      </span>
    ) : (
      <a className="task-chip" data-state="current" data-owner={owner} aria-current="step" href={`#${chip.anchor}`}>
        {icon}
        {label}
      </a>
    );
  }
  if (chip.state === "done" || chip.state === "open") {
    return (
      <a className="task-chip" data-state={chip.state} href={`#${chip.anchor}`}>
        {chip.state === "open" ? <span className="task-dot task-dot-find" aria-hidden="true" /> : <Tick className="task-chip-icon" />}
        {label}
        {chip.state === "open" && chip.count !== undefined ? ` ${chip.count}` : ""}
      </a>
    );
  }
  return (
    <span className="task-chip" data-state="todo">
      {label}
    </span>
  );
}

function Role({ label, name }: { label: string; name: string | null }): ReactElement {
  return (
    <span className="task-stack" aria-label={`${label}: ${name ?? "unassigned"}`} role="group">
      {name !== null && <Person name={name} size="sm" />}
    </span>
  );
}

/** The current roles, always from the latest task detail. */
function People({ detail }: { detail: TaskDetail }): ReactElement {
  return (
    <span className="task-people">
      <Role label="Build" name={detail.builder} />
      <span aria-hidden="true">→</span>
      <Role label="Review" name={detail.reviewer} />
      <span aria-hidden="true">·</span>
      <Role label="Lead" name={detail.coordinator} />
    </span>
  );
}

const RISK_LABEL = { high: "High risk", normal: "Normal risk", low: "Low risk" } as const;

export interface TaskHeaderProps {
  /** Display metadata (risk, gate) only. */
  task: TaskSummary;
  detail: TaskDetail;
  story: Story;
  next: Next;
  /** The open workflow step, from the task detail; none once the task is finished. */
  current: Stage | null;
}

export function TaskHeader({ task, detail, story, next, current }: TaskHeaderProps): ReactElement {
  return (
    <header className="task-head">
      <div className="task-head-row">
        <TaskLink id={detail.id} className="task-mono task-id" />
        <h2 id="task-title-heading" className="task-title"><BoardText text={detail.title} /></h2>
        {task.risk !== undefined && (
          <span className="task-status" data-tone={task.risk === "high" ? "find" : "plain"}>
            <span className={task.risk === "high" ? "task-dot task-dot-find" : "task-dot"} aria-hidden="true" />
            {RISK_LABEL[task.risk]}
          </span>
        )}
        {task.gate !== undefined && (
          <span className="task-gate">
            <Tick className="task-icon task-pass" />
            {task.gate}
          </span>
        )}
        <StageRing done={story.done} total={story.total} />
      </div>
      <div className="task-head-row">
        <ol className="task-chips" aria-label="Task flow">
          {story.chips
            .filter((chip) => chip.state !== "skipped" || chip.stage === current)
            .map((chip) => (
              <li key={chip.stage}>
                <ChipView chip={chip} current={chip.stage === current} owner={next.needsOwner} />
              </li>
            ))}
        </ol>
        <People detail={detail} />
      </div>
    </header>
  );
}

export function NextBanner({ next, names }: { next: Next; names?: (string | null)[] }): ReactElement {
  return (
    <section className="task-next" aria-label="What happens next" data-owner={next.needsOwner}>
      <MergeIcon className="task-next-icon" />
      <p>
        <span className="task-next-lead"><BoardText text={next.lead} names={names} /></span> <span className="task-next-detail"><BoardText text={next.detail} /></span>
      </p>
      {next.needsOwner ? (
        <span className="task-needs">
          <i aria-hidden="true" />
          Needs you
        </span>
      ) : (
        <span className="task-next-tag">No action from you</span>
      )}
    </section>
  );
}
