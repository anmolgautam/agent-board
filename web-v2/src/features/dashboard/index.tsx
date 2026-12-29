import { TaskLink } from "../../components/ui/task-link";
import { BoardText } from "../../components/ui/board-text";
import { useLayoutEffect, useRef, type ReactElement, type ReactNode } from "react";
import { RefreshFailed } from "../../components/last-updated";
import { Card } from "../../components/ui/card";
import { useLane, useOverview, type NeedsYou, type TaskState, type PresenceCount } from "../../data";
import { countLabel } from "../lane/model";
import { NEEDS_ALL } from "../needs/anchors";
import { Health, type OtherBoard } from "../needs/health";
import { Pointed, useMark } from "../needs/mark";
import { NeedsList } from "../needs/needs-list";
import { TaskReference } from "../needs/rows";
import { CanReceive } from "./can-receive";
import { QueryNotice, Section } from "./section";
import "./dashboard.css";

type DashboardProps = {
  board?: string;
  taskHref?: (taskId: string) => string;
  /** All tasks with the Needs you filter: the rest of a list that is cut here. */
  tasksHref?: string;
  /** The Agents page, for the agents that are not named here. */
  agentsHref?: string;
  /** The board's name in a sentence. Left out when there is only one board. */
  name?: string;
  /** The other boards, for what waits there. */
  others?: readonly OtherBoard[];
  /** The page's name, as the header shows it. */
  title?: string;
  /** The page's address: its anchor marks an item of "Needs you". */
  route?: { hash: string };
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

function combineCounts(counts: PresenceCount[]): PresenceCount {
  return counts.reduce(
    (total, value) => ({ count: total.count + value.count, capped: total.capped || value.capped }),
    { count: 0, capped: false },
  );
}

function formatCount({ count, capped }: PresenceCount): string {
  return capped ? `${count}+` : String(count);
}

function NeedsSection({ needs, children, ...links }: { needs?: NeedsYou; children: ReactNode } & Pick<DashboardProps, "taskHref" | "tasksHref" | "agentsHref">): ReactElement {
  const waiting = needs !== undefined && (needs.count > 0 || needs.capped);
  return (
    <Section id="dashboard-needs" title="Needs you" scrollable mark={useMark<HTMLElement>(NEEDS_ALL)} owner count={waiting ? countLabel(needs.count, needs.capped) : undefined}>
      {needs ? <NeedsList needs={needs} {...links} /> : children}
    </Section>
  );
}

/** Overview of work and owner actions for the selected board. */
export function DashboardTab({ title = "Dashboard", ...props }: DashboardProps = {}): ReactElement {
  return <Pointed value={props.route?.hash ?? ""}><Dashboard title={title} {...props} /></Pointed>;
}

function Dashboard({ board, taskHref, tasksHref, agentsHref, name, others = [], title }: DashboardProps): ReactElement {
  const page = useRef<HTMLDivElement>(null);
  // Needs you is at the top: another page's scroll position must not hide it. Before paint, so that an item the
  // address points to is brought on the screen after it.
  useLayoutEffect(() => {
    const main = page.current?.closest(".ab-main");
    if (main) main.scrollTop = 0;
  }, []);
  const overview = useOverview(board);
  const lane = useLane(board);
  const needs = lane.data?.needs_you;
  const counts = overview.data?.counts;
  const count = (state: TaskState) => counts?.[state] ?? { count: 0, capped: false };
  const total = combineCounts(Object.entries(counts ?? {})
    .filter(([state]) => state !== "cancelled" && state !== "backlog")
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
  const taskTitles = new Map(overview.data?.tasks.items.map(({ id, title }) => [id, title]));
  const unavailable = overview.status === "error" ? "Unavailable" : "Loading…";

  return (
    <div className="dashboard-tab" ref={page}>
      <header>
        <h1 className="sr-only">{title}</h1>
        <p className="dashboard-where"><Health needs={needs} name={name} board={board ?? "All boards"} others={others} /></p>
      </header>
      {overview.status === "error" && overview.data && (
        <RefreshFailed what="Dashboard" updatedAt={overview.updatedAt} onRetry={overview.refresh} />
      )}

      <div className="dashboard-layout">
        <div className="dashboard-needs">
          <NeedsSection needs={needs} taskHref={taskHref} tasksHref={tasksHref} agentsHref={agentsHref}>
            <QueryNotice status={lane.status} refresh={lane.refresh} />
          </NeedsSection>
          <CanReceive board={board} needs={needs} taskHref={taskHref} agentsHref={agentsHref} />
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

function Metric({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }): ReactElement {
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
