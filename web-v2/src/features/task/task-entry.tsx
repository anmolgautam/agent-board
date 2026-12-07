import { createContext, useContext, type ReactElement, type ReactNode } from "react";
import fixture from "./fixture/t71.json";
import { parseTaskLocation } from "./route";
import { createFixtureSource, type TaskSource } from "./source";
import type { ViewRoute } from "../../app/view-route";
import { FragmentLinks } from "./entries";
import { TaskStoryView } from "./task-view";
import type { TaskSnapshot } from "./types";

const fallbackSource = createFixtureSource(fixture as TaskSnapshot);
const SourceContext = createContext<TaskSource>(fallbackSource);

/** Supplies the data for every task view below it. Swap in the T88 hooks adapter here; nothing else changes. */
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
