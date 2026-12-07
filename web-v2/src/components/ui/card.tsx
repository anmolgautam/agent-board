import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

export function Card({ className, children }: { className?: string; children: ReactNode }): ReactElement {
  return (
    <article className={cn("rounded-[var(--radius-card)] border border-[var(--hair)] bg-[var(--s2)] p-3 shadow-[var(--shadow)]", className)}>
      {children}
    </article>
  );
}

export function CardHeader({ children }: { children: ReactNode }): ReactElement {
  return <header className="mb-1">{children}</header>;
}

export function CardTitle({ children }: { children: ReactNode }): ReactElement {
  return <h3 className="text-[13px] font-semibold">{children}</h3>;
}

export function CardContent({ children }: { children: ReactNode }): ReactElement {
  return <div>{children}</div>;
}
