import type { TaskDetail } from "../api-types";
import type { BoardEvent } from "../types";

/** The pull request event as of the step: the newest one in the events shown. */
export function prAsOf(shown: readonly BoardEvent[]): BoardEvent | undefined {
  return [...shown].reverse().find((event) => event.type === "pr");
}

/**
 * The task detail as of a step, for the rail: the review verdict, the people and the requested
 * review are those the shown events support, never the final ones. The builder shows once a claim
 * is shown, the reviewer once a review is requested.
 */
export function detailAsOf(detail: TaskDetail, shown: readonly BoardEvent[]): TaskDetail {
  const verdict = [...shown].reverse().find((event) => event.type === "review_verdict");
  const request = [...shown].reverse().find((event) => event.type === "review_request" || event.type === "fix_ready");
  const current = detail.current_verdict;
  const keep = verdict !== undefined && current !== null && current.id === verdict.id;
  return {
    ...detail,
    builder: shown.some((event) => event.type === "claim") ? detail.builder : null,
    reviewer: request === undefined ? null : detail.reviewer,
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
