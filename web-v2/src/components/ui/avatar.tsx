import { identitySlot } from "../../lib/agent-colour";
import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

/** Initials from an agent name: `codex-a` gives CA, `cursor-c3` gives C3, `observer` gives OB. */
export function initials(name: string): string {
  const parts = name.split("-").filter((part) => part.length > 0);
  if (parts.length <= 1) return name.slice(0, 2).toUpperCase();
  const last = parts[parts.length - 1] ?? "";
  const second = /^\d+$/.test(last) && parts.length === 2 ? last : last.slice(0, 1);
  return `${(parts[0] ?? "").slice(0, 1)}${second}`.toUpperCase();
}

type Props = { name: string; className?: string; children?: ReactNode };

/** Agent initials in the same hue as the name, on a lightly tinted circle. */
export function Avatar({ name, className, children }: Props): ReactElement {
  const slot = identitySlot(name);
  const hue = slot === undefined ? "" : `ac-${slot}`;
  return (
    <span data-slot={slot} title={name} className={cn("av h-6 w-6", hue, className)}>
      {initials(name)}
      {children}
    </span>
  );
}
