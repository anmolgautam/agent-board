import type { ReactElement } from "react";
import { useStoppedAt } from "../../components/stopped-at";
import { TaskLink } from "../../components/ui/task-link";
import type { NeedsYou, PresenceItem } from "../../data";
import { PresencePages, presencePageLimit } from "../agents/presence-pages";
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
      {({ agents, status, refresh, refreshFailed, updatedAt }) => (
        <Section id="dashboard-reach" title="Can receive work">
          {agents.length === 0 && (status === "loading" || status === "error")
            ? <QueryNotice status={status} refresh={refresh} />
            : <Roster {...props} agents={agents} stale={refreshFailed} updatedAt={updatedAt} />}
        </Section>
      )}
    </PresencePages>
  );
}

function Roster({ agents, needs, taskHref, agentsHref, stale, updatedAt }: Omit<CanReceiveProps, "board"> & {
  agents: readonly PresenceItem[]; stale: boolean; updatedAt?: number;
}): ReactElement {
  const now = new Date();
  const read = updatedAt === undefined ? now : new Date(updatedAt);
  const late = { now, stale: useStoppedAt() !== null || stale };
  const own = agents.filter((agent) => !agent.helper_of && agent.status !== "ended");
  const known = own.filter(({ needs_you }) => needs_you === false).map((agent) => ({ agent, reach: reachOf(agent, read, agents, late) }));
  const can = known.filter(({ reach }) => REACHED.has(reach.key)).sort((a, b) => rank(a.agent) - rank(b.agent));
  const named = namedIn(needs);
  const cannot = known.filter(({ agent, reach }) => !REACHED.has(reach.key) && !named.has(agent.name)).length;
  const unknown = own.filter(({ needs_you }) => needs_you === null).length;
  const rest = [
    can.length > LISTED ? `${can.length - LISTED} more can.` : "",
    cannot > 0 ? `${cannot} more ${cannot === 1 ? "is" : "are"} not reachable, and no work waits for ${cannot === 1 ? "it" : "them"}.` : "",
    unknown === 0 ? "" : known.length === 0 ? "It is not known yet." : `For ${unknown} more it is not known yet.`,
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
      ) : unknown === 0 ? <p className="dashboard-muted">Nobody right now.</p> : null}
      {rest === "" ? null : <p className="dashboard-muted dashboard-reach-rest">{rest} See <a href={agentsHref} className="dashboard-link">Agents</a>.</p>}
    </>
  );
}
