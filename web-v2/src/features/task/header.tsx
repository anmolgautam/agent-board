import { AgentName } from "../../components/ui/agent-name";
import { BoardText } from "../../components/ui/board-text";
import { CommitId } from "../../components/ui/commit-id";
import type { ReactElement } from "react";
import type { TaskDetail } from "./api-types";
import { TalkIcon } from "./icons";
import { Person } from "./message";
export interface TaskHeaderProps {
  detail: TaskDetail;
  /** What happens next, in one line. Null while the decision card says it. */
  next: string | null;
  /** The commit that `next` names, whole or short. */
  commit?: string;
}

/** The next step, with the commit it names as a commit and not as text. */
function NextStep({ detail, next, commit }: TaskHeaderProps & { next: string }): ReactElement {
  const names = [detail.next_to_act, detail.coordinator];
  const written = commit === undefined ? undefined : [commit, commit.slice(0, 7)].find((text) => next.includes(text));
  if (commit === undefined || written === undefined) return <BoardText text={next} names={names} />;
  const at = next.indexOf(written);
  return (
    <>
      <BoardText text={next.slice(0, at)} names={names} />
      <CommitId sha={commit} words />
      <BoardText text={next.slice(at + written.length)} names={names} />
    </>
  );
}

/** Who builds it for whom, from the latest task detail. */
function Byline({ detail }: { detail: TaskDetail }): ReactElement {
  const { builder, coordinator } = detail;
  return (
    <span className="task-byline-who">
      {builder !== null && <Person name={builder} size="sm" />}
      <span>
        {builder === null ? "No builder yet" : <AgentName name={builder} />}
        {coordinator !== null && (
          <>
            {builder === null ? " · " : " for "}
            <AgentName name={coordinator} />
          </>
        )}
      </span>
    </span>
  );
}

/** A discussion task: its group is `discussion`. It is talk, not work, so it has no story line. */
export function isDiscussion(detail: TaskDetail): boolean {
  return detail.task_group === "discussion";
}

/** The title, who it is for, and in one line what happens next. */
export function TaskHeader({ detail, next, commit }: TaskHeaderProps): ReactElement {
  return (
    <header className="task-head">
      <h2 id="task-title-heading" className="task-title">
        <BoardText text={detail.title} />
      </h2>
      <div className="task-byline">
        {isDiscussion(detail) && (
          <span className="task-kind">
            <TalkIcon className="task-icon" />
            Discussion
          </span>
        )}
        <Byline detail={detail} />
        {next !== null && (
          <span className="task-next" aria-label="What happens next" role="note">
            <NextStep detail={detail} next={next} commit={commit} />
          </span>
        )}
      </div>
    </header>
  );
}
