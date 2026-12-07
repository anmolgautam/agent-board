import { useEffect, useState, type ReactElement } from "react";
import fixture from "./fixture/t71.json";
import { parseTaskLocation } from "./route";
import { createFixtureSource, type TaskSource } from "./source";
import { TaskStoryView } from "./task-view";
import type { TaskSnapshot } from "./types";

const defaultSource = createFixtureSource(fixture as TaskSnapshot);

function readLocation() {
  return parseTaskLocation(window.location.pathname, window.location.hash);
}

/** Route glue for `/tasks/:id#m-…`. The shell mounts this in the right column. */
export function TaskPage({ source = defaultSource }: { source?: TaskSource }): ReactElement {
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
