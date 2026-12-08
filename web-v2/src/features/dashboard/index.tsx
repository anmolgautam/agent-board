import { TaskLink } from "../../components/ui/task-link";
import { BoardText } from "../../components/ui/board-text";
import type { ReactElement, ReactNode } from "react";
import { Card } from "../../components/ui/card";
import { useOverview, useTasks, type TaskState, type PresenceCount } from "../../data";
import { PresencePages, presencePageLimit } from "../agents/presence-pages";
import "./dashboard.css";

type DashboardProps = {
  board?: string;
  taskHref?: (taskId: string) => string;
};

const milestoneLabels: Readonly<Record<string, string>> = {
  "task.done": "Merged",
  "review.request": "Review requested",
  "task.create": "Task opened",
  "task.cancel": "Cancelled",
  "decision.answer": "Owner decision",
};

/** A close without a merge carries a null `merged_commit`. */
function doneLabel(payload: { merged_commit?: string | null } | undefined): string {
  return payload?.merged_commit === null ? "Closed without merge" : "Merged";
}

const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

function MilestoneDate({ value }: { value: string }): ReactElement | null {
  const date = new Date(value);
  if (!Number.isFinite(date.valueOf())) return null;
  return <time dateTime={value}>{dateFormat.format(date)}</time>;
}

function QueryNotice({ status, refresh }: { status: string; refresh: () => void }): ReactElement {
  if (status === "error") {
    return <p className="text-[var(--t2)] text-sm font-normal">Unavailable. <button type="button" className="dashboard-link" onClick={refresh}>Retry</button></p>;
  }

  return <p role="status" className="text-[var(--t2)] text-sm font-normal">Loading…</p>;
}

function combineCounts(counts: PresenceCount[]): PresenceCount {
  return counts.reduce(
    (total, value) => ({ count: total.count + value.count, capped: total.capped || value.capped }),
    { count: 0, capped: false },
  );
}

function formatCount({ count, capped }: PresenceCount): string {
  return capped ? `${count}+` : String(count);
}

function Section({ id, title, scrollable, owner, children }: {
  id: string;
  title: string;
  scrollable?: boolean;
  owner?: boolean;
  children: ReactNode;
}): ReactElement {
  return (
    <section className="dashboard-section" aria-labelledby={id} tabIndex={scrollable ? 0 : undefined}>
      <h2 id={id} className="mb-3 text-base font-semibold">
        {owner ? <span className="dashboard-owner-pill">{title}</span> : title}
      </h2>
      {children}
    </section>
  );
}

function TaskReference({ id, taskHref, children }: { id: string; taskHref?: DashboardProps["taskHref"]; children: ReactNode }): ReactElement {
  if (taskHref && /^T[0-9]+$/.test(id)) {
    return <a href={taskHref(id)} className="dashboard-link">{children}</a>;
  }
  return <span>{children}</span>;
}

/** Overview of work and owner actions for the selected board. */
export function DashboardTab({ board, taskHref }: DashboardProps = {}): ReactElement {
  const overview = useOverview(board);
  const mergeQueue = useTasks({ board, state: "passed_review", limit: 5 });
  const counts = overview.data?.counts;
  const count = (state: TaskState) => counts?.[state] ?? { count: 0, capped: false };
  const total = combineCounts(Object.entries(counts ?? {})
    .filter(([state]) => state !== "cancelled")
    .map(([, value]) => value));
  const done = count("done");
  const toMerge = count("passed_review");
  const cancelled = count("cancelled");
  const reviewsWaiting = count("in_review");
  const tasksInFlight = combineCounts([count("building"), count("fixing"), reviewsWaiting, count("blocked_owner")]);
  const progressIsCapped = done.capped || total.capped;
  const anyProgressCountCapped = progressIsCapped || toMerge.capped || cancelled.capped;
  const milestones = overview.data?.activity.items.flatMap((event) => {
    if (event.type === "verdict" && "result" in event.payload) {
      return [{ event, label: event.payload.result === "pass" ? "Review passed" : "Review findings" }];
    }
    const label = event.type === "task.done" ? doneLabel(event.payload) : milestoneLabels[event.type];
    return typeof label === "string" ? [{ event, label }] : [];
  }) ?? [];
  const pending = overview.data?.pending.items ?? [];
  const taskTitles = new Map(overview.data?.tasks.items.map(({ id, title }) => [id, title]));
  const unavailable = overview.status === "error" ? "Unavailable" : "Loading…";

  return (
    <div className="dashboard-tab">
      <header>
        <h1 className="text-xl font-semibold tracking-tight">Dashboard</h1>
        <p className="text-[var(--t2)]">{board ?? "All boards"}</p>
      </header>

      <div className="dashboard-layout">
        <div className="dashboard-needs">
          <Section id="dashboard-needs" title="Needs you" scrollable owner>
            <h3 className="dashboard-owner-heading">Ready to merge</h3>
            {mergeQueue.data ? (
              mergeQueue.data.items.length ? (
                <ul className="dashboard-list">
                  {mergeQueue.data.items.map((task) => (
                    <li key={task.id}>
                      <TaskLink className="dashboard-id" id={task.id} href={taskHref?.(task.id)} />
                      <TaskReference id={task.id} taskHref={taskHref}><BoardText text={task.title} inline /></TaskReference>
                    </li>
                  ))}
                </ul>
              ) : <p className="dashboard-muted">No tasks waiting to merge.</p>
            ) : <QueryNotice status={mergeQueue.status} refresh={mergeQueue.refresh} />}
            {mergeQueue.data?.next_cursor && <p className="dashboard-muted">Showing {mergeQueue.data.items.length} ready to merge.</p>}

            <h3 className="dashboard-owner-heading dashboard-owner-subgroup">Owner questions</h3>
            {overview.data ? (
              pending.length ? (
                <ul className="dashboard-list">
                  {pending.map((item) => (
                    <li key={item.id}>
                      <span className="dashboard-id">
                        <TaskLink id={item.thread_id} href={taskHref?.(item.thread_id)} />
                      </span>
                      <span><BoardText text={item.question} /></span>
                    </li>
                  ))}
                </ul>
              ) : <p className="dashboard-muted">No open owner questions.</p>
            ) : <QueryNotice status={overview.status} refresh={overview.refresh} />}
            {overview.data?.pending.next_cursor && <p className="dashboard-muted">Showing the latest {pending.length} questions.</p>}
          </Section>
        </div>

        <div className="dashboard-main">
          <Section id="dashboard-progress" title="Board progress">
            {counts ? (
              <>
                <div className="mb-2 dashboard-progress-label">
                  <p><strong>{formatCount(done)}</strong> of {formatCount(total)} tasks shipped</p>
                  <p className="dashboard-muted">{formatCount(toMerge)} to merge · {formatCount(cancelled)} cancelled</p>
                </div>
                {!progressIsCapped && (
                  <progress className="dashboard-progress" aria-label="Tasks shipped" max={total.count || 1} value={done.count} />
                )}
                {anyProgressCountCapped && <p className="dashboard-muted">Counts marked + are lower bounds.</p>}
              </>
            ) : <QueryNotice status={overview.status} refresh={overview.refresh} />}
          </Section>

          <div className="dashboard-metrics">
            <Metric label="Tasks in flight" value={counts ? formatCount(tasksInFlight) : unavailable}
              note={tasksInFlight.capped ? "Lower bound" : undefined} />
            <Metric label="Reviews waiting" value={counts ? formatCount(reviewsWaiting) : unavailable}
              note={reviewsWaiting.capped ? "Lower bound" : undefined} />
            <PresencePages board={board} pages={presencePageLimit}>
              {({ agents, status, refresh }) => {
                if (status === "error" || status === "loading") {
                  return <Metric label="Agents online" value={<QueryNotice status={status} refresh={refresh} />} />;
                }
                const online = agents.filter(({ status }) => status === "active" || status === "waiting").length;
                return <Metric label="Agents online" value={status === "partial" ? `${online}+` : online}
                  note={status === "partial" ? `Showing first ${agents.length} agents` : undefined} />;
              }}
            </PresencePages>
            <Metric label="Tokens today" value="—" note="Usage unavailable" />
          </div>

          <Section id="dashboard-milestones" title="Recent milestones" scrollable>
            {overview.data ? (
              milestones.length ? (
                <ol className="dashboard-list">
                  {milestones.map(({ event, label }) => (
                    <li key={event.id}>
                      <span className="dashboard-id"><MilestoneDate value={event.created_at} /></span>
                      <span>
                        <strong className="font-medium">{label}</strong>
                        {event.task_id && <> · <TaskLink id={event.task_id} href={taskHref?.(event.task_id)} />{taskTitles.has(event.task_id) && <> <TaskReference id={event.task_id} taskHref={taskHref}><BoardText inline text={taskTitles.get(event.task_id) ?? ""} /></TaskReference></>}</>}
                      </span>
                    </li>
                  ))}
                </ol>
              ) : <p className="dashboard-muted">No milestones in the latest activity.</p>
            ) : <QueryNotice status={overview.status} refresh={overview.refresh} />}
          </Section>
        </div>
      </div>
    </div>
  );
}

function Metric({ label, value, note }: { label: string; value: ReactNode; note?: string }): ReactElement {
  return (
    <Card className="h-full">
      <dl>
        <dt className="dashboard-muted">{label}</dt>
        <dd className="mt-1 text-lg font-semibold tabular-nums">{value}</dd>
        {note && <dd className="dashboard-muted">{note}</dd>}
      </dl>
    </Card>
  );
}
