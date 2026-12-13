import type { ReactElement } from "react";

const BASE = { viewBox: "0 0 16 16", fill: "none", stroke: "currentColor", strokeWidth: 1.5, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true } as const;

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

export function ChevronDown({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M4.5 6.5L8 10l3.5-3.5" />
    </svg>
  );
}

export function CopyIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" />
      <path d="M10.5 3.5v-.5a1 1 0 00-1-1h-6a1 1 0 00-1 1v6a1 1 0 001 1h.5" />
    </svg>
  );
}

export function CommitIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <circle cx="8" cy="8" r="2.5" />
      <path d="M1.5 8h4M10.5 8h4" />
    </svg>
  );
}

export function FileIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M4 1.75h5l3 3v9.5H4z" />
      <path d="M9 1.75v3h3" />
    </svg>
  );
}

export function ImageIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <rect x="2" y="3" width="12" height="10" rx="1.5" />
      <circle cx="6" cy="6.5" r="1" />
      <path d="M2.5 12l3.5-3.5 2.5 2.5 2-2 3 3" />
    </svg>
  );
}

export function CircleTick({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <circle cx="8" cy="8" r="6.25" />
      <path d="M5.5 8.2l1.8 1.8 3.3-3.8" />
    </svg>
  );
}

export function StopIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <circle cx="8" cy="8" r="6.25" />
      <path d="M5.5 10.5l5-5" />
    </svg>
  );
}

export function TalkIcon({ className }: { className?: string }): ReactElement {
  return (
    <svg {...BASE} className={className}>
      <path d="M2.5 4a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 13.5 4v5.5A1.5 1.5 0 0 1 12 11H7l-3 2.5V11a1.5 1.5 0 0 1-1.5-1.5z" />
    </svg>
  );
}
