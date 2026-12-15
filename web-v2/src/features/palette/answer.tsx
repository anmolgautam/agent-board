import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type ReactElement } from "react";
import { useClampEnd } from "../../components/clamp-end";
import { Button } from "../../components/ui/button";
import { useTaskDetail, type PendingItem } from "../../data";
import { useBody } from "../task/body";
import { useClipped } from "../task/clip";
import { paletteKeys } from "./shortcuts";

type Props = {
  item: PendingItem;
  answer: string;
  setAnswer: (text: string) => void;
  copy: (text: string) => Promise<boolean>;
  back: () => void;
};

export function PaletteAnswer({ item, answer, setAnswer, copy, back }: Props): ReactElement {
  const deciding = item.kind === "decision.ask";
  const renderBody = useBody();
  const detail = useTaskDetail(deciding ? item.thread_id : undefined);
  const decision = detail.data?.open_decisions.find(({ decision_id, event_id }) => decision_id === item.id && event_id === item.event_id);
  const options = [...new Set(decision?.options ?? [])];
  const [failed, setFailed] = useState(false);
  const [copying, setCopying] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [folds, setFolds] = useState(false);
  const promptId = useId();
  const group = useId();
  const form = useRef<HTMLFormElement>(null);
  const prompt = useRef<HTMLDivElement>(null);

  useEffect(() => { form.current?.focus(); }, []);
  useLayoutEffect(() => {
    const box = prompt.current;
    if (box === null || expanded) return;
    const measure = () => setFolds(box.scrollHeight > box.clientHeight + 1);
    measure();
    if (typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, [expanded, item.question]);
  useClipped(prompt, folds && !expanded, item.question);
  useClampEnd(prompt, folds && !expanded, item.question);

  const valid = answer.trim() !== "" && (!deciding || options.includes(answer));
  async function submit(event?: FormEvent): Promise<void> {
    event?.preventDefault();
    if (!valid || copying) return;
    setCopying(true);
    setFailed(!(await copy(`Answer ${item.id}: ${deciding ? answer : answer.trim()}`)));
    setCopying(false);
  }

  return (
    <form ref={form} tabIndex={-1} className="palette-answer" aria-label={`Relay ${item.id}`} onSubmit={(event) => void submit(event)}>
      <Button className="ghost palette-back" onClick={back}>Back to commands</Button>
      <div className="palette-question" id={promptId} ref={prompt} data-expanded={expanded}>
        {renderBody(item.question)}
      </div>
      {folds && (
        <Button className="ghost palette-expand" aria-controls={promptId} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : "Show full question"}
        </Button>
      )}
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
      <Button type="submit" variant="default" className="palette-copy" disabled={!valid || copying}>Copy answer</Button>
    </form>
  );
}
