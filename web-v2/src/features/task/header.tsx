import { AgentName } from "../../components/ui/agent-name";
import { BoardText } from "../../components/ui/board-text";
import type { ReactElement } from "react";
import type { TaskDetail } from "./api-types";
import { Person } from "./message";
import type { Next } from "./next";

export interface TaskHeaderProps {
  detail: TaskDetail;
  next: Next;
  /** An owner decision is open: the next step is drawn in the owner colour. */
  ownerNext: boolean;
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

/** The title, who it is for, and in one line what happens next. */
export function TaskHeader({ detail, next, ownerNext }: TaskHeaderProps): ReactElement {
  return (
    <header className="task-head">
      <h2 id="task-title-heading" className="task-title">
        <BoardText text={detail.title} />
      </h2>
      <div className="task-byline">
        <Byline detail={detail} />
        <span className="task-next" data-owner={ownerNext} aria-label="What happens next" role="note">
          <BoardText text={next.lead} names={[detail.next_to_act, detail.coordinator]} />
        </span>
      </div>
    </header>
  );
}
