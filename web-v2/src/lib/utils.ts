export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter((part) => typeof part === "string" && part.length > 0).join(" ");
}

/** Marks text the app cut short: one ellipsis, after dropping trailing spaces and periods, so a cut never reads as "….". */
export function ellipsize(cut: string): string {
  return `${cut.replace(/[\s.]+$/u, "")}…`;
}
