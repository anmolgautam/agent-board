import type { ReviewTrail, TaskDetail } from "../api-types";
import type { BoardEvent } from "../types";

/** The pull request event as of the step: the newest one in the events shown. */
export function prAsOf(shown: readonly BoardEvent[]): BoardEvent | undefined {
  return [...shown].reverse().find((event) => event.type === "pr");
}

/** Who builds and who reviews, from the visible assignments, claims and rounds only. Unknown stays null. */
function peopleAsOf(shown: readonly BoardEvent[], request: BoardEvent | undefined, verdict: BoardEvent | undefined, trail: ReviewTrail | null): { builder: string | null; reviewer: string | null } {
  let builder: string | null = null;
  let reviewer: string | null = null;
  for (const event of shown) {
    if (event.type !== "claim") continue;
    if (event.namedAgents === undefined) {
      builder = event.author;
    } else {
      builder = event.namedAgents[0] ?? null;
      reviewer = event.namedAgents[1] ?? null;
    }
  }
  const round = request === undefined ? undefined : trail?.rounds.find((item) => item.request_event_id === request.id);
  reviewer = round?.reviewer ?? reviewer ?? (verdict !== undefined && request !== undefined && verdict.cause === request.id ? verdict.author : null);
  return { builder, reviewer };
}

/**
 * The task detail as of a step, for the rail: the review verdict, the people and the requested
 * review are those the shown events support, never the final ones. A verdict counts only for the
 * latest shown request, so a fresh request reads as requested.
 */
export function detailAsOf(detail: TaskDetail, shown: readonly BoardEvent[], trail: ReviewTrail | null = null): TaskDetail {
  const latest = [...shown].reverse().find((event) => event.type === "review_request" || event.type === "fix_ready");
  const request = shown.some((event) => event.type === "withdraw" && event.cause === latest?.id) ? undefined : latest;
  const verdict = [...shown].reverse().find((event) => event.type === "review_verdict" && request !== undefined && event.cause === request.id);
  const current = detail.current_verdict;
  const keep = verdict !== undefined && current !== null && current.id === verdict.id;
  return {
    ...detail,
    ...peopleAsOf(shown, request, verdict, trail),
    review_request_id: request?.id ?? null,
    current_verdict:
      verdict === undefined || verdict.sha === undefined || verdict.verdict === undefined
        ? null
        : keep
          ? current
          : {
              author: verdict.author,
              board: current?.board ?? detail.board,
              cause_id: verdict.cause ?? null,
              created_at: verdict.at,
              id: verdict.id,
              task_id: detail.id,
              type: "verdict",
              payload: { commit: verdict.sha, result: verdict.verdict, text: verdict.text },
            },
  };
}
