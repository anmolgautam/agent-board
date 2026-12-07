import type { ReactElement } from "react";

const STAGES = ["Brief", "Claim", "Q&A", "Review", "Findings", "Fix", "Verdict", "PR", "Merge"] as const;

export function StageChips(): ReactElement {
  return (
    <ol className="flex flex-wrap gap-1" aria-label="Task flow">
      {STAGES.map((stage) => (
        <li key={stage}>
          <span className={stage === "Merge" ? "rounded-[var(--radius-row)] border border-[var(--owner)] px-1.5 text-[var(--owner)]" : "rounded-[var(--radius-row)] border border-[var(--hair-2)] px-1.5 text-[var(--t2)]"}>
            {stage}
          </span>
        </li>
      ))}
    </ol>
  );
}
