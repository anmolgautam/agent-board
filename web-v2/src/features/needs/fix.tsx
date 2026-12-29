import type { ReactElement, ReactNode } from "react";
import { useCopy } from "../../components/use-copy";
import type { Fix } from "../../data";

/** What to paste or run, exactly as the board wrote it, with a copy button that says what it copies and for whom. */
function ToCopy({ text, name }: { text: string; name: string }): ReactElement {
  const [state, copy] = useCopy(text);
  return (
    <div className="dashboard-command">
      <code>{text}</code>
      <button type="button" className="dashboard-copy" aria-label={`Copy the ${name}`} onClick={copy}>{state === "copied" ? "Copied" : "Copy"}</button>
      <span role="status" className={state === "failed" ? "dashboard-muted" : "sr-only"}>
        {state === "copied" ? "Copied" : state === "failed" ? "Could not copy. Select the text." : ""}
      </span>
    </div>
  );
}

/** What the owner does for this agent, and below it why (`children`). Every instruction is the board's own text. */
export function FixSteps({ fix, agent, children }: { fix: Fix; agent: string; children: ReactNode }): ReactElement {
  return (
    <>
      <div className="dashboard-say">
        <p><strong className="font-medium">{agent}</strong> · {fix.say}</p>
        <p className="dashboard-muted dashboard-why">{children}</p>
      </div>
      {fix.text === null ? null : <ToCopy text={fix.text} name={`${fix.kind === "run" ? "command" : "text"} for ${agent}`} />}
      {fix.then === null ? null : <p className="dashboard-then">{fix.then}</p>}
    </>
  );
}
