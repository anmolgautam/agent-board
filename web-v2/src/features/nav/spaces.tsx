import type { ReactElement } from "react";
import type { Space } from "../../app/shim/types";
import { Icon } from "../../components/icon";
import { cn } from "../../lib/utils";

const count = (item: Space): string => `${item.open}${item.capped ? "+" : ""}`;

type Props = { spaces: Space[]; space: string; onSpace: (id: string) => void };

export function SpaceList({ spaces, space, onSpace }: Props): ReactElement {
  return (
    <ul aria-label="Spaces" className="mt-1 space-y-px">
      {spaces.map((item) => (
        <li key={item.id}>
          <button
            type="button"
            aria-pressed={item.id === space}
            onClick={() => onSpace(item.id)}
            className={cn("item flex w-full items-center gap-2.5 px-2 py-1.5 text-left", item.id === space && "on")}
          >
            <Icon name={item.id === "all" ? "layers" : "hash"} className={cn("h-4 w-4 flex-none", item.id !== space && "text-t3")} />
            <span className="flex-1 truncate">{item.name}</span>
            {item.unread ? <span className="unread" role="img" aria-label="unread" /> : null}
            <span className="mono min-w-4 text-right text-[11.5px] text-t3">{count(item)}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function letter(item: Space): string {
  const name = item.name.trim();
  return /^\d/.test(name) ? name.slice(-2) : name.slice(0, 1).toUpperCase();
}

/** The folded rail: one icon button per space. The count and unread state live in the label. */
export function SpaceIcons({ spaces, space, onSpace }: Props): ReactElement {
  return (
    <div className="flex flex-col items-center gap-1">
      {spaces.map((item) => (
        <button
          key={item.id}
          type="button"
          aria-pressed={item.id === space}
          aria-label={`${item.name}, ${count(item)} open${item.unread ? ", unread" : ""}`}
          title={`${item.name}, ${count(item)} open`}
          onClick={() => onSpace(item.id)}
          className={cn("item relative grid h-8 w-8 place-items-center", item.id === space && "on")}
        >
          {item.id === "all" ? <Icon name="layers" className="h-4 w-4" /> : <span className="mono text-[10.5px]">{letter(item)}</span>}
          {item.unread ? <span className="unread absolute right-1 top-1" aria-hidden="true" /> : null}
        </button>
      ))}
    </div>
  );
}
