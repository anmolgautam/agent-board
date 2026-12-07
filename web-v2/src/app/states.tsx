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
