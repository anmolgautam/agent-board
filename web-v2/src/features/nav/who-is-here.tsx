import { TaskLink } from "../../components/ui/task-link";
import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement } from "react";
import type { QuietEntry, ReadNote, WhoEntry } from "../../app/shim/types";
import { Avatar } from "../../components/ui/avatar";

type Presence = { who: WhoEntry[]; activeCount: number; partial?: boolean; read?: ReadNote | null };
type Props = Presence & { quiet: QuietEntry[]; inactive: number };

function PresenceNotice({ read, folded = false }: { read: ReadNote; folded?: boolean }): ReactElement {
  if (read.status === "loading") {
    return (
      <span role="status" aria-label="Who is here: loading" title="Loading who is here…" className="text-[12px] text-t2">
        {folded ? "…" : "Loading who is here…"}
      </span>
    );
  }
  const message = read.stale ? "Could not refresh who is here. Showing what was loaded." : "Could not load who is here.";
  const retry = read.retrying ? "Retrying…" : "Retry";
  return (
    <div role="alert" aria-label={message} title={message} className="text-[12px] text-t2">
      <p>{folded ? (read.stale ? "Stale" : "Error") : message}</p>
      <button
        type="button"
        className="btn px-1.5 py-1 text-[11px] text-t1"
        aria-label={read.retrying ? "Retrying presence" : "Retry presence"}
        aria-disabled={read.retrying || undefined}
        onClick={read.retrying ? undefined : read.retry}
      >
        {folded && read.retrying ? "…" : retry}
      </button>
    </div>
  );
}

export function WhoIsHere({ who, quiet, inactive, activeCount, partial, read }: Props): ReactElement {
  const usable = !read || read.stale;
  return (
    <>
      <div className="mt-5 flex items-center justify-between px-2">
        <h2 className="sec">Who&apos;s here</h2>
        {usable && <span className="text-[12px] text-t3">{activeCount}{partial ? "+" : ""} active</span>}
      </div>
      {read && <div className="mt-1 px-2"><PresenceNotice read={read} /></div>}
      {usable && partial && (
        <p className="mt-1 px-2 text-[12px] text-t2">Showing the first {who.length + quiet.length + inactive} agents. Counts marked + are lower bounds.</p>
      )}
      {usable && <Roster who={who} quiet={quiet} inactive={inactive} partial={partial} />}
    </>
  );
}

function Roster({ who, quiet, inactive, partial }: Pick<Props, "who" | "quiet" | "inactive" | "partial">): ReactElement {
  return (
    <>
      <ul aria-label="Active agents" className="mt-1 space-y-px">
        {who.map((agent) => (
          <li key={agent.name} className="item flex items-center gap-2.5 px-2 py-[5px]" title={agent.name}>
            <Avatar name={agent.name} className="h-5 w-5 text-[8px]">
              {agent.live ? <span className="pres live" /> : agent.waiting ? <span className="pres wait" /> : null}
            </Avatar>
            <AgentName name={agent.name} className="min-w-0 truncate" />
            {agent.lead ? <span className="text-[11px] text-t3">lead</span> : null}
            <span className="mono ml-auto flex flex-none items-center gap-2 text-[11px] text-t3">
              {agent.task ? <TaskLink id={agent.task} /> : null}
              <span className="min-w-[1.6rem] whitespace-nowrap text-right">{agent.status}</span>
            </span>
          </li>
        ))}
      </ul>
      <h2 className="sec mt-4 px-2">Quiet</h2>
      <ul aria-label="Quiet agents" className="mt-1">
        {quiet.map((agent) => (
          <li key={agent.name} className="flex items-center gap-2.5 px-2 py-[3px] text-[12.5px] text-t3">
            <span className={`ac-${agent.slot} flex w-5 justify-center`}>
              <span className="adot" />
            </span>
            <AgentName name={agent.name} className="min-w-0 truncate" />
            <span className="mono ml-auto text-[11px]">{agent.status}</span>
          </li>
        ))}
      </ul>
      <p className="mt-1 flex items-center gap-2 px-2 py-1 text-[12.5px] text-t3">
        <span>Inactive</span> <span className="mono">{inactive}{partial ? "+" : ""}</span>
      </p>
    </>
  );
}

const STACK = 6;

/** The folded rail: a stack of the first few active agents and how many more there are. */
export function WhoStack({ who, activeCount, partial, read }: Presence): ReactElement {
  if (read && !read.stale) return <PresenceNotice read={read} folded />;
  const shown = who.slice(0, STACK);
  const more = Math.max(0, activeCount - shown.length);
  const label = `Who is here, ${partial ? "at least " : ""}${activeCount} active${read?.stale ? ", previously loaded" : ""}`;
  const remainder = partial ? "…" : more > 0 ? `+${more}` : null;
  return (
    <>
      {read && <PresenceNotice read={read} folded />}
      <div role="img" aria-label={label} title={partial ? label : undefined} className="flex flex-col items-center">
        <div className="flex flex-col items-center gap-1.5">
          {shown.map((agent) => (
            <Avatar key={agent.name} name={agent.name} className="h-6 w-6 text-[8px]">
              {agent.live ? <span className="pres live" /> : null}
            </Avatar>
          ))}
        </div>
        {remainder ? <span className="mono mt-1.5 text-[11px] text-t3">{remainder}</span> : null}
      </div>
    </>
  );
}
