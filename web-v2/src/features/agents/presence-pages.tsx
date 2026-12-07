import type { ReactElement } from "react";
import { usePresence, type PresenceItem } from "../../data";

export const presencePageLimit = 10;

type PresenceResult = {
  agents: PresenceItem[];
  status: "loading" | "error" | "complete" | "partial";
  refresh: () => void;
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
};

/** Follow presence cursors in order and retain subscriptions to the loaded pages. */
export function PresencePages(props: PresencePagesProps): ReactElement {
  return <PresencePage key={props.board} {...props} seen={[]} previous={[]} />;
}

function PresencePage({ board, pages, children, before, seen, previous }: PresencePageProps): ReactElement {
  const query = usePresence({ board, before, limit: 50 });
  const refresh = query.refresh;

  if (query.status === "error") return children({ agents: previous, status: "error", refresh });
  if (!query.data) return children({ agents: previous, status: "loading", refresh });

  const byName = new Map(previous.map((agent) => [agent.name, agent]));
  for (const agent of query.data.items) byName.set(agent.name, agent);
  const agents = [...byName.values()];
  const next = query.data.next_cursor;

  if (!next) return children({ agents, status: "complete", refresh });
  if (seen.includes(next)) return children({ agents, status: "error", refresh });
  if (pages === 1) return children({ agents, status: "partial", refresh });

  return (
    <PresencePage key={next} board={board} pages={pages - 1} children={children}
      before={next} seen={[...seen, next]} previous={agents} />
  );
}
