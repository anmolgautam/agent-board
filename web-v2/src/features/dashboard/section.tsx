import type { ReactElement, ReactNode } from "react";
import type { useMark } from "../needs/mark";

export function Section({ id, title, low = false, mark, owner, count, children }: {
  id: string;
  title: string;
  /** Beside an `owner` title. Without it nothing waits: no dot. */
  count?: string;
  /** The title and one line of text beside it: a box with nothing in it takes no room. */
  low?: boolean;
  /** From `useMark`, for a section that an address can point to. */
  mark?: ReturnType<typeof useMark<HTMLElement>>;
  owner?: boolean;
  children: ReactNode;
}): ReactElement {
  return (
    <section {...mark} className="dashboard-section" data-low={low ? "" : undefined} aria-labelledby={id}>
      <h2 id={id} className="text-base font-semibold">
        {owner ? (
          <span className="dashboard-owner" data-clear={count === undefined ? "" : undefined}>
            {title}{count === undefined ? null : <> <span className="dashboard-owner-count">{count}</span></>}
          </span>
        ) : title}
      </h2>
      {children}
    </section>
  );
}

export function QueryNotice({ status, refresh }: { status: string; refresh: () => void }): ReactElement {
  if (status === "error") {
    return <p className="text-[var(--t2)] text-sm font-normal">Unavailable. <button type="button" className="dashboard-link" onClick={refresh}>Retry</button></p>;
  }

  return <p role="status" className="text-[var(--t2)] text-sm font-normal">Loading…</p>;
}
