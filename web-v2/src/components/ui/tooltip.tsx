import { useId, type ReactElement, type ReactNode } from "react";

/** Hover and focus use CSS. A popover library would write a style attribute. */
export function Tooltip({ label, tip }: { label: ReactNode; tip: string }): ReactElement {
  const tipId = useId();
  return (
    <span className="group relative inline-flex">
      <button type="button" aria-describedby={tipId} className="rounded-[var(--radius-row)] border border-[var(--hair-2)] px-2 py-1">{label}</button>
      <span
        id={tipId}
        role="tooltip"
        className="pointer-events-none absolute left-0 top-full z-10 mt-1 hidden rounded-[var(--radius-row)] bg-[var(--s4)] px-2 py-1 text-[var(--t2)] shadow-[var(--shadow)] group-focus-within:block group-hover:block"
      >
        {tip}
      </span>
    </span>
  );
}
