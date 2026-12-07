import { VIEWS } from "./views";

import { BoardText } from "../../components/ui/board-text";
import type { ReactElement } from "react";
import { Link, type Route, type View } from "../../app/router";
import type { ReadNote, Workspace } from "../../app/shim/types";
import { Icon } from "../../components/icon";
import { cn } from "../../lib/utils";
import { BoardSwitcher } from "./board-switcher";
import { SpaceIcons, SpaceList } from "./spaces";
import { WhoIsHere, WhoStack } from "./who-is-here";


type Props = {
  data: Workspace;
  who?: ReadNote | null;
  route: Route;
  collapsed: boolean;
  onToggle: () => void;
  onSpace: (id: string) => void;
  onBoard: (id: string) => void;
  /** The task the Workspace link returns to. */
  workspaceTask?: string | null;
};

export function Rail({ data, who = null, route, collapsed, onToggle, onSpace, onBoard, workspaceTask = null }: Props): ReactElement {
  const target = (view: View) => (view === "workspace" ? { view, taskId: workspaceTask ?? route.taskId } : { view });
  const needs = data.needsYou;
  if (collapsed) {
    return (
      <div className="flex h-full flex-col items-center gap-1 pb-3">
        <span className="grid h-7 w-7 place-items-center rounded-[var(--radius-row)] bg-s3 text-[12px] font-semibold shadow-[var(--ring)]" title={data.board.label}>
          {data.board.label.slice(0, 1)}
        </span>
        <button type="button" aria-label="Expand sidebar" aria-expanded="false" className="ghost grid h-8 w-8 place-items-center" onClick={onToggle}>
          <Icon name="sidebar" />
        </button>
        {needs ? (
          <Link to={{ view: "workspace", taskId: needs.taskId }} aria-label={`1 needs you: ${needs.title.toLowerCase()}`} className="needs mt-1 grid h-8 w-8 place-items-center">
            <Icon name="merge" className="h-4 w-4 text-owner" />
          </Link>
        ) : null}
        <div className="my-1.5 h-px w-6 bg-[var(--hair)]" />
        <nav aria-label="Views" className="flex flex-col items-center gap-1">
          {VIEWS.map((item) => (
            <Link
              key={item.view}
              to={target(item.view)}
              aria-label={item.label}
              aria-current={route.view === item.view ? "page" : undefined}
              className={cn("item grid h-8 w-8 place-items-center", route.view === item.view && "on")}
            >
              <Icon name={item.icon} />
            </Link>
          ))}
        </nav>
        <div className="my-1.5 h-px w-6 bg-[var(--hair)]" />
        <SpaceIcons spaces={data.spaces} space={route.space} onSpace={onSpace} />
        <div className="my-1.5 h-px w-6 bg-[var(--hair)]" />
        <WhoStack read={who} who={data.who} activeCount={data.activeCount} partial={data.presencePartial} />
      </div>
    );
  }
  return (
    <div className="px-2 pb-6">
      <div className="flex items-center gap-1">
        <BoardSwitcher boards={data.boards} current={data.board} onBoard={onBoard} />
        <button type="button" aria-label="Collapse sidebar" aria-expanded="true" className="ghost desktop-only grid h-7 w-7 flex-none place-items-center" onClick={onToggle}>
          <Icon name="sidebar" />
        </button>
      </div>
      {needs ? (
        <Link to={{ view: "workspace", taskId: needs.taskId }} className="needs mt-2 flex items-start gap-2.5 px-2.5 py-2">
          <Icon name="merge" className="mt-0.5 h-4 w-4 flex-none text-owner" />
          <span className="min-w-0">
            <span className="block text-[13px] font-medium text-t1"><BoardText text={needs.title} inline /></span>
            <span className="block text-[12px] text-t2"><BoardText text={needs.detail} inline /></span>
          </span>
        </Link>
      ) : null}
      <nav aria-label="Views" className="mt-3 space-y-px">
        {VIEWS.map((item) => (
          <Link
            key={item.view}
            to={target(item.view)}
            aria-current={route.view === item.view ? "page" : undefined}
            className={cn("item flex items-center gap-2.5 px-2 py-1.5", route.view === item.view && "on")}
          >
            <Icon name={item.icon} />
            {item.label}
          </Link>
        ))}
      </nav>
      <h2 className="sec mt-5 px-2">Spaces</h2>
      <SpaceList spaces={data.spaces} space={route.space} onSpace={onSpace} />
      <WhoIsHere read={who} who={data.who} quiet={data.quiet} inactive={data.inactive} activeCount={data.activeCount} partial={data.presencePartial} />
    </div>
  );
}
