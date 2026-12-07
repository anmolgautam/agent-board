export function formatClock(iso: string, timeZone?: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone }).format(date);
}

export function formatRange(startIso: string, endIso: string, timeZone?: string): string {
  const start = formatClock(startIso, timeZone);
  const end = formatClock(endIso, timeZone);
  return start === end || end === "" ? start : `${start} to ${end}`;
}

export { slotOf as agentSlot } from "../../lib/agent-colour";


export type TextPart = { kind: "text" | "mention"; text: string };

/** Splits `@name` mentions out of plain text. The result is rendered as text nodes only. */
export function splitMentions(text: string): TextPart[] {
  const parts: TextPart[] = [];
  for (const piece of text.split(/(@[A-Za-z0-9][\w-]*)/)) {
    if (piece === "") continue;
    parts.push({ kind: piece.startsWith("@") && piece.length > 1 ? "mention" : "text", text: piece });
  }
  return parts;
}
