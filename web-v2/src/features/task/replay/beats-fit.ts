/** A beat label on the replay line, placed by its share of the track. */
export interface BeatPlace {
  key: string;
  at: number;
  width: number;
  current: boolean;
}

/**
 * Which beat labels have room. A label that would print over another is left out.
 * The current beat is kept first, then the first and last, then the rest in order.
 */
export function beatsThatFit(beats: readonly BeatPlace[], track: number): Set<string> {
  if (track <= 0 || beats.length === 0) return new Set(beats.map((beat) => beat.key));
  const last = beats.length - 1;
  const ranked = [...beats].sort((a, b) => {
    const rank = (beat: BeatPlace) => (beat.current ? 0 : beat === beats[0] || beat === beats[last] ? 1 : 2);
    return rank(a) - rank(b) || a.at - b.at;
  });
  const kept: BeatPlace[] = [];
  const box = (beat: BeatPlace): [number, number] => {
    const mid = beat.at * track;
    if (beat.at <= 0) return [0, beat.width];
    if (beat.at >= 1) return [track - beat.width, track];
    return [mid - beat.width / 2, mid + beat.width / 2];
  };
  const overlaps = (a: BeatPlace, b: BeatPlace): boolean => {
    const [a0, a1] = box(a);
    const [b0, b1] = box(b);
    return a0 < b1 + 4 && b0 < a1 + 4;
  };
  for (const beat of ranked) {
    if (kept.some((other) => overlaps(beat, other))) continue;
    kept.push(beat);
  }
  return new Set(kept.map((beat) => beat.key));
}
