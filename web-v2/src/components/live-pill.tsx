import { useEffect, useState, type CSSProperties, type ReactElement } from "react";
import { agentHue, slotOf } from "../lib/agent-colour";
import "./live-pill.css";

export type Freshness = "active" | "waiting" | "quiet";

/** What an agent is doing now on a task, as the board serves it. */
export type LiveActivity = {
  agent: string;
  phrase: string;
  source: "slot" | "review" | "run" | "claim";
  freshness: Freshness;
  since: string | null;
};

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
/** Each agent's sweep starts this much later per colour slot, so pills never pulse in step. */
const STAGGER_MS = 230;

/** `5s`, `2m`, `3h`, `2d`. Empty when the start is missing or unreadable. */
export function elapsed(since: string | null, now: Date): string {
  if (since === null) return "";
  const start = Date.parse(since);
  if (Number.isNaN(start)) return "";
  const gone = Math.max(0, now.getTime() - start);
  if (gone < MINUTE) return `${Math.floor(gone / SECOND)}s`;
  if (gone < HOUR) return `${Math.floor(gone / MINUTE)}m`;
  if (gone < DAY) return `${Math.floor(gone / HOUR)}h`;
  return `${Math.floor(gone / DAY)}d`;
}

const UNIT: ReadonlyArray<[string, number]> = [["day", DAY], ["hour", HOUR], ["minute", MINUTE], ["second", SECOND]];

function spoken(since: string | null, now: Date): string {
  const start = since === null ? Number.NaN : Date.parse(since);
  if (Number.isNaN(start)) return "";
  const gone = Math.max(0, now.getTime() - start);
  const [name, size] = UNIT.find(([, size]) => gone >= size) ?? UNIT[3] as [string, number];
  const count = Math.floor(gone / size);
  return `${count} ${name}${count === 1 ? "" : "s"}`;
}

/** A ticking clock for the timer; stops while the tab is hidden. */
function useTick(enabled: boolean): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    if (!enabled) return;
    setNow(new Date());
    const timer = window.setInterval(() => { if (!document.hidden) setNow(new Date()); }, 15 * SECOND);
    return () => window.clearInterval(timer);
  }, [enabled]);
  return now;
}

function useHidden(): boolean {
  const [hidden, setHidden] = useState(() => document.hidden);
  useEffect(() => {
    const onChange = () => setHidden(document.hidden);
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return hidden;
}

/** The soft pill for one agent's live work: sweep and breathing only while active and visible. */
export function LivePill({ activity, showName = true, now: given }: {
  activity: LiveActivity;
  showName?: boolean;
  /** A clock the caller already keeps (the lane's); without it the pill ticks by itself. */
  now?: Date;
}): ReactElement {
  const { agent, phrase, freshness, since } = activity;
  const timed = freshness !== "quiet" && since !== null;
  const ticked = useTick(timed && given === undefined);
  const now = given ?? ticked;
  const hidden = useHidden();
  const time = timed ? elapsed(since, now) : "";
  const offset = (slotOf(agent) * STAGGER_MS) % 3600;
  const label = `${agent}: ${phrase}${time ? `, ${spoken(since, now)}` : ""}`;
  return (
    <span
      className={`live-pill ${agentHue(agent)}`}
      data-freshness={freshness}
      data-offset={offset}
      data-paused={hidden ? "" : undefined}
      style={{ "--live-delay": `${offset}ms` } as CSSProperties}
      aria-label={label}
    >
      <span className="live-pill-dot" aria-hidden="true" />
      {showName ? <span className="live-pill-name" aria-hidden="true">{agent}</span> : null}
      <span className="live-pill-phrase" aria-hidden="true">{phrase}</span>
      {time ? <span className="live-pill-time" aria-hidden="true">{time}</span> : null}
    </span>
  );
}
