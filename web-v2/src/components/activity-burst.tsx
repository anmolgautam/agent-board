import type { ReactElement } from "react";

export function ActivityBurst({ title, text }: { title: string; text: string }): ReactElement {
  return (
    <section aria-label="Activity" className="rounded-[var(--radius-card)] border border-[var(--hair)] bg-[var(--s2)] p-3">
      <p className="font-semibold">{title}</p>
      <p className="text-[var(--t2)]">{text}</p>
    </section>
  );
}
