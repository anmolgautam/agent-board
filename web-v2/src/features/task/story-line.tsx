import { CommitId } from "../../components/ui/commit-id";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { BEAT_LABEL, type BeatFact, type BeatNode, type LineTone, type PageBeats } from "./beats";
import { useMilestoneHref } from "./entries";

function Fact({ fact }: { fact: BeatFact }): ReactElement {
  return (
    <span className="task-beat-fact" data-mono={fact.mono === true}>
      {fact.short === undefined ? (
        fact.text
      ) : (
        <>
          <span className="task-fact-long">{fact.text}</span>
          <span className="task-fact-short" aria-hidden="true">
            {fact.short}
          </span>
        </>
      )}
    </span>
  );
}

function BeatView({ node, index, taskId, ripple }: { node: BeatNode; index: number; taskId: string; ripple: boolean }): ReactElement {
  const href = useMilestoneHref();
  const commit = node.fact?.commit;
  const inner = (
    <>
      <span className="task-beat-node" aria-hidden="true" />
      <span className="task-beat-label">{BEAT_LABEL[node.beat]}</span>
      {node.fact !== undefined && commit === undefined && <Fact fact={node.fact} />}
    </>
  );
  return (
    <li
      className="task-beat"
      data-pos={index}
      data-state={node.state}
      data-owner={node.fact?.owner === true}
      data-ripple={ripple}
      aria-current={node.state === "current" ? "step" : undefined}
    >
      {node.anchor !== undefined && node.state !== "upcoming" ? (
        <a className="task-beat-hit" href={href(taskId, node.anchor)}>
          {inner}
        </a>
      ) : (
        <span className="task-beat-hit">{inner}</span>
      )}
      {commit !== undefined && <span className="task-beat-fact"><CommitId sha={commit} /></span>}
    </li>
  );
}

/** True once the line completes while it is on screen; a task that loads merged does not ripple. */
function useRipple(tone: LineTone): boolean {
  const previous = useRef(tone);
  const [ripple, setRipple] = useState(false);
  useEffect(() => {
    if (previous.current !== tone && tone === "complete") setRipple(true);
    previous.current = tone;
  }, [tone]);
  return ripple;
}

/**
 * The task's signature: five beats on one thin line that fills to the last finished beat on load.
 * A dashed segment leads to the current beat. Reached beats link to their first milestone.
 */
export function StoryLine({ beats, taskId }: { beats: PageBeats; taskId: string }): ReactElement {
  const ripple = useRipple(beats.tone);
  const lastDone = beats.nodes.reduce((last, node, index) => (node.state === "done" ? index : last), -1);
  const current = beats.nodes.findIndex((node) => node.state === "current");
  return (
    <div className="task-line" data-tone={beats.tone} data-fill={Math.max(lastDone, 0)} data-pending={current > 0 ? current : undefined}>
      <span className="task-line-track" aria-hidden="true">
        <span className="task-line-fill" />
      </span>
      {current > 0 && <span className="task-line-pending" aria-hidden="true" />}
      <ol className="task-beats" aria-label="Story">
        {beats.nodes.map((node, index) => (
          <BeatView key={node.beat} node={node} index={index} taskId={taskId} ripple={ripple && index === beats.nodes.length - 1} />
        ))}
      </ol>
    </div>
  );
}
