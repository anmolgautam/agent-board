import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactElement } from "react";
import { CommitId } from "../../../components/ui/commit-id";
import { BEAT_LABEL } from "../beats";
import { beatsThatFit } from "./beats-fit";
import { Var } from "./css-var";
import { dayClock, sinceBrief } from "./format";
import type { Replay } from "./model";
import type { ReplayControl } from "./use-replay";
import "./replay.css";

export interface ReplayBarProps {
  replay: Replay;
  control: ReplayControl;
  /** Fixed clock for tests and screenshots: decides "Today" and "Yesterday". */
  nowMs?: number;
  timeZone?: string;
}

const pos = (index: number, count: number): number => (count > 1 ? index / (count - 1) : 0);
const TICKS = 18;

function Glyph({ kind }: { kind: "play" | "pause" | "prev" | "next" }): ReactElement {
  const path = { play: "M5 3.5v9l7-4.5z", pause: "M5.5 3.5v9M10.5 3.5v9", prev: "M10 3.5L5.5 8l4.5 4.5", next: "M6 3.5L10.5 8 6 12.5" }[kind];
  return (
    <svg className="task-icon" viewBox="0 0 16 16" aria-hidden="true" data-glyph={kind}>
      <path d={path} />
    </svg>
  );
}

/** Keys the replay owns: only while focus is inside it, so the page keeps its own scrolling; never a modified key or a typed one. */
function useReplayKeys(root: React.RefObject<HTMLElement | null>, control: ReplayControl): void {
  const held = useRef(control);
  held.current = control;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (target === null || !root.current?.contains(target)) return;
      if (target?.closest("input, textarea, select, [contenteditable]") != null) return;
      const live = held.current;
      if (event.key === "ArrowRight") live.next();
      else if (event.key === "ArrowLeft") live.prev();
      else if (event.key === "Home") live.first();
      else if (event.key === "End") live.last();
      else if (event.key === " " && target?.closest("button") == null) live.toggle();
      else return;
      event.preventDefault();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [root]);
}

/**
 * The story line of a finished task as a scrubber. On long histories the track keeps spaced
 * marks for orientation, with every step still reachable by pointer and keyboard.
 */
export function ReplayBar({ replay, control, nowMs = Date.now(), timeZone }: ReplayBarProps): ReactElement {
  const { steps, bands } = replay;
  const count = steps.length;
  const step = steps[control.index];
  const root = useRef<HTMLElement>(null);
  const axis = useRef<HTMLDivElement>(null);
  const beats = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const stride = Math.ceil(count / TICKS);
  const [fit, setFit] = useState<Set<string> | null>(null);
  useReplayKeys(root, control);

  const fromX = (event: ReactPointerEvent<HTMLElement>): number => {
    const box = (axis.current ?? event.currentTarget).getBoundingClientRect();
    const ratio = box.width > 0 ? (event.clientX - box.left) / box.width : 0;
    return Math.min(Math.max(Math.round(ratio * (count - 1)), 0), count - 1);
  };
  const clock = dayClock(step.at, nowMs, timeZone);
  const elapsed = sinceBrief(replay.startAt, step.at);
  const stateLabel = control.index === 0 && replay.startAt === "" ? "Earlier history not loaded" : step.word;
  const lineText = step.line.map((part) => part.text).join("");
  const currentBeat = steps.reduce((found, item, index) => (item.beat !== undefined && index <= control.index ? index : found), 0);
  useLayoutEffect(() => {
    const row = beats.current;
    if (row === null) return;
    const measure = () => {
      const track = row.getBoundingClientRect().width;
      const places = [...row.querySelectorAll<HTMLElement>("[data-beat]")].map((node) => ({
        key: node.dataset.beat ?? "",
        at: Number(node.style.getPropertyValue("--at") || 0),
        width: node.scrollWidth,
        current: node.dataset.cur === "true",
      }));
      setFit(beatsThatFit(places, track));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    watch.observe(row);
    return () => watch.disconnect();
  }, [count, control.index, currentBeat]);

  return (
    <section ref={root} className="task-replay" aria-label="Task replay" data-playing={control.playing}>
      <div className="task-replay-top">
        <div className="task-replay-ctl">
          <button type="button" className="task-replay-play" aria-label={control.playing ? "Pause replay, Space" : "Play replay, Space"} onClick={control.toggle}>
            <Glyph kind={control.playing ? "pause" : "play"} />
          </button>
          <button type="button" className="task-replay-step" aria-label="Previous step, Left arrow" disabled={control.index === 0} onClick={control.prev}>
            <Glyph kind="prev" />
          </button>
          <button type="button" className="task-replay-step" aria-label="Next step, Right arrow" disabled={control.index === count - 1} onClick={control.next}>
            <Glyph kind="next" />
          </button>
        </div>
        <div className="task-replay-status" role="status">
          <div className="task-replay-word" data-tone={step.wordTone}>
            <i aria-hidden="true" />
            <span>{stateLabel}</span>
            <span className="task-mono task-replay-wordtime">{clock}</span>
          </div>
          <div className="task-replay-line">
            {step.line.map((part, index) => (part.sha === undefined ? part.text : <CommitId key={index} sha={part.sha} />))}
          </div>
        </div>
        <div className="task-replay-when">
          <span className="task-mono task-replay-clock">{clock}</span>
          {elapsed !== "" && <span className="task-mono">{elapsed}</span>}
        </div>
      </div>
      <div
        className="task-replay-scrub"
        role="slider"
        tabIndex={0}
        aria-label="Replay position"
        aria-valuemin={1}
        aria-valuemax={count}
        aria-valuenow={control.index + 1}
        aria-valuetext={`${clock}, ${stateLabel}. ${lineText}`}
        onPointerDown={(event) => {
          dragging.current = true;
          event.currentTarget.setPointerCapture?.(event.pointerId);
          event.currentTarget.focus({ preventScroll: true });
          control.goTo(fromX(event));
        }}
        onPointerMove={(event) => {
          if (!dragging.current) return;
          const target = fromX(event);
          if (target !== control.index) control.goTo(target);
        }}
        onPointerUp={() => {
          dragging.current = false;
        }}
        onPointerCancel={() => {
          dragging.current = false;
        }}
      >
        <div ref={axis} className="task-replay-axis">
          {bands.map((band) => (
            <Var key={band.round} className="task-replay-band" vars={{ "--from": pos(band.from, count), "--to": pos(band.to, count) }}>
              <span>
                <span className="task-replay-band-long">Round {band.round}</span>
                <span className="task-replay-band-short" aria-hidden="true">R{band.round}</span>
              </span>
            </Var>
          ))}
          <div className="task-replay-track" aria-hidden="true" />
          <Var className="task-replay-fill" aria-hidden="true" vars={{ "--at": pos(control.index, count) }} />
          {steps.map((item, index) => {
            const current = index === control.index;
            if (!current && index !== count - 1 && item.beat === undefined && index % stride !== 0) return null;
            return (
              <Var
                as="span"
                key={item.eventId}
                className="task-replay-tick"
                data-tick={index}
                data-tone={item.tone}
                data-on={index <= control.index}
                data-cur={current}
                aria-hidden="true"
                vars={{ "--at": pos(index, count) }}
              />
            );
          })}
        </div>
      </div>
      <div ref={beats} className="task-replay-beats" aria-hidden="true">
        {steps.map((item, index) =>
          item.beat === undefined ? null : (
            <Var
              as="span"
              key={item.beat}
              data-beat={item.beat}
              data-edge={index === 0 ? "first" : index === count - 1 ? "last" : undefined}
              data-on={index <= control.index}
              data-cur={index === currentBeat}
              data-fit={fit === null || fit.has(item.beat) ? "true" : "false"}
              vars={{ "--at": pos(index, count) }}
            >
              {BEAT_LABEL[item.beat]}
            </Var>
          ),
        )}
      </div>
      <div className="task-replay-hint">
        <span aria-hidden="true">
          <kbd>←</kbd>
          <kbd>→</kbd> step
        </span>
        <span aria-hidden="true">
          <kbd>Space</kbd> play
        </span>
        <span aria-hidden="true">
          <kbd>Home</kbd>
          <kbd>End</kbd> jump
        </span>
        {replay.omitted > 0 && <span>Showing the last {count} steps</span>}
        <span className="task-mono task-replay-of">
          Step {control.index + 1} of {count}
        </span>
      </div>
    </section>
  );
}
