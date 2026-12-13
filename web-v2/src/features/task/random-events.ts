import type { BoardEvent } from "./types";

/** A small seeded generator (mulberry32), so a failing case can be replayed from its seed. */
export function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * A random but well-formed task history for tests: a creation, then `size` events mixing posts,
 * replies, status lines, claims and assignments, questions and answers, review requests, verdicts,
 * fixes and a PR. Causes point only at earlier events.
 */
export function randomEvents(seed: number, size: number): BoardEvent[] {
  const next = seeded(seed);
  const pick = <T,>(items: readonly T[]): T => items[Math.floor(next() * items.length)];
  const events: BoardEvent[] = [];
  const asks: string[] = [];
  const requests: string[] = [];
  let n = 0;
  const at = () => new Date(Date.UTC(2026, 11, 4, 0, 0, 0) + n * 60_000).toISOString();
  const add = (event: Omit<BoardEvent, "id" | "at" | "author"> & { author?: string }) => {
    n += 1;
    events.push({ author: pick(["codex-a", "observer", "rev-a", "board"]), ...event, id: `e-${n}`, at: at() });
    return `e-${n}`;
  };
  add({ type: "created", text: "Brief." });
  for (let index = 0; index < size; index++) {
    const roll = next();
    const earlier = () => events[Math.floor(next() * events.length)].id;
    if (roll < 0.35) add({ type: "post", text: `Post ${n + 1}`, ...(next() < 0.35 ? { cause: earlier() } : {}) });
    else if (roll < 0.55) add({ type: "status", label: pick(["pickup", "went stale", "suite slot"]), text: "status" });
    else if (roll < 0.6) add({ type: "claim", text: "Claimed the task.", ...(next() < 0.5 ? { namedAgents: ["codex-a", "rev-a"] } : {}) });
    else if (roll < 0.67) asks.push(add({ type: "ask", ref: `Q-${n + 1}`, text: "Which file?" }));
    else if (roll < 0.72 && asks.length > 0) add({ type: "answer", cause: pick(asks), text: "This one." });
    else if (roll < 0.8) requests.push(add({ type: "review_request", sha: "aaaaaaa", text: "Sent for review.", ...(next() < 0.5 ? { cause: earlier() } : {}) }));
    else if (roll < 0.9 && requests.length > 0) add({ type: "review_verdict", cause: pick(requests), verdict: pick(["pass", "findings"] as const), sha: "aaaaaaa", text: "Verdict." });
    else if (roll < 0.95) requests.push(add({ type: "fix_ready", sha: "bbbbbbb", text: "Fix ready.", cause: earlier() }));
    else add({ type: "pr", sha: "ccccccc", text: "" });
  }
  return events;
}
