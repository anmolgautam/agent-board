import type { ReactElement } from "react";
import { readTime } from "../../components/last-updated";
import { useStoppedAt } from "../../components/stopped-at";
import { TaskLink } from "../../components/ui/task-link";
import type { NeedsYou, PresenceItem } from "../../data";
import { PresencePages, presencePageLimit, type PresenceResult } from "../agents/presence-pages";
import { doingOf, reachOf, type ReachKey } from "../agents/reach";
import type { TaskHref } from "../needs/rows";
import { QueryNotice, Section } from "./section";

const LISTED = 8;
/** How an agent gets work that comes now. */
const REACHED: ReadonlySet<ReachKey> = new Set(["listening", "starts", "busy"]);

/** The agents "Needs you" names because their wake is over or waits for approval. */
const namedIn = (needs: NeedsYou | undefined): Set<string> =>
  new Set([...(needs?.wakes.items ?? []).filter(({ over }) => over), ...(needs?.wake_requests.items ?? [])].map(({ agent }) => agent));

/** The lead first, then who has work. */
const rank = (agent: PresenceItem): number => (agent.roles.includes("lead") ? 0 : agent.claims.length + agent.reviews_owed.length > 0 ? 1 : 2);

type CanReceiveProps = { board?: string; needs?: NeedsYou; taskHref?: TaskHref; agentsHref?: string };

/**
 * Who gets the next task when it comes, and how, in the words of the Agents page. An agent is named once: one that
 * work waits for stands under "Needs you", and of the others that nobody can reach only the number is said.
 */
export function CanReceive(props: CanReceiveProps): ReactElement {
  return (
    <PresencePages board={props.board} pages={presencePageLimit}>
      {(read) => (
        <Section id="dashboard-reach" title="Can receive work">
          {read.agents.length === 0 && (read.status === "loading" || read.status === "error")
            ? <QueryNotice status={read.status} refresh={read.refresh} />
            : <Roster {...props} {...read} />}
        </Section>
      )}
    </PresencePages>
  );
}

/** What was not read, so that the section never says more than it knows. Nothing after a complete, fresh read. */
function Unread({ agents, status, refresh, refreshFailed, stopped }: PresenceResult & { stopped: boolean }): ReactElement | null {
  if (status === "loading") return <p role="status" className="dashboard-muted">Loading the other agents…</p>;
  if (status === "error" || (refreshFailed && !stopped)) {
    return (
      <p className="dashboard-muted">
        {status === "error" ? "Could not load every agent." : "Could not refresh."}
        {stopped ? null : <> <button type="button" className="dashboard-link" onClick={refresh}>Retry</button></>}
      </p>
    );
  }
  return status === "partial" ? <p className="dashboard-muted">Only the first {agents.length} agents were checked.</p> : null;
}

function Roster({ needs, taskHref, agentsHref, ...result }: Omit<CanReceiveProps, "board"> & PresenceResult): ReactElement {
  const { agents, status, refreshFailed, updatedAt } = result;
  const now = new Date();
  const read = updatedAt === undefined ? now : new Date(updatedAt);
  const stopped = useStoppedAt() !== null;
  const late = { now, stale: stopped || refreshFailed };
  const complete = status === "complete";
  const own = agents.filter((agent) => !agent.helper_of && agent.status !== "ended");
  const known = own.filter(({ needs_you }) => needs_you === false).map((agent) => ({ agent, reach: reachOf(agent, read, agents, late) }));
  const can = known.filter(({ reach }) => REACHED.has(reach.key)).sort((a, b) => rank(a.agent) - rank(b.agent));
  const named = namedIn(needs);
  const cannot = known.filter(({ agent, reach }) => !REACHED.has(reach.key) && !named.has(agent.name)).length;
  const unknown = own.filter(({ needs_you }) => needs_you === null).length;
  // A page that is missing can hold more of each.
  const [atLeast, forSome] = complete ? ["", "For "] : ["At least ", "For at least "];
  const rest = [
    can.length > LISTED ? `${atLeast}${can.length - LISTED} more can.` : "",
    cannot > 0 ? `${atLeast}${cannot} more ${cannot === 1 ? "is" : "are"} not reachable, and no work waits for ${cannot === 1 ? "it" : "them"}.` : "",
    unknown === 0 ? "" : known.length === 0 ? "It is not known yet." : `${forSome}${unknown} more it is not known yet.`,
  ].filter(Boolean).join(" ");
  return (
    <>
      {can.length > 0 ? (
        <ul className="dashboard-reach">
          {can.slice(0, LISTED).map(({ agent, reach }) => {
            const doing = doingOf(agent, now);
            return (
              <li key={agent.name}>
                <span className="dashboard-reach-who">
                  <span className="font-medium">{agent.name}</span>
                  <span className="dashboard-muted">{doing.text}{doing.task && <> <TaskLink id={doing.task} href={taskHref?.(doing.task)} /></>}{doing.after}{doing.more && ` ${doing.more}`}</span>
                </span>
                <span className="dashboard-muted">{reach.label}</span>
              </li>
            );
          })}
        </ul>
      ) : complete && unknown === 0 ? <p className="dashboard-muted">{late.stale ? `Nobody at ${readTime(read, now)}.` : "Nobody right now."}</p> : null}
      {rest === "" ? null : <p className="dashboard-muted dashboard-reach-rest">{rest} <a href={agentsHref} className="dashboard-link">Agents</a></p>}
      <Unread {...result} stopped={stopped} />
    </>
  );
}
