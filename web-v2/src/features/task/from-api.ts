import type { PublicEvent, TaskDetail } from "./api-types";
import type { BoardEvent, TaskSummary } from "./types";

const STATUS_LABEL: Record<string, string> = {
  "claim.lost": "claim lost",
  "claim.reclaimed": "claim reclaimed",
  "coordinator.replaced": "coordinator replaced",
  "lead.replaced": "lead replaced",
  "pickup": "pickup",
  "pickup.nudge": "pickup nudge",
  "review.accept": "review accepted",
  "review.pool": "reviewer pool",
  "state.stale": "went stale",
  "takeover": "takeover",
  "task.grant": "path granted",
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
      default:
        out.push({ ...base, type: "status", label: STATUS_LABEL[item.type] ?? "board event", text: STATUS_LABEL[item.type] ?? item.type });
    }
  }
  return out;
}
