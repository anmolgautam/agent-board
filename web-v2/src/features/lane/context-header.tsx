import { paletteKeys } from "../palette/shortcuts";
import type { ReactElement, ReactNode } from "react";
import { Link } from "../../app/router";
import { Glyph } from "./glyphs";
import "./lane.css";

type Props = {
  /** Where the owner is: a view name, or a task's T-number (`mono`). */
  title: ReactNode;
  /** One muted fact beside it: a date, a count, what the view lists. */
  detail?: ReactNode;
  mono?: boolean;
  /** A pushed task screen on a phone: a back arrow to Workspace, and the title centred. */
  back?: boolean;
  /** Previous and next task in lane order. Both absent: no arrows. `null`: that end, so the arrow is disabled. */
  onPrev?: (() => void) | null;
  onNext?: (() => void) | null;
  /** Phone-only controls on the right (search). */
  actions?: ReactNode;
  /** Centre the title on a phone (Activity, All tasks), as a pushed task screen does. */
  centred?: boolean;
  /** Align with the shared desktop reading column on the two list views. */
  feedList?: boolean;
};

/** The 52 px edge above the content: one line saying where you are. Shares its height with the lane head. */
export function ContextHeader({ title, detail, mono = false, back = false, onPrev, onNext, actions, centred = back, feedList = false }: Props): ReactElement {
  const arrows = onPrev !== undefined || onNext !== undefined;
  return (
    <header className="ab-ctx" data-centred={centred ? "" : undefined} data-feed-list={feedList ? "" : undefined}>
      {back ? (
        <Link to={{ view: "workspace" }} className="ab-back ln-iconbtn" aria-label="Back to Workspace">
          <Glyph name="back" />
        </Link>
      ) : null}
      <div className="ab-where">
        <b className={mono ? "ab-id" : undefined}>{title}</b>
        {detail ? <span className="ab-detail">{detail}</span> : null}
      </div>
      <div className="ab-ctx-right">
        {arrows ? (
          <span className="ab-desk ab-arrows">
            <button type="button" className="ln-iconbtn" aria-label="Previous task" disabled={!onPrev} onClick={onPrev ?? undefined}>
              <Glyph name="up" />
            </button>
            <button type="button" className="ln-iconbtn" aria-label="Next task" disabled={!onNext} onClick={onNext ?? undefined}>
              <Glyph name="down" />
            </button>
          </span>
        ) : null}
        <span className="ab-hint" aria-hidden="true">
          <kbd className="ln-kbd">{paletteKeys.toggle.label}</kbd> for more
        </span>
        {actions ? <span className="ab-phone">{actions}</span> : null}
      </div>
    </header>
  );
}
