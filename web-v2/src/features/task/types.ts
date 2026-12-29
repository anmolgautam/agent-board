import type { TaskDetail } from "./api-types";
import type { EventAttachment } from "../../data/types";

export type EventType =
  | "created"
  | "post"
  | "claim"
  | "ask"
  | "answer"
  | "review_request"
  | "review_verdict"
  | "fix_ready"
  | "withdraw"
  | "pr"
  | "merge"
  | "cancel"
  | "status";

export type Stage = "brief" | "claim" | "qa" | "review" | "findings" | "fix" | "verdict" | "pr" | "merge";

export const STAGES: readonly Stage[] = ["brief", "claim", "qa", "review", "findings", "fix", "verdict", "pr", "merge"];

export const STAGE_LABEL: Record<Stage, string> = {
  brief: "Brief",
  claim: "Claim",
  qa: "Q&A",
  review: "Review",
  findings: "Findings",
  fix: "Fix",
  verdict: "Verdict",
  pr: "PR",
  merge: "Merge",
};

export interface Counts {
  p0?: number;
  p1?: number;
  p2?: number;
}

/** One committed board event, shaped like the `/tasks/{id}/events` projection. Every string is data, rendered as text. */
export interface BoardEvent {
  id: string;
  type: EventType;
  at: string;
  author: string;
  text: string;
  attachments?: EventAttachment[];
  /** Structured names embedded in generated assignment text. */
  namedAgents?: (string | null)[];

  /** The event this one answers or replies to (the API's `cause_id`). */
  cause?: string;
  sha?: string;
  verdict?: "pass" | "findings";
  counts?: Counts;
  location?: string;
  tests?: { red?: number; green?: number; note?: string };
  /** Short label for a folded status line. */
  label?: string;
  /** A question or decision that needs the owner. */
  toOwner?: boolean;
  /** Why the task was cancelled, closed without a merge, or its review taken back. */
  reason?: string;
  /** Claim id, question id or brief file shown next to the milestone. */
  ref?: string;
}

/** Display metadata only. Title and people come from the fresh `TaskDetail`. */
export interface TaskSummary {
  id: string;
  title: string;
  /** Not in the API contract yet; the header omits it when unknown. */
  risk?: "high" | "normal" | "low";
  gate?: string;
}

/** A live activity signal from the board (a `board run` heartbeat or a renewed claim). Nothing else counts. */
export interface ActivitySignal {
  agent: string;
  taskId: string;
  kind: "run_heartbeat" | "claim_renew";
  at: string;
}

export interface TaskSnapshot {
  task: TaskSummary;
  /** The server's workflow state, shaped exactly like the contract. It alone decides what happens next. */
  detail: TaskDetail;
  events: BoardEvent[];
  signals: ActivitySignal[];
}
