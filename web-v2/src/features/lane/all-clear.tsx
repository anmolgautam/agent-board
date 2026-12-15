import { useLayoutEffect, useRef, useState, type ReactElement } from "react";
import { Link } from "../../app/router";
import "./lane.css";

/**
 * One merge today: the task, the merged SHA when the board recorded one, and the board's merge time. `at` is
 * `null` while the lane read serves no merge time: the line then keeps order and SHAs and claims no time.
 */
export type Merge = { id: string; title: string; sha: string | null; at: string | null };

export type MergeMark = Merge & { time: string; x: number; latest: boolean; label: boolean; end: boolean };

/** The day line holds at most this many merges (the Merged today preview is 5). */
const MAX_MARKS = 12;
/** Characters of a SHA on the line; the full value is in the link's label. */
const SHORT_SHA = 7;
/** A label's width in px (time over a 7-character SHA): the gap two labels need. */
const LABEL_PX = 60;
/** The gap on a desktop-width line (about 660 px), in percent. */
const DEFAULT_GAP = 9;
const HOUR = 3_600_000;

const clock = (date: Date) => date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

/**
 * Places today's merges on a line from the hour of the first merge to now. The latest merge is the large dot
 * and always keeps its label; an earlier label that would overlap the next shown one is dropped (its dot stays).
 * `gap` is a label's width in percent of the line; a right-aligned end label needs one and a half of it.
 */
export function mergeMarks(merges: readonly Merge[], now: Date, gap = DEFAULT_GAP): { start: string; end: string; items: MergeMark[] } {
  const dated = merges
    .map((merge) => ({ merge, t: merge.at === null ? Number.NaN : Date.parse(merge.at) }))
    .filter((entry) => !Number.isNaN(entry.t))
    .sort((a, b) => a.t - b.t)
    .slice(-MAX_MARKS);
  const end = now.getTime();
  const first = dated[0]?.t ?? end;
  const floor = new Date(first);
  floor.setMinutes(0, 0, 0);
  const start = Math.min(floor.getTime(), end - HOUR);
  const span = end - start;
  const items = dated.map(({ merge, t }, index) => {
    const x = Math.min(100, Math.max(0, ((t - start) / span) * 100));
    return { ...merge, time: clock(new Date(t)), x, latest: index === dated.length - 1, label: true, end: x > 88 };
  });
  let next: MergeMark | null = null;
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]!;
    item.label = next === null || next.x - item.x >= (next.end ? gap * 1.5 : gap);
    if (item.label) next = item;
  }
  return { start: clock(new Date(start)), end: clock(now), items };
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"];

function lede(count: number): string {
  if (count === 0) return "Nothing needs you. No merges yet today.";
  const number = WORDS[count] ?? String(count);
  return `Nothing needs you. ${number} ${count === 1 ? "merge" : "merges"} today.`;
}

/** Merges with no known time: evenly spaced in the order given, no latest mark, no clock. */
function untimedMarks(merges: readonly Merge[]): MergeMark[] {
  const shown = merges.slice(0, MAX_MARKS);
  return shown.map((merge, index) => ({ ...merge, time: "", x: ((index + 1) / (shown.length + 1)) * 100, latest: false, label: true, end: false }));
}

/** Positions go through the CSSOM: the content security policy refuses style attributes. */
function place(x: number, index: number) {
  return (node: HTMLElement | null) => {
    node?.style.setProperty("--x", `${x.toFixed(2)}%`);
    node?.style.setProperty("--i", String(index));
  };
}

/** The label gap for the line's drawn width, so a phone drops labels a desktop can keep. */
function useGap(): [(node: HTMLDivElement | null) => void, number] {
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  const [gap, setGap] = useState(DEFAULT_GAP);
  const seen = useRef(0);
  useLayoutEffect(() => {
    if (node === null || typeof ResizeObserver !== "function") return;
    const measure = () => {
      const width = node.getBoundingClientRect().width;
      if (width <= 0 || width === seen.current) return;
      seen.current = width;
      setGap(Math.max(DEFAULT_GAP, (LABEL_PX / width) * 100));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, gap];
}

/**
 * The Workspace when nothing needs the owner: one line, and today's merges as a time line. `total` is the exact
 * Merged today count; `merges` is only what the line can draw (a bounded preview).
 */
export function AllClear({ merges, total, now }: { merges: readonly Merge[]; total: number; now: Date }): ReactElement {
  const [measure, gap] = useGap();
  const timed = merges.length > 0 && merges.every((merge) => merge.at !== null);
  const marks = timed ? mergeMarks(merges, now, gap) : { start: "", end: "", items: untimedMarks(merges) };
  return (
    <section className="ab-page" aria-labelledby="ab-clear-h">
      <h1 id="ab-clear-h">You're caught up.</h1>
      <p className="ab-lede">{lede(total)}</p>
      {marks.items.length > 0 ? (
        <div className="ab-day" ref={measure}>
          <span className="ab-day-track" aria-hidden="true" />
          {marks.items.map((mark, index) => (
            <span key={`dot-${mark.id}`} ref={place(mark.x, index)} className="ab-day-dot" data-latest={mark.latest ? "" : undefined} aria-hidden="true" />
          ))}
          {timed ? <span className="ab-day-tick ln-mono" aria-hidden="true">{marks.start}</span> : null}
          <ul className="ab-day-labs" aria-label={timed ? `Today's merges, ${marks.start} to ${marks.end}` : "Today's merges"}>
            {marks.items.map((mark, index) => (
              <li key={mark.id}>
                <Link
                  to={{ view: "workspace", taskId: mark.id }}
                  ref={place(mark.x, index)}
                  className="ab-day-lab"
                  data-end={mark.end ? "" : undefined}
                  data-quiet={mark.label ? undefined : ""}
                  title={`${mark.id} ${mark.title}`}
                  aria-label={`${mark.id} ${mark.title}, merged ${timed ? mark.time : "today"}${mark.sha ? `, ${mark.sha}` : ""}`}
                >
                  {timed ? <span>{mark.time}</span> : null}
                  <span>{mark.sha ? mark.sha.slice(0, SHORT_SHA) : mark.id}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
