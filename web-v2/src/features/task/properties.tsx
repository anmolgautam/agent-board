import { SafeLink } from "../../components/markdown";
import { LivePill, type LiveActivity } from "../../components/live-pill";
import { AgentName } from "../../components/ui/agent-name";
import { CommitId } from "../../components/ui/commit-id";
import type { ReactElement } from "react";
import type { EventAttachment } from "../../data/types";
import type { TaskDetail } from "./api-types";
import { personActivity, type WithActivity } from "../lane/live";
import { useMilestoneHref } from "./entries";
import { CommitIcon, FileIcon, ImageIcon, MergeIcon } from "./icons";
import { Person } from "./message";
import type { Entry, Story } from "./story-model";
import type { BoardEvent } from "./types";

const MAX_FILES = 8;
const PULL = /\/pull\/(\d+)/;

export interface FileRef {
  file: EventAttachment;
  /** The milestone that holds the event the file came with. */
  anchor: string;
  /** The event the file came with. */
  eventId: string;
}

function eventsOf(entry: Entry): BoardEvent[] {
  switch (entry.type) {
    case "message":
    case "finding":
    case "verdict":
      return [entry.event, ...entry.replies];
    case "question":
      return [entry.question, ...(entry.answer === undefined ? [] : [entry.answer]), ...entry.replies];
    case "chatter":
      return [];
  }
}

/** Every file in the loaded history, newest first, with the milestone its event sits in. */
export function filesOf(story: Story): FileRef[] {
  const files: FileRef[] = [];
  for (const group of story.groups) {
    for (const entry of group.entries) {
      for (const event of eventsOf(entry)) {
        for (const file of event.attachments ?? []) files.push({ file, anchor: group.anchor, eventId: event.id });
      }
    }
  }
  return files.reverse();
}

export interface PropertiesProps {
  taskId: string;
  detail: TaskDetail & WithActivity;
  /** The commit of the current review request, when it is loaded. */
  requestedCommit?: string;
  /** The newest pull request event, when it is loaded. */
  pr?: BoardEvent;
  files: FileRef[];
  /** Brings a file into view in the thread (opening its fold). A plain click uses it; other clicks follow the link. */
  onOpenFile?: (file: FileRef) => void;
}

function PersonRow({ name, role, live }: { name: string; role: string; live: LiveActivity | null }): ReactElement {
  return (
    <>
      <li className="task-prop-row" role="group" aria-label={`${role}: ${name}`}>
        <Person name={name} size="sm" />
        <AgentName name={name} />
        <span className="task-prop-note">{role}</span>
      </li>
      {live ? <li className="live-pill-row"><LivePill activity={live} showName={false} /></li> : null}
    </>
  );
}

function People({ detail }: { detail: TaskDetail & WithActivity }): ReactElement | null {
  const people = [
    { role: "Lead", name: detail.coordinator },
    { role: "Builder", name: detail.builder },
    { role: "Reviewer", name: detail.reviewer },
  ].filter((person): person is { role: string; name: string } => person.name !== null);
  if (people.length === 0) return null;
  return (
    <section className="task-prop" aria-label="Agents">
      <h4>Agents</h4>
      <ul>
        {people.map((person) => (
          <PersonRow key={person.role} name={person.name} role={person.role} live={personActivity(detail.activity, person.name)} />
        ))}
      </ul>
    </section>
  );
}

function Review({ detail, requestedCommit }: Pick<PropertiesProps, "detail" | "requestedCommit">): ReactElement | null {
  const verdict = detail.current_verdict;
  const commit = verdict?.payload.commit ?? requestedCommit;
  if (commit === undefined) return null;
  const note = verdict === null ? "requested" : verdict.payload.result === "pass" ? "passed" : "findings";
  return (
    <section className="task-prop" aria-label="Review">
      <h4>Review</h4>
      <ul>
        <li className="task-prop-row">
          <CommitIcon className="task-icon task-prop-icon" />
          <CommitId sha={commit} words />
          <span className="task-prop-note" data-tone={note === "passed" ? "pass" : undefined}>
            {note}
          </span>
        </li>
      </ul>
    </section>
  );
}

function PullRequest({ pr }: { pr?: BoardEvent }): ReactElement | null {
  if (pr === undefined) return null;
  const number = PULL.exec(pr.text)?.[1];
  return (
    <section className="task-prop" aria-label="Pull request">
      <h4>Pull request</h4>
      <ul>
        <li className="task-prop-row">
          <MergeIcon className="task-icon task-prop-icon" />
          <span className="task-mono">
            <SafeLink href={pr.text}>{number === undefined ? "Opened" : `#${number}`}</SafeLink>
          </span>
          {pr.sha !== undefined && <CommitId sha={pr.sha} className="task-prop-note" />}
        </li>
      </ul>
    </section>
  );
}

function Files({ taskId, files, onOpenFile }: Pick<PropertiesProps, "taskId" | "files" | "onOpenFile">): ReactElement | null {
  const href = useMilestoneHref();
  if (files.length === 0) return null;
  const shown = files.slice(0, MAX_FILES);
  return (
    <section className="task-prop" aria-label="Files">
      <h4>Files</h4>
      <ul>
        {shown.map((ref) => (
          <li key={ref.file.id}>
            <a
              className="task-prop-row task-prop-link"
              href={href(taskId, ref.anchor)}
              title={ref.file.filename}
              onClick={(event) => {
                if (onOpenFile === undefined || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                onOpenFile(ref);
              }}
            >
              {ref.file.media_type.startsWith("image/") ? <ImageIcon className="task-icon task-prop-icon" /> : <FileIcon className="task-icon task-prop-icon" />}
              <span className="task-prop-name">{ref.file.filename}</span>
            </a>
          </li>
        ))}
      </ul>
      {files.length > shown.length && <p className="task-prop-more">{files.length - shown.length} more in the thread</p>}
    </section>
  );
}

/**
 * The properties rail, at 1280 px and wider. Only facts with a real source: the agents from the task
 * detail, the reviewed commit, the pull request and the files in the loaded history. Branch names and
 * diff counts are not served, so they are not shown.
 */
export function Properties({ taskId, detail, requestedCommit, pr, files, onOpenFile }: PropertiesProps): ReactElement {
  return (
    <aside className="task-rail" aria-label="Properties">
      <People detail={detail} />
      <Review detail={detail} requestedCommit={requestedCommit} />
      <PullRequest pr={pr} />
      <Files taskId={taskId} files={files} onOpenFile={onOpenFile} />
    </aside>
  );
}
