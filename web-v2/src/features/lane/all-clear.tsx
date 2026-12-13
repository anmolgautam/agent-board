import type { ReactElement } from "react";
import { Link } from "../../app/router";
import "./lane.css";

/** One merge today: the task, the merged SHA when the board recorded one, and the board's merge time. */
export type Merge = { id: string; title: string; sha: string | null; at: string };

export type MergeMark = Merge & { time: string; x: number; latest: boolean; label: boolean; end: boolean };

/** The day line holds at most this many merges (the Merged today preview is 5). */
const MAX_MARKS = 12;
/** Two labels closer than this, in percent of the line, would overlap. */
const GAP = 9;
const HOUR = 3_600_000;

const clock = (date: Date) => date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });

/**
 * Places today's merges on a line from the hour of the first merge to now. The latest merge is the large dot
 * and always keeps its label; an earlier label that would overlap the next shown one is dropped (its dot stays).
 */
export function mergeMarks(merges: readonly Merge[], now: Date): { start: string; end: string; items: MergeMark[] } {
  const dated = merges
    .map((merge) => ({ merge, t: Date.parse(merge.at) }))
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
  let next = Number.POSITIVE_INFINITY;
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]!;
    item.label = item.latest || next - item.x >= GAP;
    if (item.label) next = item.x;
  }
  return { start: clock(new Date(start)), end: clock(now), items };
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"];

function lede(count: number): string {
  if (count === 0) return "Nothing needs you. No merges yet today.";
  const number = WORDS[count] ?? String(count);
  return `Nothing needs you. ${number} ${count === 1 ? "merge" : "merges"} today.`;
}

/** Positions go through the CSSOM: the content security policy refuses style attributes. */
function place(x: number, index: number) {
  return (node: HTMLElement | null) => {
    node?.style.setProperty("--x", `${x.toFixed(2)}%`);
    node?.style.setProperty("--i", String(index));
  };
}

/** The Workspace when nothing needs the owner: one line, and today's merges as a time line. */
export function AllClear({ merges, now }: { merges: readonly Merge[]; now: Date }): ReactElement {
  const marks = mergeMarks(merges, now);
  return (
    <section className="ab-page" aria-labelledby="ab-clear-h">
      <h1 id="ab-clear-h">You're caught up.</h1>
      <p className="ab-lede">{lede(marks.items.length)}</p>
      {marks.items.length > 0 ? (
        <div className="ab-day">
          <span className="ab-day-track" aria-hidden="true" />
          {marks.items.map((mark, index) => (
            <span key={`dot-${mark.id}`} ref={place(mark.x, index)} className="ab-day-dot" data-latest={mark.latest ? "" : undefined} aria-hidden="true" />
          ))}
          <span className="ab-day-tick ln-mono" aria-hidden="true">{marks.start}</span>
          <ul className="ab-day-labs" aria-label={`Today's merges, ${marks.start} to ${marks.end}`}>
            {marks.items.map((mark, index) => (
              <li key={mark.id}>
                <Link
                  to={{ view: "workspace", taskId: mark.id }}
                  ref={place(mark.x, index)}
                  className="ab-day-lab"
                  data-end={mark.end ? "" : undefined}
                  data-quiet={mark.label ? undefined : ""}
                  title={`${mark.id} ${mark.title}`}
                  aria-label={`${mark.id} ${mark.title}, merged ${mark.time}`}
                >
                  <span>{mark.time}</span>
                  <span>{mark.sha ?? mark.id}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
