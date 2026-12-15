// The mock's 16 px line icons that All tasks needs. Decorative: the meaning is always in the text beside them.
import type { ReactElement } from "react";

const PATHS = {
  search: "M11.25 7a4.25 4.25 0 1 1-8.5 0 4.25 4.25 0 0 1 8.5 0zM10.2 10.2 13 13",
  talk: "M2.5 4a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 13.5 4v5.5A1.5 1.5 0 0 1 12 11H7l-3 2.5V11a1.5 1.5 0 0 1-1.5-1.5z",
  stuck: "M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0zM8 4.8v3.5l2 1.4",
  down: "m4.5 6.5 3.5 3.5 3.5-3.5",
} as const;

export type AtIconName = keyof typeof PATHS;

export function AtIcon({ name, className = "at-ico" }: { name: AtIconName; className?: string }): ReactElement {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={className}>
      <path d={PATHS[name]} />
    </svg>
  );
}
