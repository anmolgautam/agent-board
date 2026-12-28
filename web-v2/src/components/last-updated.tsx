import type { ReactElement } from "react";

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

/** "Last updated 14:05.", with the day when it was not today. Nothing while the time is unknown. */
export function lastUpdated(at: number | null | undefined, now = new Date()): string {
  if (at == null) return "";
  const date = new Date(at);
  const today = date.toDateString() === now.toDateString();
  return `Last updated ${today ? "" : `${day.format(date)}, `}${clock.format(date)}.`;
}

/** The line above rows that a failed refresh kept: what is old, how old it is, and Retry. */
export function RefreshFailed({ what, updatedAt, onRetry }: {
  what: string;
  updatedAt: number | null | undefined;
  onRetry: () => void;
}): ReactElement {
  return (
    <p className="refresh-failed" aria-live="polite">
      {what} could not refresh. {lastUpdated(updatedAt)}{" "}
      <button type="button" className="refresh-failed-retry" onClick={onRetry}>Retry</button>
    </p>
  );
}
