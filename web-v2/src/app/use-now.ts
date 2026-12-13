import { useEffect, useRef, useState } from "react";

const MINUTE = 60_000;

/** The time, refreshed once a minute: row ages and the all-clear line stay current while nothing else changes. */
export function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), MINUTE);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/** Calls `onChange` once each time the local date of `now` changes (not on the first render). */
export function useDayChange(now: Date, onChange: () => void): void {
  const day = now.toDateString();
  const seen = useRef(day);
  const latest = useRef(onChange);
  latest.current = onChange;
  useEffect(() => {
    if (seen.current === day) return;
    seen.current = day;
    latest.current();
  }, [day]);
}
