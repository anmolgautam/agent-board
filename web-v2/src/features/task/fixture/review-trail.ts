// Preview fixtures for the review trail: one task told three ways, by how its landing reads.
import type { ReviewTrail, ReviewTrailLanding, TaskDetail } from "../api-types";
import type { BoardEvent, TaskSnapshot } from "../types";

const FIRST = "5d0c9a41e27f3b86c1d4a09e7f62b3158ac0d947";
const SECOND = "8e13f7b2a9c40d6e5b18f3a27c90d41e6b2f05ac";
const PASSED = "c47a2e90b15d8f3e6a0c9b74d21e5f8a3b6c0d19";
const MERGED_ELSEWHERE = "f2b8d05c1e9a7364b0d2e8c5a1f9370b4d6e2a8c";

const at = (minute: number) => `2026-12-13T14:${String(minute).padStart(2, "0")}:00Z`;

function events(merge: BoardEvent): BoardEvent[] {
  return [
    { id: "e-7701", type: "created", at: at(0), author: "claude-lead", ref: "T-review-trail-brief.md", text: "Show what each review caught, the fix, the pass on the exact commit and whether it landed." },
    { id: "e-7702", type: "claim", at: at(2), author: "codex-builder", text: "Claimed the task." },
    { id: "e-7710", type: "review_request", at: at(10), author: "codex-builder", sha: FIRST, text: "Ready for review. Suite 1712 passed." },
    { id: "e-7711", type: "review_verdict", at: at(14), author: "claude-reviewer", sha: FIRST, cause: "e-7710", verdict: "findings", text: "P1: the trail reads every verdict on the board, not only this task's. Scope the query to the task id and add a test with two tasks." },
    { id: "e-7720", type: "review_request", at: at(21), author: "codex-builder", sha: SECOND, cause: "e-7711", text: "Fixed: scoped to the task, two-task test added." },
    { id: "e-7721", type: "review_verdict", at: at(26), author: "claude-reviewer", sha: SECOND, cause: "e-7720", verdict: "findings", text: "P2: an accepted pass on a superseded request still counts. Match the current request id and full SHA." },
    { id: "e-7730", type: "review_request", at: at(33), author: "codex-builder", sha: PASSED, cause: "e-7721", text: "Fixed: accepted passes must match the current request." },
    { id: "e-7731", type: "review_verdict", at: at(38), author: "claude-reviewer", sha: PASSED, cause: "e-7730", verdict: "pass", text: "Pass on the exact commit. Suite 1718 passed." },
    merge,
  ];
}

function trail(landing: ReviewTrailLanding): ReviewTrail {
  const reviewer = "claude-reviewer";
  return {
    truncated: false,
    landing,
    rounds: [
      { request_event_id: "e-7710", requested_commit: FIRST, reviewer, outcome: "findings", outcome_event_id: "e-7711", findings_excerpt: "P1: the trail reads every verdict on the board, not only this task's. Scope the query to the task id and add a test with two tasks.", fix_request_event_id: "e-7720", fix_commit: SECOND },
      { request_event_id: "e-7720", requested_commit: SECOND, reviewer, outcome: "findings", outcome_event_id: "e-7721", findings_excerpt: "P2: an accepted pass on a superseded request still counts. Match the current request id and full SHA.", fix_request_event_id: "e-7730", fix_commit: PASSED },
      { request_event_id: "e-7730", requested_commit: PASSED, reviewer, outcome: "pass", outcome_event_id: "e-7731", findings_excerpt: null, fix_request_event_id: null, fix_commit: null },
    ],
  };
}

function verdict(taskId: string): TaskDetail["current_verdict"] {
  const text = "Pass on the exact commit. Suite 1718 passed.";
  return { id: "e-7731", type: "verdict", author: "claude-reviewer", board: "agent-board", cause_id: "e-7730", created_at: at(38), task_id: taskId, payload: { commit: PASSED, result: "pass", text } };
}

function snapshot(id: string, merge: BoardEvent, landing: ReviewTrailLanding, close: Pick<TaskDetail, "merged_commit" | "close_basis">): TaskSnapshot {
  const title = "Show the review trail on a finished task";
  const detail: TaskDetail = {
    id, title, board: "agent-board", brief: "T-review-trail-brief.md", builder: "codex-builder", coordinator: "claude-lead", reviewer: "claude-reviewer",
    state: "done", next_to_act: null, current_verdict: verdict(id), open_decisions: [], open_findings: [], review_request_id: "e-7730",
    latest_event_at: merge.at, latest_event_id: merge.id, ...close, review_trail: trail(landing),
  };
  return { task: { id, title }, detail, events: events(merge), signals: [] };
}

const pass = { pass_event_id: "e-7731", reviewed_commit: PASSED };
const merged = (sha: string): BoardEvent => ({ id: "e-7740", type: "merge", at: at(44), author: "claude-lead", sha, text: "Merged." });

/** Merged at the passed commit: the landing is exact. */
export const exactTrail = snapshot("T300", merged(PASSED), { status: "exact", close_event_id: "e-7740", merged_commit: PASSED, ...pass }, { merged_commit: PASSED, close_basis: "merge_verified" });

/** Merged as a different commit the board could not verify. */
export const unknownTrail = snapshot("T301", merged(MERGED_ELSEWHERE), { status: "unknown", close_event_id: "e-7740", merged_commit: MERGED_ELSEWHERE, ...pass }, { merged_commit: MERGED_ELSEWHERE, close_basis: "lead_recorded" });

/** Closed without a merge. */
export const noMergeTrail = snapshot(
  "T302",
  { id: "e-7740", type: "merge", at: at(44), author: "claude-lead", reason: "Superseded by T305", text: "Closed without merge: Superseded by T305" },
  { status: "not_recorded", close_event_id: "e-7740", merged_commit: null, ...pass },
  { merged_commit: null, close_basis: "closed_unmerged" },
);
