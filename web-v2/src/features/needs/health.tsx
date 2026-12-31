import type { ReactElement } from "react";
import { useStoppedAt } from "../../components/stopped-at";
import type { NeedsYou, PresenceCount } from "../../data";
import { Glyph } from "../lane/glyphs";

/** Another project, how much waits for the owner there, and where. */
export type OtherBoard = { id: string; label: string; needs_you: PresenceCount; href: string };

const NAMED = 2;

function Elsewhere({ board: { label, needs_you: { count, capped }, href } }: { board: OtherBoard }): ReactElement {
  return <a href={href} className="dashboard-link">{capped ? "at least " : ""}{count} {count === 1 ? "needs" : "need"} you in {label}</a>;
}

/**
 * Does everything work? One line, for the project on the screen only, and then which others need the owner.
 * `name` is left out when there is only one project. What the board could not count is never called well.
 */
export function Health({ needs, name, board, others }: { needs?: NeedsYou; name?: string; board: string; others: readonly OtherBoard[] }): ReactElement {
  const stopped = useStoppedAt() !== null;
  if (stopped) return <span>{board}</span>;
  const here = name === undefined ? "" : ` in ${name}`;
  const waiting = others.filter(({ needs_you }) => needs_you.count > 0);
  const { count = 0, capped = true } = needs?.problems ?? {};
  return (
    <>
      {count > 0 ? (
        <span className="dashboard-health text-t1">
          <Glyph name="stuck" className="ln-ico ln-stuck" />
          <span><strong className="font-medium">{capped ? "At least " : ""}{count} {count === 1 ? "problem" : "problems"}</strong>{here}</span>
        </span>
      ) : capped || needs?.capped ? <span>{board}</span> : (
        <span className="dashboard-health"><Glyph name="clear" />All is well{here}</span>
      )}
      {waiting.slice(0, NAMED).map((other) => <span key={other.id} className="dashboard-other"><Elsewhere board={other} /></span>)}
      {waiting.length > NAMED ? <span className="dashboard-other">and in {waiting.length - NAMED} more</span> : null}
    </>
  );
}
