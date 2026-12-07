import { VIEWS } from "./views";

import { TaskLink } from "../../components/ui/task-link";
import type { ReactElement } from "react";
import { Link, type Route } from "../../app/router";
import type { Workspace } from "../../app/shim/types";
import { CommandMenu, type CommandItem } from "../../components/command-menu";
import { Icon } from "../../components/icon";
import { ThemeToggle } from "../../components/theme-toggle";
import { useTaskDetail } from "../../data";


type Props = {
  data: Workspace;
  route: Route;
  workspaceTask: string | null;
  items: CommandItem[];
  onChoose: (item: CommandItem) => void;
};

// An open task names its own channel. The picker can still be on another board, so it is not a fallback.
function crumbChannel(data: Workspace, taskBoard: string | undefined, taskOpen: boolean): string | null {
  if (!taskOpen) return data.board.label;
  if (taskBoard === undefined) return null;
  return data.boards.find((board) => board.id === taskBoard)?.label ?? taskBoard;
}

export function Topbar({ data, route, workspaceTask, items, onChoose }: Props): ReactElement {
  const taskOpen = route.view === "workspace" && route.taskId !== null;
  const detail = useTaskDetail(taskOpen ? (route.taskId ?? undefined) : undefined);
  const channel = crumbChannel(data, detail.data?.board, taskOpen);
  return (
    <header className="flex h-12 flex-none items-center gap-2.5 px-3">
      <span className="grid h-6 w-6 flex-none place-items-center rounded-[var(--radius-row)] bg-s3 text-t1 shadow-[var(--ring)]">
        <Icon name="zap" className="h-3.5 w-3.5" />
      </span>
      <span className="tight text-[13.5px] font-semibold">Agent Board</span>
      <nav aria-label="Breadcrumb" className="hidden items-center gap-1.5 text-t3 md:flex">
        {channel !== null ? (
          <>
            <span>/</span>
            <span>{channel}</span>
          </>
        ) : null}
        {route.space !== "all" ? (
          <>
            <span>/</span>
            <span>{route.space}</span>
          </>
        ) : null}
        {route.taskId && route.view === "workspace" ? (
          <>
            <span>/</span>
            <TaskLink id={route.taskId} />
          </>
        ) : null}
      </nav>
      <nav aria-label="Switch view" className="seg desktop-only ml-3 flex items-center gap-0.5 text-[12.5px] font-medium">
        {VIEWS.map((tab) => (
          <Link
            key={tab.view}
            to={tab.view === "workspace" ? { view: "workspace", taskId: workspaceTask ?? route.taskId } : { view: tab.view }}
            aria-current={route.view === tab.view ? "page" : undefined}
            className="px-2.5 py-1"
          >
            {tab.label}
          </Link>
        ))}
      </nav>
      <div className="ml-auto flex items-center gap-2">
        <div className="xl:w-60 [&>div>button]:w-full">
          <CommandMenu items={items} onChoose={onChoose} label="Search tasks and agents" triggerText="Search or jump to" />
        </div>
        <span className="hidden items-center gap-1 text-[12px] text-t3 xl:flex" aria-hidden="true">
          <kbd className="k">J</kbd>
          <kbd className="k">K</kbd>
        </span>
        <ThemeToggle />
      </div>
    </header>
  );
}
