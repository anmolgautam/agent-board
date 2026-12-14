import { useEffect, useId, useRef, useState, type FormEvent, type ReactElement } from "react";
import { useTaskDetail, type PendingItem } from "../../data";
import { paletteKeys } from "./shortcuts";

type Props = {
  item: PendingItem;
  copy: (text: string) => Promise<boolean>;
  back: () => void;
};

export function PaletteAnswer({ item, copy, back }: Props): ReactElement {
  const deciding = item.kind === "decision.ask";
  const detail = useTaskDetail(deciding ? item.thread_id : undefined);
  const decision = detail.data?.open_decisions.find(({ decision_id, event_id }) => decision_id === item.id && event_id === item.event_id);
  const options = [...new Set(decision?.options ?? [])];
  const [answer, setAnswer] = useState("");
  const [failed, setFailed] = useState(false);
  const [copying, setCopying] = useState(false);
  const title = useId();
  const group = useId();
  const first = useRef<HTMLHeadingElement>(null);

  useEffect(() => { first.current?.focus(); }, []);

  const valid = answer.trim() !== "" && (!deciding || options.includes(answer));
  async function submit(event?: FormEvent): Promise<void> {
    event?.preventDefault();
    if (!valid || copying) return;
    setCopying(true);
    setFailed(!(await copy(deciding ? answer : answer.trim())));
    setCopying(false);
  }

  return (
    <form className="palette-answer" aria-labelledby={title} onSubmit={(event) => void submit(event)}>
      <button type="button" className="palette-back" onClick={back}>Back to commands</button>
      <h3 ref={first} tabIndex={-1} id={title}>{item.question}</h3>
      <p>Copy an answer to relay to the coordinator.</p>
      {deciding ? (
        options.length > 0 ? (
          <fieldset>
            <legend>Choose an option</legend>
            {options.map((option) => (
              <label key={option} className="palette-option">
                <input type="radio" name={group} value={option} checked={answer === option} onChange={() => setAnswer(option)} />
                {option}
              </label>
            ))}
          </fieldset>
        ) : <p role="status">{detail.status === "loading" ? "Loading options…" : "Options are unavailable."}</p>
      ) : (
        <label className="palette-reply">
          Reply
          <textarea
            value={answer}
            rows={3}
            maxLength={4096}
            onChange={(event) => setAnswer(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== paletteKeys.run.key || event.shiftKey || event.nativeEvent.isComposing) return;
              event.preventDefault();
              void submit();
            }}
          />
        </label>
      )}
      {failed && <p role="alert">Could not copy. Your answer is still here.</p>}
      <button type="submit" className="palette-copy" disabled={!valid || copying}>Copy answer</button>
    </form>
  );
}
