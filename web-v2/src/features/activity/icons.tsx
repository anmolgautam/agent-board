import type { ReactElement } from "react";

/** The approved mock's 16 px line icons that Activity needs and the shared icon set does not have. */
const PATHS = {
  owner: ["M8 1.75a6.25 6.25 0 1 0 0 12.5 6.25 6.25 0 0 0 0-12.5z", "M6.3 6.3a1.8 1.8 0 1 1 2.5 1.7c-.5.2-.8.6-.8 1.1v.4", "M8 11.4v.1"],
  talk: ["M2.5 4a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 13.5 4v5.5A1.5 1.5 0 0 1 12 11H7l-3 2.5V11a1.5 1.5 0 0 1-1.5-1.5z"],
  stuck: ["M8 1.75a6.25 6.25 0 1 0 0 12.5 6.25 6.25 0 0 0 0-12.5z", "M8 4.8V8.3l2 1.4"],
  cancelled: ["M8 1.75a6.25 6.25 0 1 0 0 12.5 6.25 6.25 0 0 0 0-12.5z", "M6 6l4 4M10 6l-4 4"],
  board: ["M3 6h10M3 10h10M6.5 2.5 5.5 13.5M10.5 2.5l-1 11"],
  down: ["M4.5 6.5 8 10l3.5-3.5"],
} as const;

export type ActivityIconName = keyof typeof PATHS;

export function ActivityIcon({ name, className = "" }: { name: ActivityIconName; className?: string }): ReactElement {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false" className={`a-ico ${className}`.trim()}>
      {PATHS[name].map((d) => <path key={d} d={d} />)}
    </svg>
  );
}
