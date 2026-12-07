import type { ReactElement } from "react";

const BASE = { viewBox: "0 0 16 16", fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true } as const;

export function Tick({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M3.5 8.5l3 3 6-7" />
    </svg>
  );
}

export function MergeIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <circle cx="4.5" cy="3.5" r="1.6" />
      <circle cx="4.5" cy="12.5" r="1.6" />
      <circle cx="11.5" cy="9" r="1.6" />
      <path d="M4.5 5.1v5.8M11.5 7.4c0-2.2-2-2.9-4-2.9H6.6" />
    </svg>
  );
}

export function ReplyIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M6.5 3.5L3 7l3.5 3.5M3 7h6.5a3.5 3.5 0 013.5 3.5V12" />
    </svg>
  );
}

export function Chevron({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M6 3.5L10.5 8 6 12.5" />
    </svg>
  );
}

export function LinkIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M6.7 9.3a2.8 2.8 0 004 0l2-2a2.8 2.8 0 00-4-4l-.7.7M9.3 6.7a2.8 2.8 0 00-4 0l-2 2a2.8 2.8 0 004 4l.7-.7" />
    </svg>
  );
}
