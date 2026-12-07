import { BoardText } from "../../components/ui/board-text";
import { useId, useState, type ReactElement } from "react";
import type { TaskGroup } from "../../app/shim/types";
import { Icon } from "../../components/icon";
import { readStored, storeChoice } from "../../shell-size";
import { TaskRow } from "./task-row";

const TONE = { pass: "text-pass", owner: "text-owner", muted: "text-t3", find: "text-find" } as const;

function GroupSection({ group, selectedId, onLoadMore }: { group: TaskGroup; selectedId: string | null; onLoadMore: (key: string) => void }): ReactElement {
  const storeKey = `ab-group-${group.key}`;
  const [open, setOpen] = useState(() => {
    const saved = readStored(storeKey);
    return saved === null ? !group.collapsedByDefault : saved !== "closed";
  });
  const bodyId = useId();
  const total = group.count === null ? null : group.capped ? `${group.count}+` : String(group.count);
  function toggle(): void {
    const next = !open;
    setOpen(next);
    storeChoice(storeKey, next ? "open" : "closed");
  }
  return (
    <section aria-label={group.label}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={toggle}
        className="item flex w-full items-center gap-2 px-2 py-1 text-left text-[12.5px] font-medium"
      >
        <Icon name="chev" className="chev h-3 w-3 text-t3" />
        <span className={TONE[group.tone]}>
          <Icon name={group.icon} className="h-3.5 w-3.5" />
        </span>
        <span className="text-t1">{group.label}</span>
        {total === null ? (
          <span className="mono text-[11.5px] text-t3" title="Count not available per space">
            <span className="sr-only">count not available per space</span>
          </span>
        ) : (
          <span className="mono text-[11.5px] text-t3">{total}</span>
        )}
        {!open && group.items.length > 0 ? (
          <span className="mono ml-auto truncate text-[11.5px] font-normal text-t3"><BoardText text={group.items.slice(0, 4).map((task) => task.id).join(", ")} inline /></span>
        ) : null}
      </button>
      <div id={bodyId} hidden={!open}>
        {group.items.length === 0 ? (
          <p className="px-2 py-1 text-[12.5px] text-t3">None in this space.</p>
        ) : (
          <ul className="mb-1 mt-0.5 space-y-px">
            {group.items.map((task) => (
              <TaskRow key={task.id} task={task} selected={task.id === selectedId} />
            ))}
          </ul>
        )}
        {total === null || group.hasMore || (group.count ?? 0) > group.items.length ? (
          <p className="flex items-center gap-2 px-2 pb-1 text-[12px] text-t3">
            <span>
              Showing {group.items.length}{total === null ? "" : ` of ${total}`}
            </span>
            {group.hasMore ? (
              <button type="button" className="ghost px-1.5 py-0.5 text-accent" aria-label={`Show more ${group.label} tasks`} onClick={() => onLoadMore(group.key)}>
                Show more
              </button>
            ) : null}
          </p>
        ) : null}
      </div>
    </section>
  );
}

export function TaskGroups({ groups, selectedId, onLoadMore }: { groups: TaskGroup[]; selectedId: string | null; onLoadMore: (key: string) => void }): ReactElement {
  return (
    <div className="px-2 py-2">
      {groups.map((group) => (
        <GroupSection key={group.key} group={group} selectedId={selectedId} onLoadMore={onLoadMore} />
      ))}
    </div>
  );
}
