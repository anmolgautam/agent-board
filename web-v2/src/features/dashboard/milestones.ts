// The words for "Recent milestones". Which events are milestones is the board's choice; a test compares both.
import type { EventPage } from "../../data";

type BoardEvent = EventPage["items"][number];

const WORDS: Readonly<Record<string, string | ((event: BoardEvent) => string)>> = {
  "task.create": "Task opened",
  "review.request": "Review requested",
  verdict: (event) => (event.type === "verdict" && event.payload.result === "pass" ? "Review passed" : "Review findings"),
  // A close without a merge carries a null `merged_commit`.
  "task.done": (event) => (event.type === "task.done" && event.payload.merged_commit === null ? "Closed without merge" : "Merged"),
  "task.cancel": "Cancelled",
  "decision.answer": "Owner decision",
};

export const MILESTONES: readonly string[] = Object.keys(WORDS);

/** What happened, in the owner's words; null for an event that is no milestone. */
export function milestoneOf(event: BoardEvent): string | null {
  const word = Object.hasOwn(WORDS, event.type) ? WORDS[event.type] : undefined;
  return word === undefined ? null : typeof word === "string" ? word : word(event);
}
