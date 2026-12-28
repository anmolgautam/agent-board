import { identitySlot } from "../../lib/agent-colour";
import type { ReactElement, ReactNode } from "react";
import { cn } from "../../lib/utils";

const TOOLS: Readonly<Record<string, string>> = { claude: "C", codex: "X", cursor: "U", grok: "G", opencode: "O" };

/**
 * An agent's mark, from its name alone. A name that starts with a known tool gives the tool's letter and its number
 * (`claude-builder-30` gives C30), or the first letter of its role when it has no number (`codex-coordinator` gives
 * XC). A number of more than three digits keeps its last three, so a mark has four signs at most. Any other name keeps two initials: `observer` gives OB, `studio-lead` SL.
 */
export function initials(name: string): string {
  const parts = name.split("-").filter((part) => part.length > 0);
  const [first = "", second] = parts;
  if (second === undefined) return name.slice(0, 2).toUpperCase();
  const last = parts[parts.length - 1] ?? "";
  const tool = Object.hasOwn(TOOLS, first.toLowerCase()) ? TOOLS[first.toLowerCase()] : undefined;
  if (tool !== undefined) return tool + (/\d{1,3}$/.exec(last)?.[0] ?? second.slice(0, 1).toUpperCase());
  return `${first.slice(0, 1)}${/^\d+$/.test(last) && parts.length === 2 ? last.slice(-3) : last.slice(0, 1)}`.toUpperCase();
}

type Props = {
  name: string;
  className?: string;
  /** The place around the mark shows the full name on hover itself, so the mark brings no browser tip of its own. */
  named?: boolean;
  children?: ReactNode;
};

/** An agent's mark in the same hue as its name, on a lightly tinted shape. */
export function Avatar({ name, className, named = false, children }: Props): ReactElement {
  const slot = identitySlot(name);
  const hue = slot === undefined ? "" : `ac-${slot}`;
  return (
    <span data-slot={slot} title={named ? undefined : name} className={cn("av", hue, className)}>
      {initials(name)}
      {children}
    </span>
  );
}
