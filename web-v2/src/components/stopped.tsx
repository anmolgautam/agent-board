import type { ReactElement } from "react";
import { readTime } from "./last-updated";
import { useCopy } from "./use-copy";

const START = "board up";

/** The command that starts the board, with its copy button. */
export function StartBoard(): ReactElement {
  const [state, copy] = useCopy(START);
  return (
    <span className="ab-start">
      <code>{START}</code>
      <button type="button" className="ab-retry" aria-label="Copy the command" onClick={copy}>
        {state === "copied" ? "Copied" : "Copy"}
      </button>
      {state === "failed" ? <span>Could not copy. Select the text.</span> : null}
      <span role="status" className="sr-only">{state === "copied" ? "Copied" : ""}</span>
    </span>
  );
}

/** The one line above a page that the board does not answer any more: what to do, and how old the page is. */
export function StoppedLine({ readAt, onRetry, retrying }: { readAt: Date | null; onRetry: () => void; retrying: boolean }): ReactElement {
  return (
    <div className="ab-stale" data-stopped="">
      <span role="status" className="ab-stopped">The board does not answer. Start it in your terminal:</span>
      <StartBoard />
      {readAt === null ? null : <span className="ab-asof">This page is from {readTime(readAt, new Date())}.</span>}
      <button type="button" className="ab-retry" onClick={retrying ? undefined : onRetry} aria-disabled={retrying || undefined}>
        {retrying ? "Retrying…" : "Retry"}
      </button>
    </div>
  );
}
