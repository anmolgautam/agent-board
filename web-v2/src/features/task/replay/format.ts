const day = (date: Date, timeZone?: string) => new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone }).format(date);

/** "Today 13:24", "Yesterday 13:24", or "13 Dec 13:24". Empty for a time that does not parse. */
export function dayClock(iso: string, nowMs: number, timeZone?: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone }).format(date);
  const when = day(date, timeZone);
  if (when === day(new Date(nowMs), timeZone)) return `Today ${clock}`;
  if (when === day(new Date(nowMs - 86_400_000), timeZone)) return `Yesterday ${clock}`;
  const label = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone }).format(date);
  return `${label} ${clock}`;
}

/** Time since the brief: "start", "9m in", "4h 22m in", "2d 3h in". Empty when the brief's time is unknown. */
export function sinceBrief(startIso: string, atIso: string): string {
  if (startIso === "") return "";
  const minutes = Math.round((Date.parse(atIso) - Date.parse(startIso)) / 60_000);
  if (!Number.isFinite(minutes) || minutes <= 0) return "start";
  if (minutes < 60) return `${minutes}m in`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours}h ${String(minutes % 60).padStart(2, "0")}m in`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h in`;
}
