import type { ReactElement } from "react";
import type { TaskCommit } from "../../data";

const WORDS: Readonly<Record<TaskCommit["kind"], string>> = {
  under_review: "Under review", reviewed: "Reviewed", merged: "Merged",
};

/** A commit and what the board knows about it. A screen reader hears the full id once, not the short one. */
export function CommitId({ sha, kind }: TaskCommit): ReactElement {
  return (
    <span className="commit-id">
      <code aria-hidden="true">{sha.slice(0, 7)}</code>
      <span className="commit-kind" aria-hidden="true">{WORDS[kind]}</span>
      <span className="sr-only">{`${WORDS[kind]}: commit ${sha}`}</span>
    </span>
  );
}
