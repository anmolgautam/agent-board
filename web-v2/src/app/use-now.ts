import { useEffect, useState } from "react";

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
