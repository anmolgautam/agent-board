import type { ReactElement } from "react";

// The shell's 16 px line icons, drawn on the mock's grid (1.5 stroke). Decorative: meaning lives in the text beside them.
const PATHS = {
  work: ["M2.5 4.5h11M2.5 8h11M2.5 11.5h7"],
  pulse: ["M1.5 8.5h3l1.5-4 3 8 1.5-4h4"],
  list: ["M4.5 2.5h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-7a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2z", "M5 6h6M5 8.5h6M5 11h3.5"],
  agents: ["M8.25 6a2.25 2.25 0 1 1-4.5 0 2.25 2.25 0 0 1 4.5 0z", "M2.5 13c.4-2 1.8-3.2 3.5-3.2S9.1 11 9.5 13", "M10.5 4.2a2.2 2.2 0 0 1 0 3.9M11.5 9.9c1 .4 1.7 1.5 2 3.1"],
  dash: ["M3 13V8.5M6.5 13V4M10 13V7M13.5 13V10"],
  ask: ["M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0z", "M6.3 6.3a1.8 1.8 0 1 1 2.5 1.7c-.5.2-.8.6-.8 1.1v.4", "M8 11.4v.1"],
  stuck: ["M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0z", "M8 4.8V8.3l2 1.4"],
  talk: ["M2.5 4a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 13.5 4v5.5A1.5 1.5 0 0 1 12 11H7l-3 2.5V11a1.5 1.5 0 0 1-1.5-1.5z"],
  ready: ["M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0z"],
  cancelled: ["M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0z", "M6 6l4 4m0-4l-4 4"],
  clear: ["M14.25 8a6.25 6.25 0 1 1-12.5 0 6.25 6.25 0 0 1 12.5 0z", "M5.5 8.2l1.8 1.8 3.3-3.8"],
  down: ["M4.5 6.5L8 10l3.5-3.5"],
  up: ["M4.5 10L8 6.5 11.5 10"],
  updown: ["M5.5 6L8 3.5 10.5 6M5.5 10L8 12.5 10.5 10"],
  search: ["M11.25 7a4.25 4.25 0 1 1-8.5 0 4.25 4.25 0 0 1 8.5 0z", "M10.2 10.2L13 13"],
  back: ["M10 3.5L5.5 8l4.5 4.5"],
  inbox: ["M2 9.5l1.8-5.5h8.4L14 9.5V12.5H2z", "M2 9.5h3.5l1 1.5h3l1-1.5H14"],
  parked: ["M5.5 3.5v9M10.5 3.5v9"],
  retry: ["M13 8a5 5 0 1 1-1.5-3.55", "M13 2.5v3h-3"],
  plus: ["M8 3.5v9M3.5 8h9"],
} as const;

export type GlyphName = keyof typeof PATHS;

export function Glyph({ name, className = "ln-ico" }: { name: GlyphName; className?: string }): ReactElement {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={className}>
      {PATHS[name].map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}

/** The product mark: a short track with two beats behind and the current one ahead. */
export function Mark(): ReactElement {
  return (
    <svg className="ln-mark" viewBox="0 0 22 22" aria-hidden="true">
      <rect x=".5" y=".5" width="21" height="21" rx="6" fill="var(--t1)" />
      <path d="M5 11h12" stroke="var(--s1)" strokeWidth={1.6} strokeLinecap="round" />
      <circle cx="5.5" cy="11" r="1.8" fill="var(--s1)" />
      <circle cx="11" cy="11" r="1.8" fill="var(--s1)" />
      <circle cx="16.5" cy="11" r="2.6" fill="var(--t1)" stroke="var(--s1)" strokeWidth={1.6} />
    </svg>
  );
}
