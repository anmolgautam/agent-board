import { agentHue } from "../../lib/agent-colour";
import { TaskLink } from "../../components/ui/task-link";
import { BoardText } from "../../components/ui/board-text";
import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement } from "react";
import type { Burst, Space } from "../../app/shim/types";
import { Icon, type IconName } from "../../components/icon";

const KIND: Record<Burst["kind"], { tone: string; icon: IconName } | null> = {
  owner: { tone: "text-owner", icon: "merge" },
  merge: { tone: "text-pass", icon: "merge" },
  pass: { tone: "text-pass", icon: "check" },
  post: null,
};

type Props = { bursts: Burst[]; spaces: Space[]; space: string; onSpace: (id: string) => void };

/** Recent activity folded into one row per task burst. The scope is the same space the rail selects. */
export function ActivityFeed({ bursts, spaces, space, onSpace }: Props): ReactElement {
  return (
    <section aria-label="Activity">
      <div className="sticky-head flex h-10 items-center gap-2 border-y px-4 hr">
        <h2 className="text-[13px] font-semibold">Activity</h2>
        <span className="text-[12px] text-t3">last 30 min</span>
        <select
          aria-label="Activity scope"
          value={space}
          onChange={(event) => onSpace(event.target.value)}
          className="btn ml-auto h-7 px-2 text-[12px] text-t1"
        >
          {spaces.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </div>
      {bursts.length === 0 ? (
        <p className="px-4 py-6 text-center text-[12.5px] text-t3">Nothing in this space in the last 30 minutes.</p>
      ) : (
        <ol className="pb-6">
          {bursts.map((burst) => {
            const kind = KIND[burst.kind];
            return (
              <li key={burst.id} className={burst.fresh ? "burst fresh" : "burst"}>
                <div className="flex items-center gap-2">
                  <TaskLink id={burst.task} className="mono flex-none text-[11.5px]" />
                  <span className="truncate text-[13px] font-medium text-t1">{burst.title !== burst.task && <BoardText text={burst.title} />}</span>
                  <time className="mono ml-auto flex-none text-[11.5px] text-t3">{burst.time}</time>
                </div>
                <p className="mt-1 text-[12.5px] leading-[18px] text-t2">
                  <AgentName name={burst.last} header /> <BoardText text={burst.text} />
                </p>
                <div className="mt-1.5 flex items-center gap-2.5 text-[11.5px] text-t3">
                  {burst.milestone && kind ? (
                    <span className={`status ${kind.tone}`}>
                      <Icon name={kind.icon} className="h-3 w-3" />
                      {burst.milestone}
                    </span>
                  ) : null}
                  <span>{burst.events === 1 ? "1 event" : `${burst.events} events`}</span>
                  {space === "all" ? <span>in {burst.space === "general" ? "General" : burst.space}</span> : null}
                  <span className="ml-auto flex items-center gap-1" role="img" aria-label={`${burst.who.length} agents`}>
                    {burst.who.map((person) => (
                      <span key={person.name} className={`adot ${agentHue(person.name)}`} title={person.name} />
                    ))}
                  </span>
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
