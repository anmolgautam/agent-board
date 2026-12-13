import { useEffect, useState, type ReactElement } from "react";
import { parseTaskLocation } from "./route";
import type { TaskSource } from "./source";
import { TaskStoryView } from "./task-view";

function readLocation() {
  return parseTaskLocation(window.location.pathname, window.location.hash);
}

/** Route glue for `/tasks/:id#m-…` on a standalone page (the preview). The shell mounts `TaskView` instead. */
export function TaskPage({ source }: { source: TaskSource }): ReactElement {
  const [location, setLocation] = useState(readLocation);
  useEffect(() => {
    const update = () => setLocation(readLocation());
    window.addEventListener("hashchange", update);
    window.addEventListener("popstate", update);
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("popstate", update);
    };
  }, []);
  if (location === null) return <p className="task-view task-note" role="alert">No task selected.</p>;
  return <TaskStoryView source={source} taskId={location.taskId} anchor={location.anchor} />;
}
