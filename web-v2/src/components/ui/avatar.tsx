import { identitySlot } from "../../lib/agent-colour";
import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

const TOOLS: Readonly<Record<string, string>> = { claude: "C", codex: "X", cursor: "U", grok: "G", opencode: "O" };

/**
 * The mark in an agent's circle, from its name alone. A name that starts with a known tool gives the tool's letter and
 * its number (`claude-builder-30` gives C30), or the first letter of its role when it has no number of one or two
 * digits (`codex-coordinator` gives XC). Any other name keeps two initials: `observer` gives OB, `studio-lead` SL.
 */
export function initials(name: string): string {
  const parts = name.split("-").filter((part) => part.length > 0);
  const [first = "", second] = parts;
  if (second === undefined) return name.slice(0, 2).toUpperCase();
  const last = parts[parts.length - 1] ?? "";
  const tool = Object.hasOwn(TOOLS, first.toLowerCase()) ? TOOLS[first.toLowerCase()] : undefined;
  if (tool !== undefined) return tool + (/(?<!\d)\d{1,2}$/.exec(last)?.[0] ?? second.slice(0, 1).toUpperCase());
  return `${first.slice(0, 1)}${/^\d+$/.test(last) && parts.length === 2 ? last : last.slice(0, 1)}`.toUpperCase();
}

type Props = { name: string; className?: string; children?: ReactNode };

/** Agent initials in the same hue as the name, on a lightly tinted circle. */
export function Avatar({ name, className, children }: Props): ReactElement {
  const slot = identitySlot(name);
  const hue = slot === undefined ? "" : `ac-${slot}`;
  const mark = initials(name);
  return (
    <span data-slot={slot} data-long={mark.length > 2 ? "" : undefined} title={name} className={cn("av h-6 w-6", hue, className)}>
      <span className="av-mark">{mark}</span>
      {children}
    </span>
  );
}
