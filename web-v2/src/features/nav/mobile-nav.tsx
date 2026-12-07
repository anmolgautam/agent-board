import { TaskLink } from "../../components/ui/task-link";
import type { ReactElement } from "react";
import { phonePane } from "../../app/panes";
import { navigate, type Route } from "../../app/router";
import { Icon, type IconName } from "../../components/icon";

const BUTTON = "tabbtn flex w-full flex-col items-center gap-1 text-t3 aria-[current=page]:text-t1";

type Item = { label: string; icon: IconName; current: boolean; go: () => void };

/** Phone navigation. Every button is a URL change, so Back restores the column. Hidden on desktop. */
export function MobileNav({ route, lastTask }: { route: Route; lastTask: string | null }): ReactElement {
  const pane = phonePane(route);
  const onWorkspace = route.view === "workspace";
  const items: Item[] = [
    {
      label: "Tasks",
      icon: "list",
      current: pane === "tasks",
      go: () => navigate({ view: "workspace", taskId: onWorkspace ? route.taskId : null, panel: onWorkspace && route.taskId ? "tasks" : null }),
    },
    { label: lastTask ?? "Task", icon: "msg", current: pane === "workspace" && route.view === "workspace", go: () => navigate({ view: "workspace", taskId: lastTask }) },
    { label: "Board", icon: "users", current: pane === "board", go: () => navigate({ view: route.view, taskId: route.taskId, agent: route.agent, docId: route.docId, panel: "board" }) },
    { label: "Dashboard", icon: "grid", current: route.view === "dashboard" && pane === "workspace", go: () => navigate({ view: "dashboard" }) },
  ];
  return (
    <nav aria-label="Columns" className="phone-only hr fixed inset-x-0 bottom-0 z-30 border-t bg-s1">
      <ul className="mx-auto grid max-w-md grid-cols-4 px-2 pb-[max(env(safe-area-inset-bottom),10px)] pt-2 text-[11px] font-medium">
        {items.map((item) => (
          <li key={item.label}>
            <button type="button" className={BUTTON} aria-current={item.current ? "page" : undefined} onClick={item.go}>
              <Icon name={item.icon} className="h-5 w-5" />
              <TaskLink id={item.label} inline />
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}
