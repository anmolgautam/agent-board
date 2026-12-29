import { useEffect, useId, useRef, useState, type ReactElement } from "react";
import type { PresenceCount } from "../../data";
import { Glyph, Mark } from "../lane/glyphs";
import { countLabel } from "../lane/model";
import "../lane/lane.css";
import { nextIndex } from "../../next-index";

type Board = { id: string; label: string; lead: string; needs_you: PresenceCount };
type Props = { boards: Board[]; current: Board; onBoard: (id: string) => void };

/** How much waits for the owner on a board. Nothing at zero or while it is not known, but its room stays. */
function Waiting({ on: { needs_you: { count, capped } } }: { on: Board }): ReactElement {
  return (
    <span className="ln-waits">
      {count === 0 ? null : <><span aria-hidden="true">{countLabel(count, capped)}</span><span className="sr-only">{capped ? "at least " : ""}{count} for you</span></>}
    </span>
  );
}

/** True when a board that is not on the screen has something for the owner. */
export const needsElsewhere = (boards: readonly Board[], current: string): boolean =>
  boards.some((board) => board.id !== current && board.needs_you.count > 0);

/** The boards as plain buttons (no nested menu), for the phone's More panel. Choosing one closes More. */
export function BoardChoices({ boards, current, onBoard }: { boards: Board[]; current: string; onBoard: (id: string) => void }): ReactElement {
  return (
    <div role="group" aria-label="Boards" className="ab-boards">
      <span className="ab-boards-h">Board</span>
      {boards.map((board) => (
        <button key={board.id} type="button" data-closes="" aria-pressed={board.id === current} onClick={() => onBoard(board.id)}>
          <span className="ln-name">{board.label}</span>
          <span className="ln-lead-name">{board.lead}</span>
          <Waiting on={board} />
        </button>
      ))}
    </div>
  );
}

/** A menu button: arrows move, Enter chooses, Escape closes and returns focus to the button. */
export function BoardSwitcher({ boards, current, onBoard }: Props): ReactElement {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const elsewhere = needsElsewhere(boards, current.id);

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
    <div className="ln-switch">
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={`Board: ${current.label}${elsewhere ? ", another board needs you" : ""}`}
        className="ln-switcher"
        onClick={() => setOpen((value) => !value)}
      >
        <Mark />
        <span className="ln-name">{current.label}</span>
        {elsewhere ? <span className="ln-elsewhere" /> : null}
        <Glyph name="updown" />
      </button>
      {open ? (
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label="Boards"
          className="ln-menu"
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
              className="ln-menu-item"
              onClick={() => {
                onBoard(board.id);
                close();
              }}
            >
              <span className="ln-name">{board.label}</span>
              <span className="ln-lead-name">{board.lead}</span>
              <Waiting on={board} />
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
