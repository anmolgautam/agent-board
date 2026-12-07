import { AgentName } from "../components/ui/agent-name";
import type { ReactElement } from "react";
import { ActivityFeed } from "../features/tasks/activity-feed";
import { TaskGroups } from "../features/tasks/task-groups";
import { Notice } from "./states";
import type { Issue } from "./shim/use-workspace";
import type { Workspace } from "./shim/types";

type Props = {
  data: Workspace;
  space: string;
  selectedId: string | null;
  onSpace: (id: string) => void;
  onLoadMore: (groupKey: string) => void;
  /** The activity read, when it is loading or failed: the feed is then not drawn as empty. */
  activity: Issue | undefined;
};

/**
 * The middle column, as `features/tasks/centre-column` composes it, with one difference: when the activity
 * read is not usable the feed's "nothing in the last 30 minutes" copy is replaced by the read's state, and a
 * failed refresh of a feed already shown is named above it. Its Retry repeats the activity read only.
 */
export function Centre({ data, space, selectedId, onSpace, onLoadMore, activity }: Props): ReactElement {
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
      {activity === undefined || activity.stale ? (
        <>
          {activity?.stale ? <Notice compact kind="alert" text="Could not refresh activity. Showing what was loaded." onRetry={activity.retry} retrying={activity.retrying} /> : null}
          <ActivityFeed bursts={data.bursts} spaces={data.spaces} space={space} onSpace={onSpace} />
        </>
      ) : (
        <section aria-label="Activity">
          <div className="sticky-head flex h-10 items-center gap-2 border-y px-4 hr">
            <h2 className="text-[13px] font-semibold">Activity</h2>
          </div>
          <Notice
            kind={activity.status === "error" ? "alert" : "status"}
            text={activity.status === "error" ? "Could not load activity." : "Loading activity…"}
            onRetry={activity.status === "error" ? activity.retry : undefined}
            retrying={activity.retrying}
          />
        </section>
      )}
    </>
  );
}
