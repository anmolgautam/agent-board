import { TaskLink } from "./ui/task-link";
import { BoardText } from "./ui/board-text";
import { AgentName } from "./ui/agent-name";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { filterTasks } from "../filter-tasks";
import { nextIndex } from "../next-index";
import { Icon } from "./icon";

export type CommandItem = { id: string; title: string; kind: "task" | "agent" | "view" };

const DEMO: CommandItem[] = [
  { id: "T71", title: "Bind the window after an ordinary join", kind: "task" },
  { id: "T73", title: "Who is here", kind: "task" },
  { id: "T78", title: "Web v2 gallery", kind: "task" },
];

type Props = {
  items?: CommandItem[];
  /** Without it the menu only reports the choice in place (the gallery). */
  onChoose?: (item: CommandItem) => void;
  /** Dialog name and the text on the trigger button. */
  label?: string;
  triggerText?: string;
};

export function CommandMenu({ items = DEMO, onChoose, label = "Jump", triggerText = label }: Props): ReactElement {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [opened, setOpened] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const matches = filterTasks(items, query);
  const current = matches[active];

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!open) return;
    inputRef.current?.focus();
    return () => triggerRef.current?.focus();
  }, [open]);

  function close(): void {
    setOpen(false);
    setQuery("");
    setActive(0);
  }

  function choose(item: CommandItem): void {
    if (onChoose) onChoose(item);
    else setOpened(item.id);
    close();
  }

  const optionId = (item: CommandItem) => `jump-${item.kind}-${item.id}`;
  return (
    <div>
      <button
        ref={triggerRef}
        type="button"
        aria-label={triggerText}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls="jump-dialog"
        className="btn flex h-8 items-center gap-2 px-2.5 text-[12.5px] text-t3"
        onClick={() => setOpen(true)}
      >
        <Icon name="search" className="h-3.5 w-3.5" />
        <span aria-hidden="true" className="hidden sm:inline">{triggerText}</span>
        <kbd className="k ml-auto hidden sm:inline" aria-hidden="true">⌘K</kbd>
      </button>
      {open ? (
        <div className="scrim" onPointerDown={(event) => { if (event.target === event.currentTarget) close(); }}>
          <div
            ref={dialogRef}
            id="jump-dialog"
            role="dialog"
            aria-modal="true"
            aria-label={label}
            className="pop w-[min(92vw,560px)] overflow-hidden rounded-[var(--radius-panel)] p-3"
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                close();
                return;
              }
              if (event.key === "Enter") {
                event.preventDefault();
                if (current !== undefined) choose(current);
                return;
              }
              const next = nextIndex(active, matches.length, event.key);
              if ((event.key === "ArrowDown" || event.key === "ArrowUp") && next !== null) {
                event.preventDefault();
                setActive(next);
              }
              if (event.key === "Tab") {
                const root = dialogRef.current;
                if (root === null) return;
                const focusable = [...root.querySelectorAll<HTMLElement>("button, input")].filter((element) => element.tabIndex >= 0);
                const at = focusable.indexOf(document.activeElement as HTMLElement);
                if (!event.shiftKey && (at === -1 || at === focusable.length - 1)) {
                  event.preventDefault();
                  focusable[0]?.focus();
                } else if (event.shiftKey && at <= 0) {
                  event.preventDefault();
                  focusable[focusable.length - 1]?.focus();
                }
              }
            }}
          >
            <input
              ref={inputRef}
              aria-label="Filter tasks"
              aria-controls="jump-list"
              aria-activedescendant={current === undefined ? undefined : optionId(current)}
              value={query}
              placeholder="Search tasks and agents"
              className="w-full rounded-[var(--radius-row)] border border-[var(--hair-2)] bg-[var(--s2)] px-2 py-1.5 text-t1"
              onChange={(event) => {
                setQuery(event.target.value);
                setActive(0);
              }}
            />
            <p role="status" className="mt-2 text-t2">{matches.length} {matches.length === 1 ? "match" : "matches"}</p>
            <ul id="jump-list" role="listbox" aria-label="Results" className="scroll mt-1 max-h-[50vh]">
              {matches.map((item, index) => (
                <li key={optionId(item)} id={optionId(item)} role="option" aria-selected={index === active}>
                  <button
                    type="button"
                    tabIndex={-1}
                    className={`item flex w-full items-center gap-2 px-2 py-1.5 text-left ${index === active ? "on" : ""}`}
                    onClick={() => choose(item)}
                  >
                    <span className="mono w-16 flex-none truncate text-[11.5px] text-t3">{item.kind === "task" ? <TaskLink id={item.id} inline /> : item.kind}</span>
                    <span className="truncate text-t1">{item.kind === "agent" ? <AgentName name={item.title} /> : <BoardText text={item.title} inline />}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
      {onChoose === undefined && opened !== null ? <p>Opened {opened}</p> : null}
    </div>
  );
}
