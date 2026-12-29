import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { BoardText } from "../components/ui/board-text";
import { StartBoard } from "../components/stopped";
import { useStoppedAt } from "../components/stopped-at";
import { useCopy } from "../components/use-copy";
import { NEEDS_ALL, needsLink } from "../features/needs/anchors";
import { TaskSourceProvider } from "../features/task";
import { Link } from "./router";
import type { TaskState } from "./task-source";

type NoticeProps = { kind: "status" | "alert"; text: string; onRetry?: () => void; retrying?: boolean; compact?: boolean };

/**
 * A plain-text content state: a failure with an optional Retry. Never a bare spinner. While the retry is in
 * flight the button says so and ignores presses (aria-disabled, so keyboard focus stays on it).
 */
export function Notice({ kind, text, onRetry, retrying = false, compact = false }: NoticeProps): ReactElement {
  return (
    <div role={kind} className="ab-note" data-compact={compact ? "" : undefined}>
      <p><BoardText text={text} /></p>
      {onRetry ? <Retry onRetry={onRetry} retrying={retrying} /> : null}
    </div>
  );
}

/** The task column for each settled phase. The story (`children`) is only mounted once the task is ready. */
export function TaskPane({ state, taskId, children }: { state: TaskState; taskId: string; children: ReactNode }): ReactElement {
  const stopped = useStoppedAt() !== null;
  switch (state.phase) {
    case "loading":
      return <ContentSkeleton label={`Loading ${taskId}`} slow />;
    case "missing":
      return <Notice kind="alert" text={`Task ${taskId} was not found, or you cannot see it.`} />;
    case "unauthorized":
      return <Notice kind="alert" text="Sign in required." />;
    case "error":
      return <Notice kind="alert" text={`Could not load ${taskId}. ${state.error?.message ?? ""}`} onRetry={state.retry} retrying={state.retrying} />;
    case "ready":
      return (
        <TaskSourceProvider source={state.source}>
          {state.refreshError && !stopped ? <Notice compact kind="alert" text={`Could not refresh ${taskId}; showing what was loaded. ${state.refreshError.message}`} onRetry={state.retry} retrying={state.retrying} /> : null}
          {children}
        </TaskSourceProvider>
      );
  }
}

/* Owner page v2 states. Styles: features/lane/lane.css (loaded by the shell). */

function Retry({ onRetry, retrying, label = "Retry" }: { onRetry: () => void; retrying: boolean; label?: string }): ReactElement {
  return (
    <button type="button" className="ab-retry" onClick={retrying ? undefined : onRetry} aria-disabled={retrying || undefined}>
      {retrying ? "Retrying…" : label}
    </button>
  );
}

/** The content area while its read loads: skeleton rows in the page's shape. No spinner, no sentence. */
export function ContentSkeleton({ label = "Loading", slow = false, onReload = () => window.location.reload() }: { label?: string; slow?: boolean; onReload?: () => void }): ReactElement {
  const late = useLate(slow ? SLOW_MS : null);
  return (
    <div role="status" aria-label={label} className="ab-skeleton">
      {Array.from({ length: 6 }, (_, index) => (
        <span key={index} data-skeleton="" className="ln-bone" />
      ))}
      {late ? (
        <p className="ab-slow">
          Still loading.
          <button type="button" className="ab-retry" onClick={onReload}>
            Reload
          </button>
        </p>
      ) : null}
    </div>
  );
}

/** A read in flight cannot be restarted from here, so a load this slow offers a page reload. */
const SLOW_MS = 15_000;

function useLate(ms: number | null): boolean {
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (ms === null) return;
    const timer = window.setTimeout(() => setLate(true), ms);
    return () => window.clearTimeout(timer);
  }, [ms]);
  return late;
}

/** Words to paste somewhere else, exactly as they are, with a copy button. */
function ToPaste({ text, what }: { text: string; what: string }): ReactElement {
  const [state, copy] = useCopy(text);
  return (
    <>
      <div className="ab-cmd">
        <code>{text}</code>
        <button type="button" className="ab-retry" aria-label={`Copy the ${what}`} onClick={copy}>Copy</button>
      </div>
      <p role="status" className="ab-copied">
        {state === "copied" ? "Copied" : state === "failed" ? "Could not copy. Select the text." : ""}
      </p>
    </>
  );
}

/** As in step 3 of the README's Quickstart. */
const ATTACH = "board init --channel demo --branch demo-work --create-branch";

/** No project is set up yet, which only the owner can do: how, and read the board list again on request. */
export function NoBoards({ onRefresh }: { onRefresh: () => void }): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-noboards-h">
      <h1 id="ab-noboards-h">No project yet</h1>
      <p className="ab-lede">In your project's folder, commit the gate files as step 3 of the README shows. Then run this in your own terminal and refresh.</p>
      <ToPaste text={ATTACH} what="command" />
      <button type="button" className="ab-retry" onClick={onRefresh}>
        Refresh
      </button>
    </section>
  );
}

const clock = (date: Date) => date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

/**
 * The feed is stale: what is shown is kept, with the time of the last successful read (never the time of the
 * latest work event) and a Retry. With no successful read yet it says nothing loaded.
 */
export function StaleNotice({ catchingUp = false, updatedAt, onRetry, retrying }: { catchingUp?: boolean; updatedAt: Date | null; onRetry: () => void; retrying: boolean }): ReactElement {
  const text = catchingUp ? "Catching up with the board." : updatedAt === null ? "Could not load tasks." : "Could not refresh.";
  return (
    <div role="status" className="ab-stale">
      <span>{text}</span>
      {updatedAt !== null ? <span className="ln-mono">Updated {clock(updatedAt)}</span> : null}
      <Retry onRetry={onRetry} retrying={retrying} label={catchingUp ? "Refresh" : "Retry"} />
    </div>
  );
}

/** The board counted nothing, but stopped before its last wake request: not an all-clear. */
export function UnsurePage(): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-unsure-h">
      <h1 id="ab-unsure-h">Not everything could be checked.</h1>
      <p className="ab-lede">No decision and no merge needs you. The Agents page shows how each agent can be reached.</p>
      <Link to={{ view: "agents", viewQuery: null, hash: "" }} className="ab-retry">Open Agents</Link>
    </section>
  );
}

/** Only things that are no tasks wait: nothing to open here, and not an all-clear. */
export function RequestsPage({ count, capped }: { count: number; capped: boolean }): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-requests-h">
      <h1 id="ab-requests-h">{capped ? "At least " : ""}{count} {count === 1 ? "thing needs" : "things need"} you.</h1>
      <p className="ab-lede">{count === 1 && !capped ? "It is" : "They are"} on the Dashboard, with what to do.</p>
      <Link to={needsLink(NEEDS_ALL)} className="ab-retry">Open the Dashboard</Link>
    </section>
  );
}

/** The two instructions in step 4 of the README's Quickstart, with this board's channel. */
function firstInstructions(board: string): { claude: string; codex: string } {
  const channel = /^[\w./#-]+$/.test(board) ? board : JSON.stringify(board);
  return {
    claude: `Use the agent-board skill. Join channel ${channel} as lead and create team docs. When Codex joins that team, assign it a task to suggest one clearer sentence for our README. Ask it to post the original and its rewrite in the task thread for me to review.`,
    codex: `Use the agent-board skill. Join channel ${channel} as a builder on team docs. Wait for Claude’s assignment, pick it up, and post your suggestion in its task thread.`,
  };
}

/** A board with no tasks: agents create them, so give the owner the words for the first two. */
export function EmptyBoard({ board }: { board: string }): ReactElement {
  const { claude, codex } = firstInstructions(board);
  return (
    <section className="ab-page" aria-labelledby="ab-empty-h">
      <h1 id="ab-empty-h">Open your first task</h1>
      <p className="ab-lede">Open Claude Code and Codex in your project. Give Claude Code this instruction first.</p>
      <ToPaste text={claude} what="instruction for Claude Code" />
      <p className="ab-lede">Once Claude has created the team, give Codex this.</p>
      <ToPaste text={codex} what="instruction for Codex" />
    </section>
  );
}

/** A read the page needs has failed: what happened, what to do, and Retry. `start`: with the command that starts the board. */
export function ErrorPage({ title, detail, start = false, onRetry, retrying }: { title: string; detail: string; start?: boolean; onRetry: () => void; retrying: boolean }): ReactElement {
  return (
    <section role="alert" className="ab-page">
      <h1>{title}</h1>
      <p className="ab-lede">{detail}</p>
      {start ? <p className="ab-page-start"><StartBoard /></p> : null}
      <Retry onRetry={onRetry} retrying={retrying} />
    </section>
  );
}
