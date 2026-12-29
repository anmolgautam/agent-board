import { TaskLink } from "../../components/ui/task-link";
import { markdownLabel } from "../../components/markdown";
import { BoardText } from "../../components/ui/board-text";
import { useLayoutEffect, useRef, type ReactElement, type ReactNode } from "react";
import { lastUpdated, RefreshFailed } from "../../components/last-updated";
import { useStoppedAt } from "../../components/stopped-at";
import { Card } from "../../components/ui/card";
import { useCopy } from "../../components/use-copy";
import { useLane, useOverview, type NeedsYou, type TaskState, type PresenceCount, type WakeRequest } from "../../data";
import { PresencePages, presencePageLimit } from "../agents/presence-pages";
import { countLabel } from "../lane/model";
import { NEEDS_ALL, needsAnchor } from "../needs/anchors";
import { Pointed, useMark } from "../needs/mark";
import "./dashboard.css";

type DashboardProps = {
  board?: string;
  taskHref?: (taskId: string) => string;
  /** All tasks with the Needs you filter: the rest of a list that is cut here. */
  tasksHref?: string;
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

function Section({ id, title, scrollable, mark, owner, count, children }: {
  id: string;
  title: string;
  count?: string;
  scrollable?: boolean;
  /** From `useMark`, for a section that an address can point to. */
  mark?: ReturnType<typeof useMark<HTMLElement>>;
  owner?: boolean;
  children: ReactNode;
}): ReactElement {
  return (
    <section {...mark} className="dashboard-section" aria-labelledby={id} tabIndex={scrollable ? 0 : mark?.tabIndex}>
      <h2 id={id} className="mb-3 text-base font-semibold">
        {owner ? (
          <span className="dashboard-owner-pill">{title}{count === undefined ? null : <> <span className="dashboard-owner-count">{count}</span></>}</span>
        ) : title}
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

/** A bounded list says what it leaves out, and where that is. */
function Rest({ shown, count, href }: { shown: number; count: number; href?: string }): ReactElement | null {
  if (count <= shown) return null;
  return (
    <p className="dashboard-muted">
      Showing {shown} of {count}.{href === undefined ? null : <> See the rest in <a href={href} className="dashboard-link">All tasks</a>.</>}
    </p>
  );
}

function WakeRow({ request }: { request: WakeRequest }): ReactElement {
  const [state, copy] = useCopy(request.command);
  return (
    <li {...useMark<HTMLLIElement>(needsAnchor("request", request.agent))} className="dashboard-wake">
      <p><strong className="font-medium">{request.agent}</strong> wants the board to start it when it is needed. To approve, run this on your computer:</p>
      <div className="dashboard-command">
        <code>{request.command}</code>
        <button type="button" className="dashboard-copy" aria-label={`Copy the command for ${request.agent}`} onClick={copy}>Copy</button>
        <span role="status" className="dashboard-muted">
          {state === "copied" ? "Copied" : state === "failed" ? "Could not copy. Select the command." : ""}
        </span>
      </div>
    </li>
  );
}

/** The server's one list of what waits for the owner: the sidebar and the phone tab count the same items. */
function NeedsYouLists({ needs, taskHref, tasksHref }: { needs: NeedsYou } & Pick<DashboardProps, "taskHref" | "tasksHref">): ReactElement {
  const { decisions, merges, wake_requests: requests } = needs;
  return (
    <>
      <h3 className="dashboard-owner-heading">Ready to merge</h3>
      {merges.items.length ? (
        <ul className="dashboard-list">
          {merges.items.map((task) => (
            <li key={task.id}>
              <TaskLink className="dashboard-id" id={task.id} href={taskHref?.(task.id)} />
              <TaskReference id={task.id} taskHref={taskHref}><BoardText text={task.title} inline /></TaskReference>
            </li>
          ))}
        </ul>
      ) : <p className="dashboard-muted">No tasks waiting to merge.</p>}
      <Rest shown={merges.items.length} count={merges.count} href={tasksHref} />

      <h3 className="dashboard-owner-heading dashboard-owner-subgroup">Owner questions</h3>
      {decisions.items.length ? (
        <ul className="dashboard-list">
          {decisions.items.map((item) => (
            <li key={item.decision_id}>
              <span className="dashboard-id"><TaskLink id={item.task.id} href={taskHref?.(item.task.id)} /></span>
              <span><BoardText text={markdownLabel(item.question)} /></span>
            </li>
          ))}
        </ul>
      ) : <p className="dashboard-muted">No open owner questions.</p>}
      <Rest shown={decisions.items.length} count={decisions.count} href={tasksHref} />

      {(requests.items.length > 0 || needs.capped) && (
        <>
          <h3 className="dashboard-owner-heading dashboard-owner-subgroup">Wake requests</h3>
          <ul className="dashboard-list">{requests.items.map((request) => <WakeRow key={request.agent} request={request} />)}</ul>
          <Rest shown={requests.items.length} count={requests.count} />
          {needs.capped && <p className="dashboard-muted">The board could not check every wake request. The Agents page shows each agent that needs your approval.</p>}
        </>
      )}
    </>
  );
}

function NeedsSection({ needs, taskHref, tasksHref, children }: { needs?: NeedsYou; children: ReactNode } & Pick<DashboardProps, "taskHref" | "tasksHref">): ReactElement {
  return (
    <Section id="dashboard-needs" title="Needs you" scrollable mark={useMark<HTMLElement>(NEEDS_ALL)} owner count={needs && countLabel(needs.count, needs.capped)}>
      {needs ? <NeedsYouLists needs={needs} taskHref={taskHref} tasksHref={tasksHref} /> : children}
    </Section>
  );
}

/** Overview of work and owner actions for the selected board. */
export function DashboardTab({ title = "Dashboard", ...props }: DashboardProps = {}): ReactElement {
  return <Pointed value={props.route?.hash ?? ""}><Dashboard title={title} {...props} /></Pointed>;
}

function Dashboard({ board, taskHref, tasksHref, title }: DashboardProps): ReactElement {
  const stopped = useStoppedAt() !== null;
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
        <p className="text-[var(--t2)]">{board ?? "All boards"}</p>
      </header>
      {overview.status === "error" && overview.data && (
        <RefreshFailed what="Dashboard" updatedAt={overview.updatedAt} onRetry={overview.refresh} />
      )}

      <div className="dashboard-layout">
        <div className="dashboard-needs">
          <NeedsSection needs={needs} taskHref={taskHref} tasksHref={tasksHref}>
            <QueryNotice status={lane.status} refresh={lane.refresh} />
          </NeedsSection>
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
              {({ agents, status, refresh, refreshFailed, updatedAt }) => {
                if (status === "error" || status === "loading") {
                  return <Metric label="Agents online" value={<QueryNotice status={status} refresh={refresh} />} />;
                }
                const online = agents.filter(({ status }) => status === "active" || status === "waiting").length;
                return <Metric label="Agents online" value={status === "partial" ? `${online}+` : online}
                  note={refreshFailed && !stopped
                    ? <>{lastUpdated(updatedAt)} <button type="button" className="dashboard-link" onClick={refresh}>Retry</button></>
                    : status === "partial" ? `Showing first ${agents.length} agents` : undefined} />;
              }}
            </PresencePages>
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
