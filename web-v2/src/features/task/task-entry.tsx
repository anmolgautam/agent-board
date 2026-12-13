import { createContext, useContext, type ReactElement, type ReactNode } from "react";
import { parseTaskLocation } from "./route";
import type { TaskSource } from "./source";
import type { ViewRoute } from "../../app/view-route";
import { FragmentLinks } from "./entries";
import { TaskStoryView } from "./task-view";

/** Without a provider there is no data: the view says the task was not found. */
const noSource: TaskSource = {
  load: async () => null,
  subscribe: () => () => undefined,
};
const SourceContext = createContext<TaskSource>(noSource);

/** Supplies the data for every task view below it: the shell's reads over the data layer. */
export function TaskSourceProvider({ source, children }: { source: TaskSource; children: ReactNode }): ReactElement {
  return <SourceContext.Provider value={source}>{children}</SourceContext.Provider>;
}

const MILESTONE = /^m-[a-z]+(?:-\d+)?$/;

/**
 * The right-column task story for the shell: `<TaskView taskId="T71" route={route} />`.
 * Mounted with the shell's `route` (the T90 view contract), the task id and the `#m-…` milestone come
 * from it and milestone permalinks are fragment-only. Without `route` (a standalone page) the URL is parsed here.
 */
export function TaskView({ taskId, route }: { taskId: string; route?: ViewRoute }): ReactElement {
  const source = useContext(SourceContext);
  if (route !== undefined) {
    return (
      <FragmentLinks.Provider value>
        <TaskStoryView source={source} taskId={taskId} anchor={MILESTONE.test(route.hash) ? route.hash : null} />
      </FragmentLinks.Provider>
    );
  }
  const location = parseTaskLocation(window.location.pathname, window.location.hash);
  const anchor = location?.taskId === taskId ? location.anchor : null;
  return <TaskStoryView source={source} taskId={taskId} anchor={anchor} />;
}
