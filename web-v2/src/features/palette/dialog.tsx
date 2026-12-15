import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactElement } from "react";
import { Icon, type IconName } from "../../components/icon";
import { usePending, useTaskDetail, type PendingItem } from "../../data";
import { agentHue } from "../../lib/agent-colour";
import type { TaskDetail } from "../task/api-types";
import { reviewTrailFromApi } from "../task/from-api";
import { commandGroups, exactTask, makeCommands, matchedRanges, type PaletteCommand, type PaletteItem, type TaskCommits } from "./actions";
import { PaletteAnswer } from "./answer";
import { paletteKeys } from "./shortcuts";
import "./palette.css";

type DialogProps = {
  id: string;
  label: string;
  items: readonly PaletteItem[];
  query: string;
  setQuery: (query: string) => void;
  close: () => void;
  execute: (command: Exclude<PaletteCommand, { kind: "answer" }>) => Promise<boolean>;
  copyAnswer: (text: string) => Promise<boolean>;
};

const ACTION_ICONS: Record<PaletteCommand["kind"], IconName> = {
  task: "arrow", agent: "users", view: "arrow", filter: "list", theme: "sun", copy: "hash", answer: "reply",
};
const NO_PENDING: readonly PendingItem[] = [];

function markedLabel(label: string, query: string): ReactElement {
  const ranges = matchedRanges(label, query);
  let offset = 0;
  return (
    <>
      {ranges.map(([start, end]) => {
        const before = label.slice(offset, start);
        offset = end;
        return <span key={start}>{before}<u>{label.slice(start, end)}</u></span>;
      })}
      {label.slice(offset)}
    </>
  );
}

function Preview({ command }: { command: PaletteCommand }): ReactElement {
  let text;
  switch (command.kind) {
    case "answer": text = "Copy an answer to relay to the coordinator."; break;
    case "copy": text = "Copy the full commit SHA to the clipboard."; break;
    case "task": text = `Open ${command.taskId} in the workspace.`; break;
    case "agent": text = "Open this agent's profile."; break;
    case "filter": text = "Open All tasks with this filter."; break;
    case "theme": text = "Change the theme for this browser."; break;
    case "view": text = "Open this view."; break;
  }
  return (
    <aside className="palette-preview" role="region" aria-label="Action preview">
      <span className="palette-preview-context">{command.context}</span>
      <h3>{command.label}</h3>
      <p>{text}</p>
      {command.kind === "copy" && <code>{command.text}</code>}
    </aside>
  );
}

function trapTab(event: KeyboardEvent, root: HTMLElement): void {
  const targets = [...root.querySelectorAll<HTMLElement>("button, input, textarea, a[href]")].filter((item) =>
    item.tabIndex >= 0 && !item.matches(":disabled") && item.closest("[inert]") === null,
  );
  const index = targets.findIndex((item) => item === document.activeElement);
  if (targets.length === 0) return;
  if (event.shiftKey ? index <= 0 : index === -1 || index === targets.length - 1) {
    event.preventDefault();
    targets[event.shiftKey ? targets.length - 1 : 0]?.focus();
  }
}

export function PaletteDialog({ id, label, items, query, setQuery, close, execute, copyAnswer, pending = NO_PENDING, task, board }: DialogProps & {
  pending?: readonly PendingItem[];
  task?: TaskCommits;
  board?: string;
}): ReactElement {
  const [active, setActive] = useState<string | null>(null);
  const [answer, setAnswer] = useState<PendingItem | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState(false);
  const list = useId();
  const commands = useMemo(() => makeCommands({ items, pending, task, board: board !== undefined }), [items, pending, task, board]);
  const groups = commandGroups(commands, query);
  const matches = groups.flatMap((group) => group.items);
  const activeIndex = matches.findIndex((command) => command.key === active);
  const index = activeIndex < 0 ? Math.max(0, matches.findIndex((command) => exactTask(command, query))) : activeIndex;
  const selected = matches[index];
  const rowId = selected === undefined ? undefined : `${list}-${index}`;
  const selectedRow = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);

  useLayoutEffect(() => {
    if (answer === null) input.current?.focus();
  }, [answer]);
  useEffect(() => { selectedRow.current?.scrollIntoView?.({ block: "nearest" }); }, [rowId]);

  async function choose(command: PaletteCommand): Promise<void> {
    if (command.kind === "answer") {
      setAnswer(command.pending);
      return;
    }
    setFailed(!(await execute(command)));
  }

  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === paletteKeys.close.key) {
      event.preventDefault();
      if (answer !== null) setAnswer(null);
      else close();
    } else if (event.key === "Tab") {
      trapTab(event, event.currentTarget);
    } else if (answer === null && !event.nativeEvent.isComposing) {
      if (event.key === paletteKeys.run.key && selected !== undefined) {
        event.preventDefault();
        void choose(selected);
      } else if (matches.length > 0 && (event.key === paletteKeys.next.key || event.key === paletteKeys.previous.key)) {
        event.preventDefault();
        const delta = event.key === paletteKeys.next.key ? 1 : -1;
        setActive(matches[(index + delta + matches.length) % matches.length]?.key ?? null);
      }
    }
  };

  let position = 0;
  return (
    <div className="scrim palette-overlay" onPointerDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <div className="pop palette-dialog" id={id} role="dialog" aria-modal="true" aria-label={label} onKeyDown={key}>
        {answer !== null ? (
          <PaletteAnswer
            item={answer}
            answer={drafts[answer.event_id] ?? ""}
            setAnswer={(text) => setDrafts((current) => ({ ...current, [answer.event_id]: text }))}
            copy={copyAnswer}
            back={() => setAnswer(null)}
          />
        ) : (
          <>
            <header className="palette-search">
              <Icon name="search" />
              <input
                ref={input}
                aria-label="Filter tasks"
                aria-controls={list}
                aria-activedescendant={rowId}
                aria-autocomplete="list"
                value={query}
                maxLength={256}
                placeholder="Search tasks, agents, and actions"
                onChange={(event) => { setQuery(event.target.value); setActive(null); setFailed(false); }}
              />
              {task && <span className="palette-scope">On {task.id}</span>}
              <button type="button" className="palette-close" tabIndex={-1} aria-label="Close palette" onClick={close}>
                <kbd>{paletteKeys.close.label}</kbd><span>Close</span>
              </button>
            </header>
            <div className="palette-body">
              <div className="palette-results">
                <div id={list} role={matches.length > 0 ? "listbox" : undefined} aria-label={matches.length > 0 ? "Results" : undefined}>
                  {groups.map((group) => (
                    <div key={group.id} role="group" aria-label={group.label} className="palette-group">
                      <h3 aria-hidden="true">{group.label}</h3>
                      {group.items.map((command) => {
                        const at = position++;
                        return (
                          <button
                            key={command.key}
                            ref={at === index ? selectedRow : undefined}
                            id={`${list}-${at}`}
                            role="option"
                            aria-selected={at === index}
                            type="button"
                            tabIndex={-1}
                            className="palette-row"
                            data-kind={command.kind}
                            onPointerMove={() => setActive(command.key)}
                            onClick={() => void choose(command)}
                          >
                            <Icon name={ACTION_ICONS[command.kind]} />
                            <span className="palette-row-text">
                              <span className={command.kind === "agent" ? `palette-label agent-name ${agentHue(command.agent)}` : "palette-label"}>
                                {markedLabel(command.label, query)}
                              </span>
                              <span className="palette-context">{command.context}</span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ))}
                </div>
                {matches.length === 0 && <p className="palette-empty">No matching commands.</p>}
                <p role="status" aria-atomic="true" className="sr-only">{matches.length === 1 ? "1 match" : `${matches.length} matches`}</p>
              </div>
              {selected !== undefined && <Preview command={selected} />}
            </div>
            {failed && <p role="alert" className="palette-error">Could not copy the commit SHA.</p>}
            <footer className="palette-keys" aria-hidden="true">
              <span><kbd>{paletteKeys.previous.label}</kbd><kbd>{paletteKeys.next.label}</kbd> Move</span>
              <span><kbd>{paletteKeys.run.label}</kbd> Run</span>
              <span><kbd>{paletteKeys.close.label}</kbd> Close</span>
            </footer>
          </>
        )}
      </div>
    </div>
  );
}

export function BoardPalette({ board, taskId, ...props }: DialogProps & { board: string; taskId?: string }): ReactElement {
  const pending = usePending({ board, limit: 20 });
  const detail: TaskDetail | undefined = useTaskDetail(taskId).data;
  const task = useMemo(() => {
    if (detail === undefined) return undefined;
    const trail = reviewTrailFromApi(detail.review_trail);
    const reviewed = detail.current_verdict?.payload.commit
      ?? trail?.rounds.find((round) => round.request_event_id === detail.review_request_id)?.requested_commit;
    return { id: detail.id, state: detail.state, merged: detail.merged_commit, reviewed };
  }, [detail]);
  return <PaletteDialog {...props} board={board} pending={pending.data?.items} task={task} />;
}
