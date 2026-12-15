import { useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from "react";
import { useClampEnd } from "../../components/clamp-end";
import { AgentName } from "../../components/ui/agent-name";
import type { OpenDecision } from "./api-types";
import { useClipped } from "./clip";
import { formatClock } from "./format";
import { ChevronDown, CircleTick, CopyIcon, Tick } from "./icons";

export interface DecisionVerdict {
  author: string;
  result: "pass" | "findings";
  commit: string;
  at: string;
}

export interface DecisionCardProps {
  /** The first open owner decision. */
  decision: OpenDecision;
  /** How many more owner decisions are open on this task. */
  more: number;
  /** The task's lead, who relays the answer. */
  lead: string | null;
  /** Who asked and when, when the ask event is loaded. */
  asked?: { author: string; at: string };
  /** The task's current review verdict, folded behind Details. */
  verdict?: DecisionVerdict;
  timeZone?: string;
  /** The question, rendered whole by the caller (Markdown). The card shows three lines of it. */
  body: ReactNode;
}

type CopyState = "idle" | "copied" | "failed";

/** Copies the answer prefix. The page is read-only: the owner finishes the answer and sends it to the lead. */
function useCopy(text: string): [CopyState, () => void] {
  const [state, setState] = useState<CopyState>("idle");
  useEffect(() => {
    if (state !== "copied") return;
    const timer = window.setTimeout(() => setState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [state]);
  const copy = () => {
    const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
    if (clipboard === undefined) {
      setState("failed");
      return;
    }
    clipboard.writeText(text).then(
      () => setState("copied"),
      () => setState("failed"),
    );
  };
  return [state, copy];
}

function Details({ decision, verdict, timeZone }: Pick<DecisionCardProps, "decision" | "verdict" | "timeZone">): ReactElement | null {
  if (verdict === undefined && decision.recommendation === "") return null;
  return (
    <details className="task-dec-details">
      <summary>
        <span>Details</span>
        <ChevronDown className="task-icon task-dec-chev" />
      </summary>
      <div className="task-dec-facts">
        {verdict !== undefined && (
          <p className="task-dec-fact">
            {verdict.result === "pass" ? <Tick className="task-icon task-pass" /> : <span className="task-dot task-dot-find" aria-hidden="true" />}
            <span>
              {verdict.result === "pass" ? "Review passed" : "Findings"} by {verdict.author} on <span className="task-mono">{verdict.commit.slice(0, 7)}</span>
            </span>
            <time className="task-mono" dateTime={verdict.at}>
              {formatClock(verdict.at, timeZone)}
            </time>
          </p>
        )}
        {decision.recommendation !== "" && (
          <p className="task-dec-fact">
            <CircleTick className="task-icon" />
            <span>
              Recommended: <b>{decision.recommendation}</b>
            </span>
          </p>
        )}
      </div>
    </details>
  );
}

/**
 * The only card on a task, shown when an owner decision is open. One generic card for every decision:
 * the question, who asked, and one button that copies `Answer D-n: ` for the owner to finish.
 */
export function DecisionCard({ decision, more, lead, asked, verdict, timeZone, body }: DecisionCardProps): ReactElement {
  const headingId = useId();
  const prefix = `Answer ${decision.decision_id}: `;
  const [copy, onCopy] = useCopy(prefix);
  const leadName = lead ?? "the lead";
  const question = useRef<HTMLDivElement>(null);
  useClipped(question, true, decision.question);
  useClampEnd(question, true, decision.question);
  return (
    <section className="task-decision" aria-labelledby={headingId}>
      <div className="task-dec-top">
        <h3 id={headingId} className="task-dec-title">
          Your decision
        </h3>
        <span className="task-mono task-dec-id">{decision.decision_id}</span>
      </div>
      <div className="task-dec-question">
        <div ref={question} className="task-dec-q">
          {body}
        </div>
      </div>
      <p className="task-dec-meta">
        {asked !== undefined && (
          <span>
            <AgentName name={asked.author} /> asked{" "}
            <time className="task-mono" dateTime={asked.at}>
              {formatClock(asked.at, timeZone)}
            </time>
          </span>
        )}
        {more > 0 && <span>{more === 1 ? "1 more open decision" : `${more} more open decisions`}</span>}
      </p>
      <Details decision={decision} verdict={verdict} timeZone={timeZone} />
      <div className="task-dec-next">
        <p role="status" className="task-dec-hint">
          {copy === "copied" ? (
            <>
              Copied <span className="task-mono">{prefix.trim()}</span>. Finish it and send it to {leadName}.
            </>
          ) : copy === "failed" ? (
            <>
              Copy failed. Type <span className="task-mono">{prefix.trim()}</span> and your answer to {leadName}.
            </>
          ) : (
            <>
              Copies <span className="task-mono">{prefix.trim()}</span> for you to finish.
            </>
          )}
        </p>
        <button type="button" className="task-dec-copy" onClick={onCopy}>
          {copy === "copied" ? <Tick className="task-icon" /> : <CopyIcon className="task-icon" />}
          <span>{copy === "copied" ? "Copied" : `Copy answer for ${leadName}`}</span>
        </button>
      </div>
    </section>
  );
}
