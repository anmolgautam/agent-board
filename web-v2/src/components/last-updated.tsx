import type { ReactElement } from "react";
import { useStoppedAt } from "./stopped-at";

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

/** "14:05", with the day when it was not today: "28 Dec, 14:05". */
export function readTime(date: Date, now: Date): string {
  return `${date.toDateString() === now.toDateString() ? "" : `${day.format(date)}, `}${clock.format(date)}`;
}

/** "Last updated 14:05." Nothing while the time is unknown. */
export function lastUpdated(at: number | null | undefined, now = new Date()): string {
  return at == null ? "" : `Last updated ${readTime(new Date(at), now)}.`;
}

/** The line above rows that a failed refresh kept: what is old, how old it is, and Retry. Nothing while the board has stopped. */
export function RefreshFailed({ what, updatedAt, onRetry }: {
  what: string;
  updatedAt: number | null | undefined;
  onRetry: () => void;
}): ReactElement | null {
  if (useStoppedAt() !== null) return null;
  return (
    <p className="refresh-failed" aria-live="polite">
      {what} could not refresh. {lastUpdated(updatedAt)}{" "}
      <button type="button" className="refresh-failed-retry" onClick={onRetry}>Retry</button>
    </p>
  );
}
