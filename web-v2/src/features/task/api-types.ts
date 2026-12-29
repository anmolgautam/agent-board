import type { components } from "../../api/schema";
import type { EventAttachment, OpenDecision, TaskDetail as DataTaskDetail, TaskState, VerdictEvent } from "../../data/types";

export type { OpenDecision, TaskState, VerdictEvent };

interface Base {
  attachments?: EventAttachment[];
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  task_id: string | null;
}

export type SystemEventType =
  | "claim"
  | "claim.reclaimed"
  | "coordinator.replaced"
  | "lead.replaced"
  | "pickup"
  | "takeover"
  | "task.parked"
  | "task.promoted"
  | "team.replaced"
  | "claim.released"
  | "task.own"
  | "doc.create"
  | "doc.update"
  | "doc.restore"
  | "doc.comment"
  | "doc.resolve"
  | "doc.review.verdict"
  | "unknown";

/**
 * The public events the task screen reads. The shared data types narrow `task.done` to a merged
 * commit; the board also records a close without merge (`merged_commit: null`, with a reason), so
 * this union keeps that case. Every other member matches the generated schema.
 */
export type PublicEvent =
  | (Base & { type: "task.create" | "post"; payload: { text: string } })
  | (Base & { type: "review.request"; payload: { commit: string } })
  | VerdictEvent
  | (Base & { type: "question.ask"; payload: { question: string; question_id: string } })
  | (Base & { type: "question.answer"; payload: { answer: string; question_id: string } })
  | (Base & { type: "decision.ask"; payload: { decision_id: string; options: string[]; question: string; recommendation: string } })
  | (Base & { type: "decision.answer"; payload: { answer: string; decision_id: string } })
  | (Base & { type: "task.assign"; payload: { builder: string | null; reviewer: string | null } })
  | (Base & { type: "task.cancel"; payload: { reason: string } })
  | components["schemas"]["PullRequestOpenedEvent"]
  | components["schemas"]["ReviewPoolEvent"]
  | components["schemas"]["ReviewAcceptEvent"]
  | components["schemas"]["ReviewWithdrawEvent"]
  | components["schemas"]["TaskGrantEvent"]
  | components["schemas"]["TeamMemberEvent"]
  | components["schemas"]["NudgeEvent"]
  | components["schemas"]["ClaimEndEvent"]
  | components["schemas"]["TaskMoveEvent"]
  | components["schemas"]["DocReviewRequestEvent"]
  | (Base & { type: "task.done"; payload: { merged_commit: string | null; reason?: string } })
  | (Base & { type: SystemEventType; payload: Record<string, never> });

type ServedDetail = components["schemas"]["TaskDetail"];

/**
 * The task detail as the data layer reads it, plus the served facts the shared type does not name
 * yet. They are optional so a detail from an older fixture still reads: `owner_next` (an open owner
 * decision, the only source for the owner colour), `merged_commit`, `close_basis`, `task_group` and
 * `review_trail`.
 */
export type TaskDetail = DataTaskDetail &
  Partial<Pick<ServedDetail, "owner_next" | "merged_commit" | "close_basis" | "task_group" | "review_trail">>;

/** The served review trail (generated schema). The view reads it only through `reviewTrailFromApi`, which never trusts its shape. */
export type ReviewTrail = components["schemas"]["ReviewTrail"];
/** One review request and what came of it. Ids are board event ids; `findings_excerpt` is plain text, at most 240 characters. */
export type ReviewTrailRound = components["schemas"]["ReviewTrailRound"];
/** What links the passed commit to the recorded merge. */
export type ReviewTrailLanding = components["schemas"]["ReviewTrailLanding"];
export type ReviewOutcome = ReviewTrailRound["outcome"];
export type LandingStatus = ReviewTrailLanding["status"];
