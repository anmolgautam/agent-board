import type { BoardEvent } from "../types";

export const T0 = Date.parse("2026-12-13T09:02:00Z");
export const at = (minutes: number): string => new Date(T0 + minutes * 60_000).toISOString();

/** A finished task: brief, claim, note, three review rounds with two fix rounds, an owner approval and the merge. */
export function story(): BoardEvent[] {
  return [
    { id: "e-1", type: "created", at: at(0), author: "claude-lead", text: "Brief." },
    { id: "e-2", type: "claim", at: at(9), author: "codex-builder", text: "Claimed the task." },
    { id: "e-3", type: "post", at: at(46), author: "codex-builder", text: "Backoff is in." },
    { id: "e-4", type: "review_request", at: at(78), author: "codex-builder", sha: "3f9a0c1aaaa", text: "Sent for review." },
    { id: "e-5", type: "review_verdict", at: at(99), author: "claude-reviewer", cause: "e-4", verdict: "findings", sha: "3f9a0c1aaaa", text: "Two issues." },
    { id: "e-6", type: "review_request", at: at(143), author: "codex-builder", cause: "e-5", sha: "8be21d4bbbb", text: "Sent for review." },
    { id: "e-7", type: "review_verdict", at: at(160), author: "claude-reviewer", cause: "e-6", verdict: "findings", sha: "8be21d4bbbb", text: "One issue." },
    { id: "e-8", type: "review_request", at: at(208), author: "codex-builder", cause: "e-7", sha: "5c77e02cccc", text: "Sent for review." },
    { id: "e-9", type: "review_verdict", at: at(230), author: "claude-reviewer", cause: "e-8", verdict: "pass", sha: "5c77e02cccc", text: "Passed." },
    { id: "e-10", type: "ask", at: at(233), author: "claude-lead", ref: "D-1", toOwner: true, text: "Approve the merge?" },
    { id: "e-11", type: "answer", at: at(258), author: "claude-lead", cause: "e-10", ref: "D-1", text: "Approved." },
    { id: "e-12", type: "merge", at: at(262), author: "claude-lead", sha: "9d1e6a0dddd", text: "Merged." },
  ];
}

