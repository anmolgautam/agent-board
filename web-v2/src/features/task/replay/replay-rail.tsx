import { CommitId } from "../../../components/ui/commit-id";
import type { ReactElement } from "react";
import type { Step } from "./model";

/**
 * "At this point": the counters as of the step on screen. Only what the board records: no commit
 * counts between reviews and no check results.
 */
export function ReplayRail({ step, totalRounds }: { step: Step; totalRounds: number }): ReactElement {
  const dim = (value: string | null, fallback: string) => (value === null ? { text: fallback, dim: true } : { text: <CommitId sha={value} />, dim: false });
  const rows = [
    ["Head", dim(step.head, "none")],
    ["Review rounds", { text: String(step.round), dim: false }],
    ["Findings fixed", step.found === 0 ? { text: "none yet", dim: true } : { text: `${step.fixed} of ${step.found}`, dim: false }],
    ["On main", dim(step.main, "not yet")],
  ] as const;
  return (
    <section className="task-prop task-replay-rail" aria-label="At this point">
      <h4>At this point</h4>
      <dl className="task-replay-counts">
        {rows.map(([label, value]) => (
          <div key={label} data-dim={value.dim}>
            <dt>{label}</dt>
            <dd className="task-mono">{value.text}</dd>
          </div>
        ))}
      </dl>
      <div className="task-replay-rounds" data-testid="rounds" aria-hidden="true">
        {Array.from({ length: Math.max(totalRounds, step.outcomes.length) }, (_, index) => (
          <i key={index} data-outcome={step.outcomes[index]} />
        ))}
      </div>
    </section>
  );
}
