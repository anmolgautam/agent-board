import type { ReactElement } from "react";

export function Typing({ name }: { name: string }): ReactElement {
  return (
    <p className="motion text-[var(--t2)]" role="status">
      <span className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-[var(--pass)]" aria-hidden="true" />
      {name} is working
    </p>
  );
}
