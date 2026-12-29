import { markdownLabel } from "../../components/markdown";
import type { LandingStatus, PublicEvent, ReviewOutcome, ReviewTrail, ReviewTrailLanding, ReviewTrailRound, TaskDetail } from "./api-types";
import type { BoardEvent, TaskSummary } from "./types";

const STATUS_LABEL: Record<string, string> = {
  "claim.lost": "claim lost",
  "claim.reclaimed": "claim reclaimed",
  "claim.released": "claim given back",
  "coordinator.replaced": "coordinator replaced",
  "lead.replaced": "lead replaced",
  "pickup": "pickup",
  "pickup.nudge": "pickup nudge",
  "review.accept": "review accepted",
  "review.pool": "reviewer pool",
  "state.stale": "went stale",
  "takeover": "takeover",
  "task.grant": "path granted",
  "task.move": "handed over",
  "task.own": "file added",
  "task.parked": "moved to Backlog",
  "task.promoted": "moved to Ready",
  "team.member": "team change",
  "team.replaced": "team replaced",
  "unknown": "board event",
};

export function summaryFromDetail(detail: TaskDetail): TaskSummary {
  return { id: detail.id, title: detail.title };
}

/**
 * Maps the public event projection onto the story's event shape. Every review request stays a
 * review request with its `cause_id`; the story finds fix rounds from that cause chain.
 */
export function eventsFromApi(items: PublicEvent[]): BoardEvent[] {
  const askByQuestion = new Map<string, string>();
  const out: BoardEvent[] = [];
  for (const item of items) {
    const base = {
      id: item.id, at: item.created_at, author: item.author ?? "board", cause: item.cause_id ?? undefined,
      ...(item.attachments?.length ? { attachments: item.attachments } : {}),
    };
    switch (item.type) {
      case "task.create":
        out.push({ ...base, type: "created", text: item.payload.text });
        break;
      case "post":
        out.push({ ...base, type: "post", text: item.payload.text });
        break;
      case "review.request":
        out.push({ ...base, type: "review_request", sha: item.payload.commit, text: "Sent for review." });
        break;
      case "verdict":
        out.push({ ...base, type: "review_verdict", verdict: item.payload.result, sha: item.payload.commit, text: item.payload.text });
        break;
      case "question.ask":
      case "decision.ask": {
        const isDecision = item.type === "decision.ask";
        const ref = isDecision ? item.payload.decision_id : item.payload.question_id;
        askByQuestion.set(ref, item.id);
        const extra = isDecision && item.payload.recommendation !== "" ? ` Recommended: ${item.payload.recommendation}` : "";
        out.push({ ...base, type: "ask", ref, toOwner: isDecision, text: `${item.payload.question}${extra}` });
        break;
      }
      case "question.answer":
      case "decision.answer": {
        const ref = item.type === "decision.answer" ? item.payload.decision_id : item.payload.question_id;
        out.push({ ...base, type: "answer", cause: base.cause ?? askByQuestion.get(ref), text: item.payload.answer });
        break;
      }
      case "task.assign":
        out.push({ ...base, type: "claim", namedAgents: [item.payload.builder, item.payload.reviewer], text: `Assigned: builder ${item.payload.builder ?? "none"}, reviewer ${item.payload.reviewer ?? "none"}.` });
        break;
      case "task.cancel":
        out.push({ ...base, type: "cancel", reason: item.payload.reason, text: `Cancelled: ${item.payload.reason}` });
        break;
      case "review.withdraw":
        out.push({ ...base, type: "withdraw", sha: item.payload.commit, reason: item.payload.reason, text: "Took the review back." });
        break;
      case "pr.opened":
        out.push({ ...base, type: "pr", sha: item.payload.head, text: item.payload.url });
        break;
      case "task.done":
        if (item.payload.merged_commit === null) {
          const reason = item.payload.reason;
          out.push({ ...base, type: "merge", reason: reason ?? "", text: reason ? `Closed without merge: ${reason}` : "Closed without merge" });
        } else {
          out.push({ ...base, type: "merge", sha: item.payload.merged_commit, text: "Merged." });
        }
        break;
      case "claim":
        out.push({ ...base, type: "claim", text: "Claimed the task." });
        break;
      case "pickup.nudge": {
        const target = item.payload.target;
        const label = target === null ? "still waits for someone to pick it up" : "was reminded to pick it up";
        out.push({ ...base, author: target ?? base.author, type: "status", label, text: label });
        break;
      }
      default:
        out.push({ ...base, type: "status", label: STATUS_LABEL[item.type] ?? "board event", text: STATUS_LABEL[item.type] ?? item.type });
    }
  }
  return out;
}

const MAX_ROUNDS = 12;
const MAX_EXCERPT = 240;
const OUTCOMES: ReadonlySet<string> = new Set<ReviewOutcome>(["pending", "superseded", "findings", "pass", "accepted"]);
const LANDINGS: ReadonlySet<string> = new Set<LandingStatus>(["exact", "equivalent", "unknown", "not_recorded"]);

const isOutcome = (value: unknown): value is ReviewOutcome => typeof value === "string" && OUTCOMES.has(value);
const isLanding = (value: unknown): value is LandingStatus => typeof value === "string" && LANDINGS.has(value);

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

/** A non-empty string, else null. */
function text(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

/** A findings excerpt as readable words. One of full length was cut on the board, perhaps inside a mark. */
export const excerptLabel = (excerpt: string): string => markdownLabel(excerpt, { cut: [...excerpt].length >= MAX_EXCERPT });

/** At most 240 code points, so a clipped excerpt never ends in half an emoji. */
function clip(excerpt: string | null): string | null {
  return excerpt === null ? null : [...excerpt].slice(0, MAX_EXCERPT).join("");
}

function roundFromApi(value: unknown): ReviewTrailRound | null {
  const raw = record(value);
  const request = text(raw?.request_event_id);
  const commit = text(raw?.requested_commit);
  if (raw === null || request === null || commit === null) return null;
  return {
    request_event_id: request,
    requested_commit: commit,
    reviewer: text(raw.reviewer),
    outcome: isOutcome(raw.outcome) ? raw.outcome : "pending",
    outcome_event_id: text(raw.outcome_event_id),
    findings_excerpt: clip(text(raw.findings_excerpt)),
    fix_request_event_id: text(raw.fix_request_event_id),
    fix_commit: text(raw.fix_commit),
  };
}

function landingFromApi(value: unknown): ReviewTrailLanding {
  const raw = record(value);
  return {
    status: isLanding(raw?.status) ? raw.status : "unknown",
    pass_event_id: text(raw?.pass_event_id),
    close_event_id: text(raw?.close_event_id),
    reviewed_commit: text(raw?.reviewed_commit),
    merged_commit: text(raw?.merged_commit),
  };
}

/**
 * Reads the served `review_trail` defensively. No object or no rounds array is no trail; a round
 * without a request id or commit is dropped; an unknown outcome reads as pending and an unknown
 * landing as unknown. At most the newest 12 rounds are kept, and dropping any marks the trail truncated.
 */
export function reviewTrailFromApi(value: unknown): ReviewTrail | null {
  const raw = record(value);
  if (raw === null || !Array.isArray(raw.rounds)) return null;
  const rounds = raw.rounds.map(roundFromApi).filter((round): round is ReviewTrailRound => round !== null);
  return {
    rounds: rounds.slice(-MAX_ROUNDS),
    truncated: raw.truncated === true || rounds.length > MAX_ROUNDS,
    landing: landingFromApi(raw.landing),
  };
}
