import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

export function Badge({ className, children }: { className?: string; children: ReactNode }): ReactElement {
  return (
    <span className={cn("inline-flex rounded-[var(--radius-row)] border border-[var(--hair-2)] px-1.5 text-[11px] text-[var(--t2)]", className)}>
      {children}
    </span>
  );
}
