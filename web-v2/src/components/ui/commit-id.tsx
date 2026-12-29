import { createContext, useContext, useRef, useState, type ReactElement } from "react";
import { NOT_SEEN, useCommitLink, type TaskCommit } from "../../data";
import { useTip } from "../../lib/use-tip";
import { Icon } from "../icon";
import { useCopy } from "../use-copy";

const WORDS: Readonly<Record<TaskCommit["kind"], string>> = {
  under_review: "Under review", reviewed: "Reviewed", merged: "Merged",
};
const NO_LINK = "No GitHub link found";
const UNSEEN = "This computer has not seen it on GitHub";
/** Room for the longest hint, to the right of an id: its largest width in styles.css. */
const TIP_PX = 240;

const Board = createContext<string | undefined>(undefined);
/** The board whose repository holds the commits inside, for every `CommitId` that does not name one. */
export const CommitBoard = Board.Provider;

/**
 * An id with no link: a button that copies the whole id, and says so only once that worked. `unseen`: the commit
 * is in the repository but not on GitHub, as far as this computer knows. With `take` it replaces a link that had the focus, and takes the focus over.
 */
function CopyCommit({ sha, unseen, take, onHold }: { sha: string; unseen: boolean; take: boolean; onHold: (held: boolean) => void }): ReactElement {
  const [state, copy] = useCopy(sha);
  const [near, setNear] = useState(false);
  const [end, setEnd] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const tip = useTip();
  const said = state === "copied" ? (unseen ? `Copied. ${UNSEEN}.` : "Copied") : state === "failed" ? "Could not copy" : "";
  // A list can hold hundreds of ids: the hint and the announcement exist only for the one in use.
  const come = (): void => {
    setNear(true);
    setEnd((box.current?.getBoundingClientRect().left ?? 0) + TIP_PX > window.innerWidth);
  };
  return (
    <span ref={box} className="commit-copy" {...tip} onPointerEnter={() => { tip.onPointerEnter(); come(); }}>
      <button
        type="button"
        className="commit-ref"
        autoFocus={take}
        aria-label={`Copy ${sha.length < 40 ? "" : "full "}commit id ${sha.slice(0, 7)}${unseen ? ", not on GitHub" : ""}`}
        aria-description={unseen ? UNSEEN : NO_LINK}
        onFocus={() => { come(); onHold(true); }}
        onBlur={() => onHold(false)}
        onClick={copy}
      >
        <code>{sha.slice(0, 7)}</code>
        <Icon name={state === "copied" ? "tick" : unseen ? "laptop" : "copy"} className="commit-mark" />
      </button>
      {near ? (
        <>
          <span className="name-tip" aria-hidden="true" data-end={end ? "" : undefined} data-said={said === "" ? undefined : ""}>{said || (unseen ? `${UNSEEN}. Click to copy.` : NO_LINK)}</span>
          <span className="sr-only" role="status">{said}</span>
        </>
      ) : null}
    </span>
  );
}

export interface CommitIdProps {
  sha: string;
  /** What the board knows about the commit, as a word after the id. */
  kind?: TaskCommit["kind"];
  board?: string;
  className?: string;
  /** There is room after the id: say there in words that the commit is not on GitHub. */
  words?: boolean;
}

/**
 * The one way to show a commit: its short id, which opens the commit on GitHub when the board knows that it is
 * there, and copies the whole id when not. A commit that only this computer has gets a mark of its own. Until the board has answered it is plain text of the same size.
 */
export function CommitId({ sha, kind, board, className = "", words = false }: CommitIdProps): ReactElement {
  const around = useContext(Board);
  const answer = useCommitLink(board ?? around, sha);
  // A link that comes in late must not take the button away from a reader who is on it.
  const [held, setHeld] = useState(false);
  const [onLink, setOnLink] = useState(false);
  const short = sha.slice(0, 7);
  return (
    <span className={`commit-id ${className}`}>
      {answer === undefined ? (
        <span className="commit-ref"><code>{short}</code><span className="commit-mark" aria-hidden="true" /></span>
      ) : typeof answer !== "string" || held ? (
        <CopyCommit sha={sha} unseen={answer === NOT_SEEN} take={onLink} onHold={(on) => { setHeld(on); setOnLink(false); }} />
      ) : (
        <a
          className="commit-ref"
          href={answer}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open commit ${short} on GitHub`}
          onFocus={() => setOnLink(true)}
          onBlur={() => setOnLink(false)}
        >
          <code>{short}</code>
          <span className="commit-mark" aria-hidden="true">↗</span>
        </a>
      )}
      {words && answer === NOT_SEEN ? <span className="commit-where" aria-hidden="true">not on GitHub</span> : null}
      {kind === undefined ? null : <span className="commit-kind">{WORDS[kind]}</span>}
    </span>
  );
}
