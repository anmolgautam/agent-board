import { BoardText } from "../components/ui/board-text";

import type { ReactElement, ReactNode } from "react";
import { TaskSourceProvider } from "../features/task";
import type { Issue } from "./shim/use-workspace";
import type { TaskState } from "./task-source";

type NoticeProps = { kind: "status" | "alert"; text: string; onRetry?: () => void; retrying?: boolean; compact?: boolean };

/**
 * A plain-text column state: loading or a failure with an optional Retry. Never a bare spinner. While the
 * retry is in flight the button says so and ignores presses (aria-disabled, so keyboard focus stays on it).
 */
export function Notice({ kind, text, onRetry, retrying = false, compact = false }: NoticeProps): ReactElement {
  return (
    <div role={kind} className={compact ? "mx-4 my-2 text-[12.5px] text-t2" : "m-5 text-t2"}>
      <p><BoardText text={text} /></p>
      {onRetry ? (
        <button type="button" className="btn mt-2 px-3 py-1 text-[12.5px] text-t1" onClick={retrying ? undefined : onRetry} aria-disabled={retrying || undefined}>
          {retrying ? "Retrying…" : "Retry"}
        </button>
      ) : null}
    </div>
  );
}

/** The task column for each settled phase. The story (`children`) is only mounted once the task is ready. */
export function TaskPane({ state, taskId, children }: { state: TaskState; taskId: string; children: ReactNode }): ReactElement {
  switch (state.phase) {
    case "loading":
      return <Notice kind="status" text={`Loading ${taskId}…`} />;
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

/** Nothing to list: a new board, or a space the server does not know. */
export function CentreEmpty({ board, space }: { board: string; space: string }): ReactElement {
  return (
    <>
      <div className="sticky-head flex h-11 items-center gap-2 border-b px-4 hr">
        <h1 className="text-[13.5px] font-semibold">{board}</h1>
      </div>
      <p className="px-4 py-6 text-center text-[12.5px] text-t3">
        {space === "all" ? "No tasks on this board yet." : `No tasks to show for the space ${space}. The server has no spaces yet.`}
      </p>
    </>
  );
}

type Listed = Pick<Issue, "label" | "status" | "stale" | "retry" | "retrying">;

/** One alert for a set of failed reads. Its Retry repeats exactly those reads. */
function Failed({ issues, text, compact }: { issues: Listed[]; text: string; compact: boolean }): ReactElement | null {
  if (issues.length === 0) return null;
  const retry = () => {
    for (const issue of issues) issue.retry();
  };
  return <Notice compact={compact} kind="alert" text={text} onRetry={retry} retrying={issues.every((issue) => issue.retrying)} />;
}

const names = (issues: Listed[]) => issues.map((issue) => issue.label).join(", ");

/**
 * Reads that are loading or failed, named. They are never drawn as empty lists. A failed read whose earlier
 * data is still shown says so. Each alert's Retry repeats only the reads it names.
 */
export function IssueStrip({ issues }: { issues: Listed[] }): ReactElement | null {
  const failed = issues.filter((issue) => issue.status === "error" && !issue.stale);
  const stale = issues.filter((issue) => issue.status === "error" && issue.stale);
  const loading = issues.filter((issue) => issue.status === "loading");
  if (failed.length === 0 && stale.length === 0 && loading.length === 0) return null;
  return (
    <>
      <Failed compact issues={failed} text={`Could not load: ${names(failed)}.`} />
      <Failed compact issues={stale} text={`Could not refresh: ${names(stale)}. Showing what was loaded.`} />
      {loading.length > 0 ? <Notice compact kind="status" text={`Loading: ${names(loading)}.`} /> : null}
    </>
  );
}

/** The folded rail's version: too narrow for sentences, so each failure is a named alert holding a small Retry. */
export function FoldedIssues({ issues }: { issues: Listed[] }): ReactElement | null {
  const failed = issues.filter((issue) => issue.status === "error");
  const loading = issues.filter((issue) => issue.status === "loading");
  if (failed.length === 0 && loading.length === 0) return null;
  const label = [
    failed.some((issue) => !issue.stale) ? `Could not load: ${names(failed.filter((issue) => !issue.stale))}.` : "",
    failed.some((issue) => issue.stale) ? `Could not refresh: ${names(failed.filter((issue) => issue.stale))}.` : "",
  ].filter(Boolean).join(" ");
  const retrying = failed.every((issue) => issue.retrying);
  return (
    <div className="flex flex-col items-center gap-1 py-1">
      {failed.length > 0 ? (
        <div role="alert" aria-label={label} title={label}>
          <button
            type="button"
            className="btn px-1.5 py-0.5 text-[11px] text-t1"
            aria-disabled={retrying || undefined}
            onClick={retrying ? undefined : () => { for (const issue of failed) issue.retry(); }}
          >
            {retrying ? "…" : "Retry"}
          </button>
        </div>
      ) : null}
      {loading.length > 0 ? (
        <span role="status" aria-label={`Loading: ${names(loading)}.`} title={`Loading: ${names(loading)}.`} className="mono text-[11px] text-t3">
          …
        </span>
      ) : null}
    </div>
  );
}
/* Owner page v2 states. Styles: features/lane/lane.css (loaded by the shell). */

function Retry({ onRetry, retrying }: { onRetry: () => void; retrying: boolean }): ReactElement {
  return (
    <button type="button" className="ab-retry" onClick={retrying ? undefined : onRetry} aria-disabled={retrying || undefined}>
      {retrying ? "Retrying…" : "Retry"}
    </button>
  );
}

/** The content area while its read loads: skeleton rows in the page's shape. No spinner, no sentence. */
export function ContentSkeleton(): ReactElement {
  return (
    <div role="status" aria-label="Loading" className="ab-skeleton">
      {Array.from({ length: 6 }, (_, index) => (
        <span key={index} data-skeleton="" className="ln-bone" />
      ))}
    </div>
  );
}

const clock = (date: Date) => date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

/**
 * The feed is stale or the board is offline: what is shown is kept, with the time of the last successful read
 * (never the time of the latest work event) and a Retry.
 */
export function StaleNotice({ offline, updatedAt, onRetry, retrying }: { offline: boolean; updatedAt: Date | null; onRetry: () => void; retrying: boolean }): ReactElement {
  return (
    <div role="status" className="ab-stale">
      <span>{offline ? "Board offline." : "Could not refresh."}</span>
      {updatedAt !== null ? <span className="ln-mono">Updated {clock(updatedAt)}</span> : null}
      <Retry onRetry={onRetry} retrying={retrying} />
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
