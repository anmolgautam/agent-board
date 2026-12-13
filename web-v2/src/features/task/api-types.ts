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
  | "claim.lost"
  | "claim.reclaimed"
  | "coordinator.replaced"
  | "lead.replaced"
  | "pickup"
  | "pickup.nudge"
  | "state.stale"
  | "takeover"
  | "team.replaced"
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
  | components["schemas"]["TaskGrantEvent"]
  | components["schemas"]["TeamMemberEvent"]
  | (Base & { type: "task.done"; payload: { merged_commit: string | null; reason?: string } })
  | (Base & { type: SystemEventType; payload: Record<string, never> });

type ServedDetail = components["schemas"]["TaskDetail"];

/**
 * The task detail as the data layer reads it, plus the served facts the shared type does not name
 * yet. They are optional so a detail from an older fixture still reads: `owner_next` (an open owner
 * decision, the only source for the owner colour), `merged_commit`, `close_basis` and `task_group`.
 */
export type TaskDetail = DataTaskDetail &
  Partial<Pick<ServedDetail, "owner_next" | "merged_commit" | "close_basis" | "task_group">> & {
    /** The served review trail, read only through `reviewTrailFromApi`, which never trusts its shape. */
    review_trail?: unknown;
  };

export type ReviewOutcome = "pending" | "superseded" | "findings" | "pass" | "accepted";
export type LandingStatus = "exact" | "equivalent" | "unknown" | "not_recorded";

/** One review request and what came of it, as served on task detail. Ids are board event ids. */
export interface ReviewTrailRound {
  request_event_id: string;
  requested_commit: string;
  reviewer: string | null;
  outcome: ReviewOutcome;
  outcome_event_id: string | null;
  /** Plain text, at most 240 characters. */
  findings_excerpt: string | null;
  /** The request that submitted the fix for these findings. */
  fix_request_event_id: string | null;
  fix_commit: string | null;
}

/** What links the passed commit to the recorded merge. */
export interface ReviewTrailLanding {
  status: LandingStatus;
  pass_event_id: string | null;
  close_event_id: string | null;
  reviewed_commit: string | null;
  merged_commit: string | null;
}

/** The newest rounds (at most 12) in board order; `truncated` when older rounds exist. */
export interface ReviewTrail {
  rounds: ReviewTrailRound[];
  truncated: boolean;
  landing: ReviewTrailLanding;
}
