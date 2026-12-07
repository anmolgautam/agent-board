import { BoardText } from "./ui/board-text";
import { useEffect, useState, type ReactElement } from "react";
import { splitWords, visibleWordCount } from "../reveal";

export function WordReveal({ text, live, names }: { text: string; live: boolean; names?: (string | null)[] }): ReactElement {
  const words = text.split(/\s+/).filter((word) => word.length > 0);
  const [reduced, setReduced] = useState(false);
  const [skipped, setSkipped] = useState(false);
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    const media = matchMedia("(prefers-reduced-motion: reduce)");
    const apply = () => setReduced(media.matches);
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);

  useEffect(() => {
    if (!live || reduced || skipped) return;
    const started = performance.now();
    const timer = window.setInterval(() => {
      const next = performance.now() - started;
      setElapsed(next);
      if (visibleWordCount(words.length, next, { live: true, reduced: false, skipped: false }) >= words.length) {
        window.clearInterval(timer);
      }
    }, 30);
    return () => window.clearInterval(timer);
  }, [live, reduced, skipped, words.length]);

  const shown = visibleWordCount(words.length, elapsed, { live, reduced, skipped });
  const parts = splitWords(text, shown);

  function skip(): void {
    setSkipped(true);
  }

  return (
    <p
      tabIndex={0}
      data-testid={live ? "live-reveal" : "history-reveal"}
      onClick={skip}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget || event.key === "Tab") return;
        event.preventDefault();
        skip();
      }}
    >
      <BoardText text={parts.visible} names={names} />
    </p>
  );
}
