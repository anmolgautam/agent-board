// T81 draft OpenAPI contract at 4ef660f. Replace these declarations with aliases to
// ../api/schema when the generated contract is available on the shared base.

import type { components } from "../api/schema";
import type { Count } from "../features/needs/types";

export type EventAttachment = components["schemas"]["EventAttachment"];
/** What one agent is doing now on a task, as the board serves it. */
export type LiveActivity = components["schemas"]["LiveActivity"];

export interface AssignmentPayload {
  builder: string | null;
  reviewer: string | null;
}

export interface BoardItem {
  id: string;
  label: string;
  lead: string | null;
  /** What waits for the owner there: the same number as in that project's lane. Null or left out: not known. */
  needs_you?: Count | null;
}

export interface CancellationPayload {
  reason: string;
}

export interface CommitPayload {
  commit: string;
}

export interface DecisionAnswerEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: DecisionAnswerPayload;
  task_id: string | null;
  type: "decision.answer";
}

export interface DecisionAnswerPayload {
  answer: string;
  decision_id: string;
}

export interface DecisionAskEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: DecisionAskPayload;
  task_id: string | null;
  type: "decision.ask";
}

export interface DecisionAskPayload {
  decision_id: string;
  options: Array<string>;
  question: string;
  recommendation: string;
}

export interface ErrorMessage {
  code: "invalid_input" | "invalid_cursor" | "invalid_host" | "unauthorized" | "not_allowed" | "not_found" | "method_not_allowed" | "not_acceptable" | "response_too_large" | "busy" | "unavailable" | "internal_error";
  message: string;
}

export interface ErrorResponse {
  error: ErrorMessage;
}

interface ActivityTaskContext {
  task_title?: string | null;
  task_state?: TaskState | null;
  task_group?: string | null;
  owner_next?: boolean | null;
}

export interface EventPage {
  items: Array<(TextEvent | ReviewRequestEvent | VerdictEvent | QuestionAskEvent | QuestionAnswerEvent | DecisionAskEvent | DecisionAnswerEvent | TaskAssignEvent | TaskCancelEvent | components["schemas"]["PullRequestOpenedEvent"] | TaskDoneEvent | components["schemas"]["ReviewPoolEvent"] | components["schemas"]["ReviewAcceptEvent"] | components["schemas"]["ReviewWithdrawEvent"] | components["schemas"]["TaskGrantEvent"] | components["schemas"]["TeamMemberEvent"] | components["schemas"]["NudgeEvent"] | components["schemas"]["ClaimEndEvent"] | components["schemas"]["TaskMoveEvent"] | components["schemas"]["DocReviewRequestEvent"] | SystemEvent) & ActivityTaskContext>;
  next_cursor: string | null;
}

export interface OpenDecision {
  decision_id: string;
  event_id: string;
  options: Array<string>;
  question: string;
  recommendation: string;
}

export interface Overview {
  activity: EventPage;
  board: string | null;
  bootstrap_cursor: string | null;
  counts: TaskCounts;
  generation: string;
  pending: PendingPage;
  snapshot_event_id: string | null;
  tasks: TaskPage;
}

export interface BoardPage {
  items: Array<BoardItem>;
  next_cursor: string | null;
}

export interface PendingPage {
  items: Array<PendingItem>;
  next_cursor: string | null;
}

export interface PresencePage {
  items: Array<PresenceItem>;
  next_cursor: string | null;
}

export interface PendingItem {
  asked_at: string;
  board: string;
  event_id: string;
  id: string;
  kind: "question.ask" | "decision.ask";
  question: string;
  thread_id: string;
}

export interface PresenceClaim {
  state: TaskState;
  task: string;
  title: string;
}

export interface PresenceCount {
  capped: boolean;
  count: number;
}

export interface NotListening {
  idle_seconds: number;
  oldest_at: string;
  oldest_event: string;
  oldest_task: string | null;
  reason: "action" | "inbox_backlog";
}

export type PresenceWake = components["schemas"]["PresenceWake"];

export interface PresenceItem {
  claims: Array<PresenceClaim>;
  claims_more: boolean;
  kind: "claude" | "codex" | "cursor" | "opencode" | "other";
  tool_name?: string | null;
  last_seen_at: string | null;
  name: string;
  not_listening?: NotListening | null;
  pickup: PresenceCount;
  reviews_more: boolean;
  reviews_owed: Array<PresenceReview>;
  roles: Array<"lead" | "coordinator" | "helper">;
  status: "active" | "waiting" | "quiet" | "ended" | "not seen";
  status_since: string | null;
  team: string | null;
  unread: PresenceCount;
  wake?: PresenceWake | null;
  wake_limit?: components["schemas"]["PresenceWakeLimit"] | null;
  /** The visible agent that started this helper. */
  helper_of?: string | null;
}

export interface PresenceReview {
  /** When this agent picked the request up. Null: it has only been sent. */
  picked_up_at?: string | null;
  request_event: string;
  task: string;
}

export type PublicPayload = Record<string, never>;

export interface QuestionAnswerEvent {
  attachments?: EventAttachment[];
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: QuestionAnswerPayload;
  task_id: string | null;
  type: "question.answer";
}

export interface QuestionAnswerPayload {
  answer: string;
  question_id: string;
}

export interface QuestionAskEvent {
  attachments?: EventAttachment[];
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: QuestionAskPayload;
  task_id: string | null;
  type: "question.ask";
}

export interface QuestionAskPayload {
  question: string;
  question_id: string;
}

export interface ReviewRequestEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: CommitPayload;
  task_id: string | null;
  type: "review.request";
}

export interface SessionStatus {
  authenticated: true;
  generation: string;
}

export interface SystemEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: PublicPayload;
  task_id: string | null;
  type: "claim" | "claim.reclaimed" | "coordinator.replaced" | "lead.replaced" | "pickup" | "takeover" | "task.parked" | "task.promoted" | "team.replaced" | "unknown" | "claim.released" | "task.own" | "doc.create" | "doc.update" | "doc.restore" | "doc.comment" | "doc.resolve" | "doc.review.verdict";
}

export interface TaskAssignEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: AssignmentPayload;
  task_id: string | null;
  type: "task.assign";
}

export interface TaskCancelEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: CancellationPayload;
  task_id: string | null;
  type: "task.cancel";
}

export interface TaskDetail {
  board: string;
  brief: string;
  builder: string | null;
  coordinator: string | null;
  current_verdict: VerdictEvent | null;
  id: string;
  latest_event_id: string | null;
  latest_event_at: string | null;
  next_to_act: string | null;
  open_decisions: Array<OpenDecision>;
  open_findings: Array<VerdictEvent>;
  review_request_id: string | null;
  reviewer: string | null;
  state: "ready" | "backlog" | "building" | "blocked_owner" | "in_review" | "fixing" | "stale" | "passed_review" | "done" | "cancelled";
  title: string;
  activity?: LiveActivity[];
}

export interface TaskDoneEvent {
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: TaskDonePayload;
  task_id: string | null;
  type: "task.done";
}

export interface TaskDonePayload {
  merged_commit: string;
}

export interface TaskPage {
  items: Array<TaskSummary>;
  next_cursor: string | null;
  group_counts?: Record<"all" | TaskCatalogGroup, number> | null;
}

export interface TaskSummary {
  board: string;
  builder: string | null;
  id: string;
  latest_event_id: string | null;
  latest_event_at: string | null;
  reviewer: string | null;
  state: "ready" | "backlog" | "building" | "blocked_owner" | "in_review" | "fixing" | "stale" | "passed_review" | "done" | "cancelled";
  title: string;
  task_group?: string | null;
  merged_commit?: string | null;
  owner_next?: boolean;
  /** While in review: when the reviewer picked the request up. Null: it has only been sent. */
  review_picked_up_at?: string | null;
  /** At most one entry for the builder and one for the reviewer; empty when nothing is live. */
  activity?: LiveActivity[];
  /** The one commit to show for the task. Only the task list serves it, and only for a task that has one. */
  commit?: TaskCommit | null;
}

export interface TaskCommit {
  sha: string;
  kind: "under_review" | "reviewed" | "merged";
}

/**
 * The web address of each commit in one question. `not_seen`: the commit is in the project's repository, and this
 * computer knows no branch on GitHub that holds it. One that could not be checked now is left out.
 */
export interface CommitLinkList {
  items: { commit: string; url: string | null; state?: "github" | "not_seen" | "no_link" }[];
}

export interface TextEvent {
  attachments?: EventAttachment[];
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: TextPayload;
  task_id: string | null;
  type: "task.create" | "post";
}

export interface TextPayload {
  text: string;
}

export interface VerdictEvent {
  attachments?: EventAttachment[];
  author: string | null;
  board: string;
  cause_id: string | null;
  created_at: string;
  id: string;
  payload: VerdictPayload;
  task_id: string | null;
  type: "verdict";
}

export interface VerdictPayload {
  commit: string;
  result: "findings" | "pass";
  text: string;
}

export type PublicEvent = EventPage["items"][number];
export type TaskState = TaskSummary["state"];
export type TaskCounts = Record<TaskState, PresenceCount>;

export interface PageQuery {
  before?: string;
  limit?: number;
}

export interface ScopeQuery extends PageQuery {
  board?: string;
}

export type TaskGroup = "needs_you" | "ready" | "in_motion" | "stuck" | "discussions" | "backlog" | "done" | "cancelled";
export type TaskSort = "updated" | "created" | "id";
export type TaskCatalogGroup = TaskGroup | "open" | "closed" | "open_discussions";

export type LaneKey = Exclude<TaskGroup, "backlog" | "done" | "cancelled"> | "merged_today";

/** Everything that waits for the owner, built once by the server. `items` is bounded; the counts are exact unless `capped`. */
export interface NeedsYou {
  count: number;
  /** The board stopped counting: `count` is a lower bound. */
  capped: boolean;
  decisions: { count: number; items: OwnerDecision[] };
  merges: { count: number; items: TaskSummary[] };
  wake_requests: { count: number; items: WakeRequest[] };
}

export interface OwnerDecision {
  asked_at: string;
  decision_id: string;
  question: string;
  task: TaskSummary;
}

export interface WakeRequest {
  agent: string;
  asked_at: string;
  /** What the owner runs on their computer to approve it. */
  command: string;
}

export interface LaneView {
  groups: Array<{ key: LaneKey; count: number; preview: TaskSummary[] }>;
  needs_you: NeedsYou;
}

export interface LaneQuery {
  board?: string;
  tz?: string;
}

export interface TasksQuery extends ScopeQuery {
  state?: TaskState;
  q?: string;
  group?: TaskCatalogGroup;
  sort?: TaskSort;
}

/** Both adapters expose the same read-only resource contract. */
export interface ReadAdapter {
  overview(board?: string, signal?: AbortSignal): Promise<Overview>;
  tasks(query?: TasksQuery, signal?: AbortSignal): Promise<TaskPage>;
  lane(query?: LaneQuery, signal?: AbortSignal): Promise<LaneView>;
  taskDetail(taskId: string, signal?: AbortSignal): Promise<TaskDetail>;
  thread(taskId: string, query?: PageQuery, signal?: AbortSignal): Promise<EventPage>;
  activity(query?: ScopeQuery, signal?: AbortSignal): Promise<EventPage>;
  presence(query?: ScopeQuery, signal?: AbortSignal): Promise<PresencePage>;
  pending(query?: ScopeQuery, signal?: AbortSignal): Promise<PendingPage>;
  boards(query?: PageQuery, signal?: AbortSignal): Promise<BoardPage>;
  commitLinks(board: string, commits: readonly string[], signal?: AbortSignal): Promise<CommitLinkList>;
  session(signal?: AbortSignal): Promise<SessionStatus>;
  bootstrap(signal?: AbortSignal): Promise<Overview>;
}
