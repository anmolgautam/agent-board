import type { ReactElement } from "react";
import type { TaskState } from "./api-types";
import { BEATS, rowProgress } from "./beats";
import "./story-glyph.css";

export interface StoryGlyphProps {
  /** The task's state. The glyph maps it to a beat; summaries expose no history, so none is read. */
  state: TaskState;
  /** An owner decision is open: the current mark takes the owner colour. */
  ownerNext?: boolean;
  /** Without a label the glyph is decoration (the row's text says the state); with one it is an image. */
  label?: string;
  className?: string;
}

/** The five-dot story line for list rows: Brief, Claim, Build, Review, Merge. */
export function StoryGlyph({ state, ownerNext = false, label, className }: StoryGlyphProps): ReactElement {
  const progress = rowProgress(state, ownerNext);
  const named = label === undefined ? { "aria-hidden": true } : { role: "img", "aria-label": label };
  return (
    <span className={className === undefined ? "story-glyph" : `story-glyph ${className}`} data-tone={progress.tone} {...named}>
      {BEATS.map((beat, index) => (
        <i key={beat} data-state={progress.beats[index]} />
      ))}
    </span>
  );
}
