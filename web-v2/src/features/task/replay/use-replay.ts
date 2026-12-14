import { useCallback, useEffect, useState } from "react";

export interface ReplayControl {
  /** The step shown, zero-based. */
  index: number;
  playing: boolean;
  /** Jump to a step. Any move by the reader stops playback. */
  goTo(index: number): void;
  next(): void;
  prev(): void;
  first(): void;
  last(): void;
  /** Play or pause. Playing from the last step starts over from the first. */
  toggle(): void;
}

/** Time on each step while playing. */
export const STEP_MS = 1500;

interface Held {
  key: string;
  /** Null until the reader moves: the replay then sits on the last step, however many steps have loaded. */
  index: number | null;
  playing: boolean;
}

/**
 * Where the replay is. It opens on the last step, so a finished task reads as it always did, and
 * returns there when `resetKey` changes (another task). Playback is one timer in this hook and
 * stops itself on the last step.
 */
export function useReplay(count: number, resetKey: string): ReplayControl {
  const end = Math.max(count - 1, 0);
  const [held, setHeld] = useState<Held>({ key: resetKey, index: null, playing: false });
  const current = held.key === resetKey ? held : { key: resetKey, index: null, playing: false };
  if (held.key !== resetKey) setHeld(current);
  const index = Math.min(current.index ?? end, end);
  const playing = current.playing && index < end;

  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      setHeld((previous) => {
        const next = Math.min((previous.index ?? end) + 1, end);
        return { ...previous, index: next, playing: next < end };
      });
    }, STEP_MS);
    return () => window.clearInterval(timer);
  }, [playing, end]);

  const goTo = useCallback((target: number) => setHeld((previous) => ({ ...previous, index: Math.min(Math.max(target, 0), end), playing: false })), [end]);
  const toggle = useCallback(
    () =>
      setHeld((previous) => {
        const at = previous.index ?? end;
        if (previous.playing && at < end) return { ...previous, playing: false };
        return { ...previous, index: at >= end ? 0 : at, playing: true };
      }),
    [end],
  );
  return {
    index,
    playing,
    goTo,
    next: () => goTo(index + 1),
    prev: () => goTo(index - 1),
    first: () => goTo(0),
    last: () => goTo(end),
    toggle,
  };
}
