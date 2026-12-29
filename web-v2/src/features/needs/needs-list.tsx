import type { ReactElement, ReactNode } from "react";
import { markdownLabel } from "../../components/markdown";
import { useStoppedAt } from "../../components/stopped-at";
import { BoardText } from "../../components/ui/board-text";
import { TaskLink } from "../../components/ui/task-link";
import type { NeedsYou } from "../../data";
import { nothingWaiting, STATE } from "./items";
import { RequestRow, TaskReference, UnreachableRow, WakeRow, type TaskHref } from "./rows";

function Group({ title, children }: { title: string; children: ReactNode }): ReactElement {
  return (
    <div className="dashboard-group">
      <h3 className="dashboard-owner-heading">{title}</h3>
      {children}
    </div>
  );
}

/** A bounded list says what it leaves out, and where that is. */
function Rest({ shown, count, href, page = "All tasks" }: { shown: number; count: number; href?: string; page?: string }): ReactElement | null {
  if (count <= shown) return null;
  return (
    <p className="dashboard-muted">
      Showing {shown} of {count}.{href === undefined ? null : <> See the rest in <a href={href} className="dashboard-link">{page}</a>.</>}
    </p>
  );
}

type NeedsListProps = {
  needs: NeedsYou;
  taskHref?: TaskHref;
  /** All tasks with the Needs you filter: the rest of a list of tasks that is cut here. */
  tasksHref?: string;
  /** The Agents page: the rest of a list of agents. */
  agentsHref?: string;
};

/**
 * The server's one list of what waits for the owner: the side list, the phone tab and the menu count the same
 * items. Only groups with something in them show; what holds up work comes first.
 */
export function NeedsList({ needs, taskHref, tasksHref, agentsHref }: NeedsListProps): ReactElement {
  const readAt = useStoppedAt();
  const { decisions, merges, wake_requests: requests, unreachable, wakes } = needs;
  const now = new Date();
  if (needs.count === 0 && !needs.capped) return <p className="dashboard-muted">{readAt === null ? "Nothing waits for you" : nothingWaiting(readAt)}</p>;
  // An agent whose wake works is not "not reachable": it has only given no answer.
  const silent = unreachable.items.filter(({ state }) => state === "no_answer");
  const lost = unreachable.items.filter(({ state }) => state !== "no_answer");
  return (
    <>
      {[{ title: STATE.not_reachable, items: lost }, { title: STATE.no_answer, items: silent }].map(({ title, items }) => items.length === 0 ? null : (
        <Group key={title} title={title}>
          <ul className="dashboard-list">{items.map((item) => <UnreachableRow key={item.agent} item={item} taskHref={taskHref} now={now} />)}</ul>
        </Group>
      ))}
      <Rest shown={unreachable.items.length} count={unreachable.count} href={agentsHref} page="Agents" />
      {merges.items.length === 0 ? null : (
        <Group title="Ready to merge">
          <ul className="dashboard-list">
            {merges.items.map((task) => (
              <li key={task.id}>
                <TaskLink className="dashboard-id" id={task.id} href={taskHref?.(task.id)} />
                <TaskReference id={task.id} taskHref={taskHref}><BoardText text={task.title} inline /></TaskReference>
              </li>
            ))}
          </ul>
          <Rest shown={merges.items.length} count={merges.count} href={tasksHref} />
        </Group>
      )}
      {decisions.items.length === 0 ? null : (
        <Group title="Owner questions">
          <ul className="dashboard-list">
            {decisions.items.map((item) => (
              <li key={item.decision_id}>
                <span className="dashboard-id"><TaskLink id={item.task.id} href={taskHref?.(item.task.id)} /></span>
                <span><BoardText text={markdownLabel(item.question)} /></span>
              </li>
            ))}
          </ul>
          <Rest shown={decisions.items.length} count={decisions.count} href={tasksHref} />
        </Group>
      )}
      {requests.items.length + wakes.items.length === 0 ? null : (
        <Group title="Wake">
          <ul className="dashboard-list">
            {wakes.items.filter(({ over }) => over).map((item) => <WakeRow key={item.agent} item={item} now={now} />)}
            {requests.items.map((request) => <RequestRow key={`request ${request.agent}`} request={request} />)}
            {wakes.items.filter(({ over }) => !over).map((item) => <WakeRow key={item.agent} item={item} now={now} />)}
          </ul>
          <Rest shown={requests.items.length + wakes.items.length} count={requests.count + wakes.count} href={agentsHref} page="Agents" />
        </Group>
      )}
      {needs.capped ? <p className="dashboard-muted dashboard-unsure">The board could not check everything. There may be more.</p> : null}
    </>
  );
}
