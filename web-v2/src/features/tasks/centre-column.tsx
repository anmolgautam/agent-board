import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement } from "react";
import type { Workspace } from "../../app/shim/types";
import { ActivityFeed } from "./activity-feed";
import { TaskGroups } from "./task-groups";

type Props = {
  data: Workspace;
  space: string;
  selectedId: string | null;
  onSpace: (id: string) => void;
  onLoadMore: (groupKey: string) => void;
};

/** The middle column: task groups by state with exact counts, then activity bursts. */
export function CentreColumn({ data, space, selectedId, onSpace, onLoadMore }: Props): ReactElement {
  const scope = data.spaces.find((item) => item.id === space);
  return (
    <>
      <div className="sticky-head flex h-11 items-center gap-2 border-b px-4 hr">
        <h1 className="text-[13.5px] font-semibold">{space === "all" ? data.board.label : (scope?.name ?? space)}</h1>
        <span className="text-[12.5px] text-t3">{space === "all" ? "All spaces" : `in ${data.board.label}`}</span>
        <span className="ml-auto text-[12px] text-t3">
          <AgentName name={data.board.lead} /> leads
        </span>
      </div>
      <TaskGroups groups={data.groups} selectedId={selectedId} onLoadMore={onLoadMore} />
      <ActivityFeed bursts={data.bursts} spaces={data.spaces} space={space} onSpace={onSpace} />
    </>
  );
}
