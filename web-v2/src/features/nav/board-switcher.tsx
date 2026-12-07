import { AgentName } from "../../components/ui/agent-name";
import { useEffect, useId, useRef, useState, type ReactElement } from "react";
import type { Board } from "../../app/shim/types";
import { Icon } from "../../components/icon";
import { nextIndex } from "../../next-index";

type Props = { boards: Board[]; current: Board; onBoard: (id: string) => void };

/** A menu button: arrows move, Enter chooses, Escape closes and returns focus to the button. */
export function BoardSwitcher({ boards, current, onBoard }: Props): ReactElement {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const items = menuRef.current?.querySelectorAll<HTMLElement>("[role='menuitemradio']");
    const selected = [...(items ?? [])].find((item) => item.getAttribute("aria-checked") === "true");
    (selected ?? items?.[0])?.focus();
    const onDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!menuRef.current?.contains(target) && !triggerRef.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [open]);

  function close(): void {
    setOpen(false);
    triggerRef.current?.focus();
  }

  return (
    <div className="relative min-w-0 flex-1">
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={`Board: ${current.label}`}
        className="item flex w-full min-w-0 items-center gap-2 px-2 py-1.5 text-left"
        onClick={() => setOpen((value) => !value)}
      >
        <span className="grid h-5 w-5 flex-none place-items-center rounded-[var(--radius-row)] bg-s3 text-[11px] font-semibold text-t1 shadow-[var(--ring)]">
          {current.label.slice(0, 1)}
        </span>
        <span className="truncate text-[13px] font-semibold text-t1">{current.label}</span>
        <Icon name="updown" className="h-3.5 w-3.5 flex-none text-t3" />
      </button>
      {open ? (
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label="Boards"
          className="pop absolute left-0 top-full z-40 mt-1 w-full min-w-44 rounded-[var(--radius-card)] p-1"
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              close();
              return;
            }
            const items = [...(menuRef.current?.querySelectorAll<HTMLElement>("[role='menuitemradio']") ?? [])];
            const next = nextIndex(items.indexOf(document.activeElement as HTMLElement), items.length, event.key);
            if (next === null || event.key === "ArrowLeft" || event.key === "ArrowRight") return;
            event.preventDefault();
            items[next]?.focus();
          }}
        >
          {boards.map((board) => (
            <button
              key={board.id}
              type="button"
              role="menuitemradio"
              aria-checked={board.id === current.id}
              className="item flex w-full items-center gap-2 px-2 py-1.5 text-left text-t1"
              onClick={() => {
                onBoard(board.id);
                close();
              }}
            >
              <span className="flex-1 truncate">{board.label}</span>
              <AgentName name={board.lead} />
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
