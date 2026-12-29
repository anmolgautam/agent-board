import type { ReactElement, ReactNode } from "react";
import { useCopy } from "../../components/use-copy";
import type { Fix } from "../../data";

/** What to paste or run, exactly as the board wrote it, with a copy button. */
function ToCopy({ text, name }: { text: string; name: string }): ReactElement {
  const [state, copy] = useCopy(text);
  return (
    <div className="dashboard-command">
      <code>{text}</code>
      <button type="button" className="dashboard-copy" aria-label={`Copy the ${name}`} onClick={copy}>Copy</button>
      <span role="status" className="dashboard-muted">
        {state === "copied" ? "Copied" : state === "failed" ? "Could not copy. Select the text." : ""}
      </span>
    </div>
  );
}

/** What has happened (`children`), and what the owner does about it. Every instruction is the board's own text. */
export function FixSteps({ fix, agent, children }: { fix: Fix; agent: string; children: ReactNode }): ReactElement {
  return (
    <>
      <p>{children} {fix.say}</p>
      {fix.text === null ? null : <ToCopy text={fix.text} name={`${fix.kind === "run" ? "command" : "words"} for ${agent}`} />}
      {fix.then === null ? null : <p className="dashboard-muted">{fix.then}</p>}
    </>
  );
}
