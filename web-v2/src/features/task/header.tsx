import { AgentName } from "../../components/ui/agent-name";
import { BoardText } from "../../components/ui/board-text";
import type { ReactElement } from "react";
import type { TaskDetail } from "./api-types";
import { TalkIcon } from "./icons";
import { Person } from "./message";
export interface TaskHeaderProps {
  detail: TaskDetail;
  /** What happens next, in one line. Null while the decision card says it. */
  next: string | null;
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
export function TaskHeader({ detail, next }: TaskHeaderProps): ReactElement {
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
            <BoardText text={next} names={[detail.next_to_act, detail.coordinator]} />
          </span>
        )}
      </div>
    </header>
  );
}
