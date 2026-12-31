import { TaskLink } from "../../components/ui/task-link";
import { AgentName } from "../../components/ui/agent-name";
import { useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from "react";
import { Avatar } from "../../components/ui/avatar";
import { RefreshFailed } from "../../components/last-updated";
import { useStoppedAt } from "../../components/stopped-at";
import { useLane, type Fix, type PresenceItem, type UnreachableAgent } from "../../data";
import { useTip } from "../../lib/use-tip";
import { WaitsFor } from "../needs/rows";
import { PresencePages, presencePageLimit } from "./presence-pages";
import { doingOf, reachOf, type Doing as Work, type Reach } from "./reach";
import "./agents.css";

type AgentsProps = {
  board?: string;
  taskHref?: (taskId: string) => string;
  /** Where an agent's name leads (All tasks filtered by it). Absent: the name stays plain text. */
  agentHref?: (name: string) => string;
};

/** The Status filter, in its sort order. The last one cuts across the others: the agents that stand under "Needs you". */
const statuses = [
  ["listening", "Listening"], ["starts", "Starts when asked"], ["held", "Wake limit reached"], ["busy", "Busy"], ["helper", "Run by another agent"],
  ["unreachable", "Not reachable"], ["unknown", "Not known yet"], ["stuck", "Has work that waits"],
] as const;
const statusOrder = new Map<string, number>(statuses.map(([status], index) => [status, index]));
/** What setTimeout can hold, about 24 days. */
const LONGEST_TIMER = 2 ** 31 - 1;
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

type Agent = PresenceItem;
/** `waiting`: what "Needs you" says of this agent. Null when that item is not among the ten the board sends. */
type Row = { agent: Agent; reach: Reach; doing: Work; waiting: UnreachableAgent | null };

function kindLabel(agent: Agent): string {
  if (agent.kind === "other") return agent.tool_name?.trim() ? agent.tool_name : "Other agent";
  return agent.kind === "cursor" ? "Grok Build" : agent.kind;
}

function inactive(agent: Agent): boolean {
  return agent.status === "ended" || agent.status === "not seen";
}

function TaskId({ id, taskHref }: { id: string; taskHref?: AgentsProps["taskHref"] }): ReactElement {
  return <TaskLink id={id} href={taskHref?.(id)} />;
}

/** A muted label on the status line. The full reason shows on hover, keyboard focus and phone tap (focus). */
function WakeHint({ short, full }: { short: string; full: ReactNode }): ReactElement {
  const tipId = useId();
  const tip = useTip();
  return (
    <span className="agent-wake" {...tip}>
      <button type="button" className="agent-wake-label" aria-describedby={tipId}>
        {short}
        <svg className="agent-wake-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false">
          <circle cx="8" cy="8" r="6.5" fill="none" stroke="currentColor" strokeWidth="1.3" />
          <path d="M8 7.2v4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
          <circle cx="8" cy="4.9" r=".9" fill="currentColor" />
        </svg>
      </button>
      <span id={tipId} role="tooltip" className="agent-wake-tip">{full}</span>
    </span>
  );
}

function Doing({ doing: { text, task, after, more }, taskHref }: { doing: Work; taskHref?: AgentsProps["taskHref"] }): ReactElement {
  return <p className="agent-doing">{text}{task && <> <TaskId id={task} taskHref={taskHref} /></>}{after}{more && ` ${more}`}</p>;
}

/** What makes an agent reachable again, as the board wrote it. The words to paste can be selected. */
function Steps({ fix: { say, text, then } }: { fix: Fix }): ReactElement {
  return <>{say}{text === null ? null : <> <code>{text}</code></>}{then === null ? null : ` ${then}`}</>;
}

function AgentRow({ row: { agent, reach, doing, waiting }, now, taskHref, agentHref }: {
  row: Row;
  now: Date;
  taskHref?: AgentsProps["taskHref"];
  agentHref?: AgentsProps["agentHref"];
}): ReactElement {
  // Work that waits is said once, below: not again as what the agent does, and never beside "Idle".
  const said = agent.needs_you && (doing.task === null || doing.task === waiting?.subject.id);
  const lastSeen = agent.last_seen_at ? new Date(agent.last_seen_at) : null;
  return (
    <li className="agent-row">
      <div className="agent-identity">
        <span aria-hidden="true"><Avatar name={agent.name} /></span>
        <div className="min-w-0">
          <h3 className="font-semibold">
            {agentHref
              ? <a className="agent-link" href={agentHref(agent.name)}><AgentName name={agent.name} /></a>
              : <AgentName name={agent.name} />}
          </h3>
          <p className="agent-meta">
            {kindLabel(agent)} · {agent.roles.length ? agent.roles.join(", ") : "Member"} · {agent.team ?? "Team unavailable"}
          </p>
        </div>
      </div>
      <div className="agent-state">
        <p className="agent-status" data-status={agent.needs_you ? "stuck" : reach.key}>
          <span>{reach.label}{reach.reason && ": "}</span>
          {reach.reason && (agent.fix ? <WakeHint short={reach.reason} full={<Steps fix={agent.fix} />} /> : reach.reason)}
        </p>
        {!said && <Doing doing={doing} taskHref={taskHref} />}
        {agent.needs_you && (
          <p className="agent-meta agent-alert">
            {waiting === null ? "Has work that waits" : <WaitsFor item={waiting} taskHref={taskHref} now={now} />}
          </p>
        )}
        {agent.needs_you && !reach.reason && agent.fix && <p className="agent-meta"><Steps fix={agent.fix} /></p>}
        <p className="agent-meta">
          Last seen {lastSeen && Number.isFinite(lastSeen.valueOf())
            ? <time dateTime={agent.last_seen_at ?? undefined}>{dateFormat.format(lastSeen)}</time>
            : "—"}
        </p>
      </div>
      <p className="agent-unread">
        <span className="font-mono" data-unread={agent.unread.count > 0}>
          {agent.unread.count}{agent.unread.capped && "+"}
        </span>{" "}
        <span className="agent-meta">unread</span>
      </p>
    </li>
  );
}

function AgentGroup({ name, rows, now, taskHref, agentHref }: {
  name: "Current" | "Inactive";
  rows: Row[];
  now: Date;
  taskHref?: AgentsProps["taskHref"];
  agentHref?: AgentsProps["agentHref"];
}): ReactElement | null {
  if (!rows.length) return null;
  const id = `agents-${name.toLowerCase()}`;
  return (
    <section className="agents-group" aria-labelledby={id}>
      <header className="flex items-baseline gap-2">
        <h2 id={id} className="text-base font-semibold">{name}</h2>
        <span className="agent-meta font-mono">{rows.length}</span>
      </header>
      <ul>{rows.map((row) => <AgentRow key={row.agent.name} row={row} now={now} taskHref={taskHref} agentHref={agentHref} />)}</ul>
    </section>
  );
}

/** Filterable roster of agents visible in the selected board. */
export function AgentsTab(props: AgentsProps = {}): ReactElement {
  return <AgentsRoster key={props.board} {...props} />;
}

function AgentsRoster({ board, taskHref, agentHref }: AgentsProps): ReactElement {
  const [status, setStatus] = useState("");
  const [team, setTeam] = useState("");
  const [sort, setSort] = useState("name");
  const [pages, setPages] = useState(presencePageLimit);
  const restoreFocus = useRef(false);

  function focusLoadedView(element: HTMLElement | null): void {
    if (!element || !restoreFocus.current) return;
    restoreFocus.current = false;
    element.focus();
  }

  function loadMore(): void {
    restoreFocus.current = true;
    setPages((limit) => limit + 1);
  }

  return (
    <PresencePages board={board} pages={pages}>
      {({ agents, status: presenceStatus, refresh, refreshFailed, updatedAt }) => {
        return <Roster agents={agents} board={board} taskHref={taskHref} agentHref={agentHref} team={team} setTeam={setTeam}
          status={status} setStatus={setStatus} sort={sort} setSort={setSort} presenceStatus={presenceStatus}
          refresh={refresh} refreshFailed={refreshFailed} updatedAt={updatedAt} loadMore={loadMore} focusLoadedView={focusLoadedView} />;
      }}
    </PresencePages>
  );
}

/** The clock now. Renders again when the next wake or wake limit ends, so its row says so without a new read. */
function useWakeEnds(agents: Agent[]): Date {
  const [, tick] = useState(0);
  const now = Date.now();
  const next = Math.min(...agents.flatMap(({ wake, wake_limit }) => [wake?.expires_at, wake_limit?.next_wake_at])
    .map((end) => Date.parse(end ?? "")).filter((end) => end > now));
  useEffect(() => {
    if (!Number.isFinite(next)) return;
    const timer = setTimeout(() => tick((count) => count + 1), Math.min(Math.max(next - Date.now(), 0) + 1, LONGEST_TIMER));
    return () => clearTimeout(timer);
  }, [next]);
  return new Date(now);
}

function Roster({ agents, board, taskHref, agentHref, team, setTeam, status, setStatus, sort, setSort,
  presenceStatus, refresh, refreshFailed, updatedAt, loadMore, focusLoadedView }: AgentsProps & {
  agents: Agent[];
  team: string;
  status: string;
  sort: string;
  setTeam: (value: string) => void;
  setStatus: (value: string) => void;
  setSort: (value: string) => void;
  presenceStatus: "loading" | "error" | "complete" | "partial";
  refresh: () => void;
  refreshFailed: boolean;
  updatedAt?: number;
  loadMore: () => void;
  focusLoadedView: (element: HTMLElement | null) => void;
}): ReactElement {
  const controlsId = useId();
  const teams = Array.from(new Set(agents.flatMap((agent) => agent.team === null ? [] : [agent.team]))).sort();
  const late = { now: useWakeEnds(agents), stale: useStoppedAt() !== null || refreshFailed };
  // Ages count from when the rows were read, so old rows never claim a newer "seen".
  const read = updatedAt === undefined ? late.now : new Date(updatedAt);
  const lost = useLane(board).data?.needs_you.unreachable.items ?? [];
  const all = agents.map((agent): Row => ({
    agent, reach: reachOf(agent, read, agents, late), doing: doingOf(agent, late.now), waiting: lost.find((item) => item.agent === agent.name) ?? null,
  }));
  const has = ({ agent, reach }: Row, key: string) => key === "stuck" ? agent.needs_you === true : reach.key === key;
  const available = statuses.filter(([key]) => all.some((row) => has(row, key)));
  const selectedStatus = available.some(([key]) => key === status) ? status : "";
  const rows = all.filter((row) => (!selectedStatus || has(row, selectedStatus)) && (!team || team === row.agent.team));
  rows.sort(({ agent: a, reach: reachA }, { agent: b, reach: reachB }) => {
    if (sort === "status") {
      const difference = (statusOrder.get(reachA.key) ?? 0) - (statusOrder.get(reachB.key) ?? 0);
      if (difference) return difference;
    }
    if (sort === "team") {
      if (a.team === null && b.team !== null) return 1;
      if (b.team === null && a.team !== null) return -1;
      const difference = (a.team ?? "").localeCompare(b.team ?? "");
      if (difference) return difference;
    }
    return a.name.localeCompare(b.name);
  });
  return (
    <div className="agents-tab">
      <header>
        <h1 className="sr-only" tabIndex={-1}
          ref={presenceStatus === "complete" ? focusLoadedView : undefined}>
          Agents
        </h1>
        <p className="agent-meta">{board ?? "All boards"}
          {presenceStatus === "complete" && ` · ${agents.length} agents`}
          {presenceStatus === "partial" && ` · ${agents.length}+ agents · Showing first ${agents.length}`}
        </p>
      </header>
      {refreshFailed && <RefreshFailed what="Agents" updatedAt={updatedAt} onRetry={refresh} />}
      {presenceStatus !== "loading" && <div className="agents-controls">
        <div>
          <label htmlFor={`${controlsId}-status`}>Status</label>
          <select id={`${controlsId}-status`} value={selectedStatus} onChange={(event) => setStatus(event.target.value)}>
            <option value="">All statuses</option>
            {available.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </div>
        <div>
          <label htmlFor={`${controlsId}-team`}>Team</label>
          <select id={`${controlsId}-team`} value={team} onChange={(event) => setTeam(event.target.value)}>
            <option value="">All teams</option>
            {teams.map((value) => <option key={value} value={value}>{value}</option>)}
          </select>
        </div>
        <div>
          <label htmlFor={`${controlsId}-sort`}>Sort by</label>
          <select id={`${controlsId}-sort`} value={sort} onChange={(event) => setSort(event.target.value)}>
            <option value="name">Name</option>
            <option value="status">Status</option>
            <option value="team">Team</option>
          </select>
        </div>
      </div>}

      <AgentGroup name="Current" rows={rows.filter(({ agent }) => !inactive(agent))} now={late.now} taskHref={taskHref} agentHref={agentHref} />
      <AgentGroup name="Inactive" rows={rows.filter(({ agent }) => inactive(agent))} now={late.now} taskHref={taskHref} agentHref={agentHref} />
      {(presenceStatus === "complete" || presenceStatus === "partial") && !rows.length && (
        <p role="status" className="agent-meta">{agents.length ? "No agents match these filters." : "No agents found."}</p>
      )}
      {presenceStatus === "error" && (
        <p className="agent-meta">
          Could not load the full roster.{" "}
          <button type="button" className="agents-link" ref={focusLoadedView} onClick={refresh}>Retry</button>
        </p>
      )}
      {presenceStatus === "loading" && <p role="status" className="agent-meta">Loading agents…</p>}
      {presenceStatus === "partial" && (
        <div>
          <button type="button" className="agents-link" ref={focusLoadedView} onClick={loadMore}>
            Load more agents
          </button>
        </div>
      )}
    </div>
  );
}
