import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { BoardText } from "../components/ui/board-text";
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
          {state.refreshError ? <Notice compact kind="alert" text={`Could not refresh ${taskId}; showing what was loaded. ${state.refreshError.message}`} onRetry={state.retry} retrying={state.retrying} /> : null}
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

/** The owner can see no boards: say so, and read the board list again on request. */
export function NoBoards({ onRefresh }: { onRefresh: () => void }): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-noboards-h">
      <h1 id="ab-noboards-h">No boards available</h1>
      <p className="ab-lede">This sign-in can see no boards yet. When a lead adds you to one, refresh.</p>
      <button type="button" className="ab-retry" onClick={onRefresh}>
        Refresh
      </button>
    </section>
  );
}

const clock = (date: Date) => date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

/**
 * The feed is stale or the board is offline: what is shown is kept, with the time of the last successful read
 * (never the time of the latest work event) and a Retry. With no successful read yet it says nothing loaded.
 */
export function StaleNotice({ offline, catchingUp = false, updatedAt, onRetry, retrying }: { offline: boolean; catchingUp?: boolean; updatedAt: Date | null; onRetry: () => void; retrying: boolean }): ReactElement {
  const text = catchingUp ? "Catching up with the board." : offline ? "Board offline." : updatedAt === null ? "Could not load tasks." : "Could not refresh.";
  return (
    <div role="status" className="ab-stale">
      <span>{text}</span>
      {updatedAt !== null ? <span className="ln-mono">Updated {clock(updatedAt)}</span> : null}
      <Retry onRetry={onRetry} retrying={retrying} label={catchingUp ? "Refresh" : "Retry"} />
    </div>
  );
}

/**
 * One POSIX shell word for `value`. Board names may hold spaces and shell syntax, and the owner pastes this
 * into a shell: anything beyond letters, digits and `._/-` (or a leading `-`) is single-quoted, with each `'`
 * written as `'\''`. Callers put `--` before it, so a name starting with `-` is never read as an option.
 */
export function quoteArg(value: string): string {
  if (/^[A-Za-z0-9._/][A-Za-z0-9._/-]*$/.test(value)) return value;
  return `'${value.replace(/'/g, "'\\''")}'`;
}

/** The board counted nothing, but stopped before its last wake request: not an all-clear. */
export function UnsurePage(): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-unsure-h">
      <h1 id="ab-unsure-h">Not every wake request could be checked.</h1>
      <p className="ab-lede">No decision and no merge needs you. The Agents page shows each agent that needs your approval.</p>
      <Link to={{ view: "agents", viewQuery: null, hash: "" }} className="ab-retry">Open Agents</Link>
    </section>
  );
}

/** Only wake requests wait: no task to open, and not an all-clear. */
export function RequestsPage({ count }: { count: number }): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-requests-h">
      <h1 id="ab-requests-h">{count} wake {count === 1 ? "request needs" : "requests need"} you.</h1>
      <p className="ab-lede">An agent asks that the board may start it when it is needed. The Dashboard has the command to approve it.</p>
      <Link to={{ view: "dashboard", viewQuery: null, hash: "" }} className="ab-retry">Open the Dashboard</Link>
    </section>
  );
}

/** A board with no tasks: one line and the command that opens the first one. */
export function EmptyBoard({ board }: { board: string }): ReactElement {
  return (
    <section className="ab-page" aria-labelledby="ab-empty-h">
      <h1 id="ab-empty-h">Open your first task</h1>
      <p className="ab-lede">The lead writes the brief in brief.md, then opens the task from the command line. Agents pick it up here.</p>
      <code className="ab-cmd">{`board task create --brief brief.md -- ${quoteArg(board)}`}</code>
    </section>
  );
}

/** A read the page needs has failed: what happened, what to do, and Retry. */
export function ErrorPage({ title, detail, onRetry, retrying }: { title: string; detail: string; onRetry: () => void; retrying: boolean }): ReactElement {
  return (
    <section role="alert" className="ab-page">
      <h1>{title}</h1>
      <p className="ab-lede">{detail}</p>
      <Retry onRetry={onRetry} retrying={retrying} />
    </section>
  );
}
