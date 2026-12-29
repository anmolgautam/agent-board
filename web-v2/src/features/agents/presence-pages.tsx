import type { ReactElement } from "react";
import { usePresence, type PresenceItem } from "../../data";

export const presencePageLimit = 10;

export type PresenceResult = {
  agents: PresenceItem[];
  status: "loading" | "error" | "complete" | "partial";
  /** Reads the failed pages again; the page that is still missing when none failed behind its rows. */
  refresh: () => void;
  /** A page could not refresh: its rows stay, from `updatedAt`. */
  refreshFailed: boolean;
  /** When the oldest page on screen was read. */
  updatedAt?: number;
};

type PresencePagesProps = {
  board?: string;
  pages: number;
  children: (result: PresenceResult) => ReactElement;
};

type PresencePageProps = PresencePagesProps & {
  before?: string;
  seen: string[];
  previous: PresenceItem[];
  /** The refreshes to repeat for the pages before this one. */
  failed: (() => void)[];
  oldest?: number;
};

/** Follow presence cursors in order and retain subscriptions to the loaded pages. */
export function PresencePages(props: PresencePagesProps): ReactElement {
  return <PresencePage key={props.board} {...props} seen={[]} previous={[]} failed={[]} />;
}

function PresencePage({ board, pages, children, before, seen, previous, failed, oldest }: PresencePageProps): ReactElement {
  const query = usePresence({ board, before, limit: 50 });

  const failures = query.status === "error" ? [...failed, query.refresh] : failed;
  const times = [oldest, query.updatedAt].filter((at) => at !== undefined);
  const facts = {
    refresh: () => { for (const again of failures.length ? failures : [query.refresh]) again(); },
    refreshFailed: failed.length > 0 || (query.status === "error" && query.data !== undefined),
    updatedAt: times.length ? Math.min(...times) : undefined,
  };
  if (!query.data) return children({ agents: previous, status: query.status === "error" ? "error" : "loading", ...facts });

  const byName = new Map(previous.map((agent) => [agent.name, agent]));
  for (const agent of query.data.items) byName.set(agent.name, agent);
  const agents = [...byName.values()];
  const next = query.data.next_cursor;

  if (!next) return children({ agents, status: "complete", ...facts });
  if (seen.includes(next)) return children({ agents, status: "error", ...facts });
  if (pages === 1) return children({ agents, status: "partial", ...facts });

  return (
    <PresencePage key={next} board={board} pages={pages - 1} children={children}
      before={next} seen={[...seen, next]} previous={agents} failed={failures} oldest={facts.updatedAt} />
  );
}
