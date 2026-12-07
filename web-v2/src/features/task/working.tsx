import { TaskLink } from "../../components/ui/task-link";
import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement } from "react";
import { Person } from "./message";
import type { Working } from "./story-model";

/**
 * Shown only for agents with a fresh heartbeat or claim renewal on this task.
 *
 * Renders nothing without signal data. The API has no signal feed yet (`TaskData` always passes an
 * empty list), so an empty `working` list cannot prove that nobody is working, and saying so would
 * state an absence the data does not support.
 */
export function WorkingNow({ taskId, working }: { taskId: string; working: Working[] }): ReactElement | null {
  if (working.length === 0) return null;
  return (
    <ul className="task-working">
      {working.map((item) => (
        <li key={item.agent} role="status" className="task-typing">
          <Person name={item.agent} size="sm" />
          <span className="task-dots motion" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span>
            <AgentName name={item.agent} /> is working on <TaskLink id={taskId} />{" "}
            <span className="task-muted">{item.kind === "run_heartbeat" ? "heartbeat" : "claim renewed"} {item.ageSeconds}s ago</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
