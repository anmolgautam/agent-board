export function splitWords(text: string, shown: number): { visible: string; rest: string } {
  const words = text.split(/\s+/).filter((word) => word.length > 0);
  const count = Math.max(0, Math.min(words.length, shown));
  return { visible: words.slice(0, count).join(" "), rest: words.slice(count).join(" ") };
}

export function revealCount(wordCount: number, elapsedMs: number, capMs = 1500): number {
  if (wordCount <= 0) return 0;
  const perWord = Math.min(30, capMs / wordCount);
  return Math.min(wordCount, Math.floor(elapsedMs / perWord));
}

export function visibleWordCount(
  wordCount: number,
  elapsedMs: number,
  options: { live: boolean; reduced: boolean; skipped: boolean },
): number {
  if (!options.live || options.reduced || options.skipped) return wordCount;
  return revealCount(wordCount, elapsedMs);
}
