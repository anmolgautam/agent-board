import { TaskLink } from "../../components/ui/task-link";
import { BoardText } from "../../components/ui/board-text";
import type { ReactElement } from "react";
import { Link } from "../../app/router";
import type { TaskItem } from "../../app/shim/types";
import { Icon } from "../../components/icon";
import { Avatar } from "../../components/ui/avatar";
import { cn } from "../../lib/utils";

function Pair({ task }: { task: TaskItem }): ReactElement {
  const { builder, reviewer } = task;
  const label = `Builder ${builder?.name ?? "not assigned"}, reviewer ${reviewer?.name ?? "not assigned"}`;
  return (
    <span role="img" aria-label={label} className="stack flex flex-none items-center gap-1 text-t3">
      {builder ? <Avatar name={builder.name} className="h-[18px] w-[18px] text-[7.5px]" /> : <span className="av h-[18px] w-[18px]" />}
      <Icon name="arrow" className="h-2.5 w-2.5" />
      {reviewer ? <Avatar name={reviewer.name} className="h-[18px] w-[18px] text-[7.5px]" /> : <span className="av h-[18px] w-[18px]" />}
    </span>
  );
}

export function TaskRow({ task, selected }: { task: TaskItem; selected: boolean }): ReactElement {
  return (
    <li>
      <Link
        to={{ view: "workspace", taskId: task.id }}
        data-task={task.id}
        aria-current={selected ? "true" : undefined}
        className={cn("trow item flex items-center gap-2.5 px-2 py-1.5", selected && "sel")}
      >
        <TaskLink id={task.id} inline className="mono w-9 flex-none text-[11.5px]" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-medium text-t1"><BoardText text={task.title} inline /></span>
          {task.owner ? (
            <span className="status mt-0.5 text-owner">
              <Icon name="merge" className="h-3 w-3" />
              {task.owner}
            </span>
          ) : null}
        </span>
        <Pair task={task} />
      </Link>
    </li>
  );
}
