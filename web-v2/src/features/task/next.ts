import { markdownLabel } from "../../components/markdown";
import { ellipsize } from "../../lib/utils";
import type { TaskDetail } from "./api-types";
import { isCloseWithoutMerge } from "./story-model";
import type { BoardEvent, Stage } from "./types";

/** The board's actor name for the owner (`agent_board.store._OWNER`). */
export const OWNER = "owner";

export interface Next {
  lead: string;
  detail: string;
  /** The owner acts now: an owner decision is open. Nothing else makes the owner next. */
  needsOwner: boolean;
}

/** Display facts read from the loaded history by id. They never decide what is next. */
export interface HistoryFacts {
  /** The commit of the server's current review request, when that request is loaded. */
  commit?: string;
  /** Why a cancelled task was cancelled, when the cancellation is loaded. */
  cancelReason?: string;
  /** The close reason (possibly empty) when a loaded merge entry is a close without merge. */
  closedWithoutMerge?: string;
  /** True when a loaded merge entry carries a SHA. */
  merged?: boolean;
}

function clamp(text: string, max = 260): string {
  return text.length <= max ? text : ellipsize(text.slice(0, max - 1));
}

function shortSha(commit: string): string {
  return commit.slice(0, 7);
}

export function historyFacts(detail: TaskDetail, events: readonly BoardEvent[]): HistoryFacts {
  const id = detail.review_request_id;
  const commit = id === null ? undefined : events.find((event) => event.id === id)?.sha;
  const cancel = detail.state === "cancelled" ? [...events].reverse().find((event) => event.type === "cancel") : undefined;
  const closed = detail.state === "done" ? events.find(isCloseWithoutMerge) : undefined;
  const merged = detail.state === "done" && events.some((event) => event.type === "merge" && !isCloseWithoutMerge(event));
  return { commit, cancelReason: cancel?.reason, closedWithoutMerge: closed?.reason, merged };
}

/**
 * The workflow step the server says is open, for the header's current chip. None once the task
 * is finished. History marks the other chips done; it never picks the current one.
 */
export function currentStage(detail: TaskDetail): Stage | null {
  switch (detail.state) {
    case "ready":
    case "stale":
      return "claim";
    case "building":
      return "review";
    case "blocked_owner":
      return "qa";
    case "in_review":
      return "verdict";
    case "fixing":
      return "fix";
    case "passed_review":
      return "pr";
    case "backlog":
    case "done":
    case "cancelled":
      return null;
  }
}

/**
 * The owner is next: the server's `owner_next` (an open owner decision on an open task) decides.
 * A detail that does not carry the flag falls back to the same rule over its open decisions.
 */
export function ownerNext(detail: TaskDetail): boolean {
  if (detail.state === "backlog") return false;
  if (detail.owner_next !== undefined) return detail.owner_next;
  return detail.state !== "done" && detail.state !== "cancelled" && detail.open_decisions.length > 0;
}

function ownerDecision(detail: TaskDetail): Next | null {
  const [first, ...rest] = detail.open_decisions;
  if (first === undefined || !ownerNext(detail)) return null;
  const more = rest.length === 0 ? "" : ` and ${rest.length} more`;
  const recommended = first.recommendation === "" ? "" : ` Recommended: ${markdownLabel(first.recommendation)}`;
  return { lead: `Next: your answer to ${first.decision_id}${more}.`, detail: clamp(`${markdownLabel(first.question)}${recommended}`), needsOwner: true };
}

function stateStep(detail: TaskDetail, facts: HistoryFacts): { lead: string; detail?: string } {
  const actor = detail.next_to_act;
  const verdict = detail.current_verdict;
  switch (detail.state) {
    case "backlog":
      return { lead: "In Backlog. The lead can move it to Ready." };
    case "ready":
      return { lead: actor === null ? "Next: a builder is assigned." : `Next: ${actor} claims it and starts building.` };
    case "building":
      return { lead: `Next: ${actor ?? "the builder"} builds it and sends it to review.` };
    case "blocked_owner":
      return { lead: `Next: an owner decision, relayed by ${actor ?? "the lead"}.` };
    case "in_review":
      return { lead: `Next: ${actor ?? "the reviewer"} reviews ${facts.commit ?? "the requested commit"}.` };
    case "fixing":
      return { lead: `Next: ${actor ?? "the builder"} fixes the findings on ${verdict?.payload.commit ?? facts.commit ?? "the last review"}.`, detail: verdict?.payload.text };
    case "stale":
      return { lead: `Next: a replacement builder takes over; ${detail.coordinator ?? "the lead"} can arrange it.` };
    case "passed_review": {
      const commit = verdict?.payload.commit ?? facts.commit;
      const result = commit === undefined ? "Review passed." : `Review passed at ${shortSha(commit)}.`;
      // A passed review alone is not the owner's turn: it hands off to the lead, who gates the merge.
      const lead = actor === null || actor === OWNER ? (detail.coordinator ?? "the lead") : actor;
      return { lead: `${result} Ready to merge · ${lead}`, detail: verdict?.payload.text };
    }
    case "done":
      if (facts.closedWithoutMerge !== undefined) return { lead: "Closed without merge.", detail: facts.closedWithoutMerge };
      // Merged says nothing here: the complete story line says it, as in the mock.
      return { lead: facts.merged === true ? "" : "Done." };
    case "cancelled":
      return { lead: "Cancelled: nothing left to do.", detail: facts.cancelReason };
  }
}

/**
 * What happens next, from the server's task detail alone: its state, `next_to_act`, open decisions
 * and current verdict. `facts` only fills in display text (the requested commit, a cancellation
 * reason); events never decide the step. Finished tasks come first and ask nobody for anything; an
 * open owner decision comes before any other step. The owner is asked only when a decision of theirs
 * is open: never because the server names them next or a review passed.
 */
export function deriveNext(detail: TaskDetail, facts: HistoryFacts = {}): Next {
  const finished = detail.state === "done" || detail.state === "cancelled";
  const decision = finished ? null : ownerDecision(detail);
  if (decision !== null) return decision;
  const step = stateStep(detail, facts);
  return { lead: step.lead, detail: clamp(step.detail ?? ""), needsOwner: false };
}
