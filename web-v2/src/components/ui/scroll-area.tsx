import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

export function ScrollArea({ className, children }: { className?: string; children: ReactNode }): ReactElement {
  return <div className={cn("overflow-auto", className)}>{children}</div>;
}
