import { TaskLink } from "../../components/ui/task-link";
import { AgentName } from "../../components/ui/agent-name";
import { useEffect, useId, useRef, useState, type ReactElement } from "react";
import { Avatar } from "../../components/ui/avatar";
import type { PresenceItem, PresenceWake } from "../../data";
import { PresencePages, presencePageLimit } from "./presence-pages";
import "./agents.css";

type AgentsProps = {
  board?: string;
  taskHref?: (taskId: string) => string;
  /** Where an agent's name leads (All tasks filtered by it). Absent: the name stays plain text. */
  agentHref?: (name: string) => string;
};

const statuses = ["active", "waiting", "not listening", "quiet", "ended", "not seen"] as const;
const statusOrder = new Map<string, number>(statuses.map((status, index) => [status, index]));
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

type Agent = PresenceItem;

/** The status shown for an agent: "not listening" overrides the persisted status. */
function shownStatus(agent: Agent): string {
  return agent.not_listening ? "not listening" : agent.status;
}

function idleLabel(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes >= 60) return `${Math.floor(minutes / 60)} hr`;
  return minutes >= 1 ? `${minutes} min` : `${seconds} s`;
}

function kindLabel(agent: Agent): string {
  if (agent.kind === "other") return agent.tool_name?.trim() ? agent.tool_name : "Other agent";
  return agent.kind === "cursor" ? "Grok Build" : agent.kind;
}

function statusLabel(status: string): string {
  return status.charAt(0).toUpperCase() + status.slice(1);
}

function inactive(agent: Agent): boolean {
  return agent.status === "ended" || agent.status === "not seen";
}

function TaskId({ id, taskHref }: { id: string; taskHref?: AgentsProps["taskHref"] }): ReactElement {
  return <TaskLink id={id} href={taskHref?.(id)} />;
}

const wakeReasons: Record<NonNullable<PresenceWake["unavailable_reason"]>, { short: string; full: string }> = {
  terminal_channel_required: {
    short: "No idle wake",
    full: "Start this agent in Claude Code in a terminal with the board channel to wake it.",
  },
  channel_disconnected: {
    short: "Channel disconnected",
    full: "Channel disconnected. In Claude Code, open /mcp and reconnect agent-board.",
  },
  unsupported_tool: { short: "No idle wake", full: "This tool cannot be woken while idle yet." },
  codex_unavailable: { short: "Wake off", full: "Codex wake is off on this machine. See board wake show." },
};

/** The step that renews an expired wake; it differs by tool. */
function expiredWake(kind: Agent["kind"]): { short: string; full: string } {
  return {
    short: "Wake expired",
    full: kind === "claude"
      ? "Run board wake channel-setup again for this agent, then relaunch, enable and approve."
      : "Ask this agent to turn wake on again, and approve it if asked.",
  };
}

const wakeLabels: Record<Exclude<PresenceWake["state"], "off" | "expired">, string> = {
  pending: "Wake pending approval",
  approved: "Wake approved",
  verified: "Wake verified",
  stale: "Wake setup is stale",
  failed: "Wake setup failed",
  unavailable: "Wake unavailable",
};

/** A muted label on the status line. The full reason shows on hover, keyboard focus and phone tap (focus). */
function WakeHint({ short, full }: { short: string; full: string }): ReactElement {
  const tipId = useId();
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const active = hovered || focused;
  const engage = (): void => setDismissed(false);
  useEffect(() => {
    if (!active) return;
    const onKey = (event: KeyboardEvent): void => { if (event.key === "Escape") setDismissed(true); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [active]);
  return (
    <span className="agent-wake" data-dismissed={dismissed ? "" : undefined}
      onPointerEnter={() => { setHovered(true); engage(); }} onPointerLeave={() => setHovered(false)}
      onFocus={() => { setFocused(true); engage(); }} onBlur={() => setFocused(false)}>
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

function AgentWake({ wake }: { wake: Agent["wake"] }): ReactElement | null {
  if (!wake || wake.state === "off" || wake.state === "expired" || wake.unavailable_reason) return null;
  return <p className="agent-meta">{wakeLabels[wake.state]}</p>;
}

function AgentRow({ agent, taskHref, agentHref }: {
  agent: Agent;
  taskHref?: AgentsProps["taskHref"];
  agentHref?: AgentsProps["agentHref"];
}): ReactElement {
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
        <p className="agent-status" data-status={shownStatus(agent).replace(" ", "-")}>
          {agent.not_listening
            ? `Not listening · ${idleLabel(agent.not_listening.idle_seconds)}`
            : statusLabel(agent.status)}
          {agent.wake?.unavailable_reason && agent.wake.state !== "off" && <WakeHint {...wakeReasons[agent.wake.unavailable_reason]} />}
          {agent.wake?.state === "expired" && <WakeHint {...expiredWake(agent.kind)} />}
        </p>
        {agent.not_listening && (
          <p className="agent-meta agent-alert">
            {agent.not_listening.reason === "inbox_backlog"
              ? "Unread backlog too large to check; oldest unread"
              : "Oldest pending action"} {agent.not_listening.oldest_event}
            {agent.not_listening.oldest_task && <> on <TaskId id={agent.not_listening.oldest_task} taskHref={taskHref} /></>}
          </p>
        )}
        <p className="agent-meta">
          Last seen {lastSeen && Number.isFinite(lastSeen.valueOf())
            ? <time dateTime={agent.last_seen_at ?? undefined}>{dateFormat.format(lastSeen)}</time>
            : "—"}
        </p>
        <AgentWake wake={agent.wake} />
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

function AgentGroup({ name, rows, taskHref, agentHref }: {
  name: "Current" | "Inactive";
  rows: Agent[];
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
      <ul>{rows.map((agent) => <AgentRow key={agent.name} agent={agent} taskHref={taskHref} agentHref={agentHref} />)}</ul>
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
      {({ agents, status: presenceStatus, refresh }) => {
        return <Roster agents={agents} board={board} taskHref={taskHref} agentHref={agentHref} team={team} setTeam={setTeam}
          status={status} setStatus={setStatus} sort={sort} setSort={setSort} presenceStatus={presenceStatus}
          refresh={refresh} loadMore={loadMore} focusLoadedView={focusLoadedView} />;
      }}
    </PresencePages>
  );
}

function Roster({ agents, board, taskHref, agentHref, team, setTeam, status, setStatus, sort, setSort,
  presenceStatus, refresh, loadMore, focusLoadedView }: AgentsProps & {
  agents: Agent[];
  team: string;
  status: string;
  sort: string;
  setTeam: (value: string) => void;
  setStatus: (value: string) => void;
  setSort: (value: string) => void;
  presenceStatus: "loading" | "error" | "complete" | "partial";
  refresh: () => void;
  loadMore: () => void;
  focusLoadedView: (element: HTMLElement | null) => void;
}): ReactElement {
  const controlsId = useId();
  const teams = Array.from(new Set(agents.flatMap((agent) => agent.team === null ? [] : [agent.team]))).sort();
  const availableStatuses = new Set<string>(agents.map(shownStatus));
  const selectedStatus = availableStatuses.has(status) ? status : "";
  const rows = agents.filter((agent) =>
    (!selectedStatus || selectedStatus === shownStatus(agent)) && (!team || team === agent.team)
  );
  rows.sort((a, b) => {
    if (sort === "status") {
      const difference = (statusOrder.get(shownStatus(a)) ?? statuses.length) - (statusOrder.get(shownStatus(b)) ?? statuses.length);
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
      {presenceStatus !== "loading" && <div className="agents-controls">
        <div>
          <label htmlFor={`${controlsId}-status`}>Status</label>
          <select id={`${controlsId}-status`} value={selectedStatus} onChange={(event) => setStatus(event.target.value)}>
            <option value="">All statuses</option>
            {statuses.filter((value) => availableStatuses.has(value)).map((value) => <option key={value} value={value}>{statusLabel(value)}</option>)}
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

      <AgentGroup name="Current" rows={rows.filter((agent) => !inactive(agent))} taskHref={taskHref} agentHref={agentHref} />
      <AgentGroup name="Inactive" rows={rows.filter(inactive)} taskHref={taskHref} agentHref={agentHref} />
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
