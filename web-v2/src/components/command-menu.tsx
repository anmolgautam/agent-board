import { useEffect, useId, useRef, useState, type ReactElement } from "react";
import type { GroupFilter } from "../features/all-tasks/query";
import type { PaletteCommand, PaletteItem } from "../features/palette/actions";
import { BoardPalette, PaletteDialog } from "../features/palette/dialog";
import { paletteKeys } from "../features/palette/shortcuts";
import { Icon } from "./icon";
import { setBoardTheme } from "./theme-toggle";

export type CommandItem = PaletteItem;

const DEMO: CommandItem[] = [
  { id: "T71", title: "Bind the window after an ordinary join", kind: "task" },
  { id: "T73", title: "Who is here", kind: "task" },
  { id: "T78", title: "Web v2 gallery", kind: "task" },
];

type Props = {
  items?: CommandItem[];
  onChoose?: (item: CommandItem) => void;
  board?: string;
  taskId?: string;
  onFilter?: (group: GroupFilter, query?: string) => void;
  label?: string;
  triggerText?: string;
};

async function writeClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard === undefined) return false;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export function CommandMenu({ items = DEMO, onChoose, board, taskId, onFilter, label = "Jump", triggerText = label }: Props): ReactElement {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [opened, setOpened] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === paletteKeys.toggle.key) {
        const target = event.target;
        if (!event.metaKey && target instanceof HTMLElement &&
          (target.matches("input, textarea") || target.isContentEditable)) return;
        event.preventDefault();
        setToast(null);
        setQuery("");
        setOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!open) return;
    return () => trigger.current?.focus();
  }, [open]);

  useEffect(() => {
    if (toast === null) return;
    const timer = window.setTimeout(() => setToast(null), 3600);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const close = () => setOpen(false);
  const show = (message: string) => { setToast(message); close(); };
  const choose = (item: CommandItem) => {
    if (onChoose) {
      onChoose(item);
      show(item.kind === "task" ? `Opened ${item.id}` : `Opened ${item.title}`);
    } else {
      setOpened(item.id);
      close();
    }
  };

  const copyAnswer = async (text: string): Promise<boolean> => {
    if (!await writeClipboard(text)) return false;
    show("Copied to relay to the coordinator");
    return true;
  };

  const execute = async (command: Exclude<PaletteCommand, { kind: "answer" }>): Promise<boolean> => {
    switch (command.kind) {
      case "task": choose({ kind: "task", id: command.taskId, title: command.label }); break;
      case "agent": choose({ kind: "agent", id: command.agent, title: command.label }); break;
      case "view": choose({ kind: "view", id: command.viewId, title: command.label }); break;
      case "filter": onFilter?.(command.groupFilter, command.query); show(`Filtered tasks: ${command.label}`); break;
      case "theme": setBoardTheme(command.mode); show(command.label); break;
      case "copy":
        if (!await writeClipboard(command.text)) return false;
        show("Full SHA copied");
        break;
    }
    return true;
  };

  const dialog = { id, label, items, query, setQuery, close, execute, copyAnswer };
  return (
    <div>
      <button
        ref={trigger}
        type="button"
        aria-label={triggerText}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={id}
        data-command-trigger=""
        className="btn flex h-8 items-center gap-2 px-2.5 text-[12.5px] text-t3"
        onClick={() => { setToast(null); setQuery(""); setOpen(true); }}
      >
        <Icon name="search" className="h-3.5 w-3.5" />
        <span aria-hidden="true" className="hidden sm:inline">{triggerText}</span>
        <kbd className="k ml-auto hidden sm:inline" aria-hidden="true">{paletteKeys.toggle.label}</kbd>
      </button>
      {open && (board === undefined ? <PaletteDialog {...dialog} /> : <BoardPalette {...dialog} board={board} taskId={taskId} />)}
      <div role="status" aria-atomic="true">
        {toast !== null && <p className="pop palette-toast">{toast}</p>}
      </div>
      {onChoose === undefined && opened !== null ? <p>Opened {opened}</p> : null}
    </div>
  );
}
