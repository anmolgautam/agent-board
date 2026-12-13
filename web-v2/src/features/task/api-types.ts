import type { components } from "../../api/schema";
import type { EventAttachment } from "../../data/types";

/**
 * The slice of the T81 contract (4ef660f web-v2/src/api/schema.d.ts) that the task screen reads.
 * Copied here so this folder stands alone until the generated file is in the base branch; swap for
 * `components["schemas"][...]` imports then. Keep names identical to the schema.
 */
export type TaskState = "ready" | "building" | "blocked_owner" | "in_review" | "fixing" | "stale" | "passed_review" | "done" | "cancelled";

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

export type VerdictEvent = Base & { type: "verdict"; payload: { commit: string; result: "findings" | "pass"; text: string } };

export interface OpenDecision {
  decision_id: string;
  event_id: string;
  options: string[];
  question: string;
  recommendation: string;
}

/** `components["schemas"]["TaskDetail"]`: the server's own workflow state for one task. */
export interface TaskDetail {
  board: string;
  brief: string;
  builder: string | null;
  /** How a done task closed. Optional here so older fixtures stay valid; `closed_unmerged` is a close without merge. */
  close_basis?: "merge_verified" | "lead_recorded" | "owner_signoff" | "closed_unmerged" | null;
  coordinator: string | null;
  current_verdict: VerdictEvent | null;
  id: string;
  latest_event_at: string | null;
  latest_event_id: string | null;
  next_to_act: string | null;
  open_decisions: OpenDecision[];
  open_findings: VerdictEvent[];
  review_request_id: string | null;
  reviewer: string | null;
  state: TaskState;
  title: string;
}
