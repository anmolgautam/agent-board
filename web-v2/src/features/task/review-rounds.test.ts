import { describe, expect, it } from "vitest";
import type { PublicEvent } from "./api-types";
import { eventsFromApi } from "./from-api";
import { buildStory, type Entry } from "./story-model";

/** Compact public-event builders: a review request, a verdict, an assignment. Ids are `e-N` in order. */
type Step =
  | { req: number; cause?: number; commit: string }
  | { verdict: number; cause?: number; result: "findings" | "pass"; by?: string; commit: string }
  | { assign: number; reviewer: string }
  | { post: number };

const base = { board: "web", task_id: "T91" };
const at = (n: number) => new Date(Date.UTC(2026, 11, 6, 0, n)).toISOString();
const id = (n: number) => `e-${n}`;

function history(steps: Step[]): PublicEvent[] {
  const out: PublicEvent[] = [
    { ...base, id: id(1), type: "task.create", author: "lead", cause_id: null, created_at: at(1), payload: { text: "Brief." } },
    { ...base, id: id(2), type: "claim", author: "builder", cause_id: null, created_at: at(2), payload: {} },
  ];
  for (const step of steps) {
    if ("req" in step) {
      out.push({ ...base, id: id(step.req), type: "review.request", author: "builder", cause_id: step.cause === undefined ? null : id(step.cause), created_at: at(step.req), payload: { commit: step.commit } });
    } else if ("verdict" in step) {
      out.push({ ...base, id: id(step.verdict), type: "verdict", author: step.by ?? "rev", cause_id: step.cause === undefined ? null : id(step.cause), created_at: at(step.verdict), payload: { commit: step.commit, result: step.result, text: `${step.result} on ${step.commit}` } });
    } else if ("post" in step) {
      out.push({ ...base, id: id(step.post), type: "post", author: "lead", cause_id: null, created_at: at(step.post), payload: { text: "Please review the docs change too." } });
    } else {
      out.push({ ...base, id: id(step.assign), type: "task.assign", author: "lead", cause_id: null, created_at: at(step.assign), payload: { builder: "builder", reviewer: step.reviewer } });
    }
  }
  return out;
}

type Finding = Extract<Entry, { type: "finding" }>;

function findings(steps: Step[]): Map<string, Finding> {
  const story = buildStory(eventsFromApi(history(steps)));
  const out = new Map<string, Finding>();
  for (const group of story.groups) for (const entry of group.entries) if (entry.type === "finding") out.set(entry.event.id, entry);
  return out;
}

interface Case {
  name: string;
  steps: Step[];
  /** finding id → [fix round, fix commit, verdict id] (undefined when the round has no verdict yet). */
  expected: Record<string, [number, string, string | undefined]>;
}

const cases: Case[] = [
  {
    name: "a replacement reviewer passes the fix request",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111", by: "rev-a" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { assign: 6, reviewer: "rev-b" },
      { verdict: 7, cause: 5, result: "pass", commit: "bbb2222", by: "rev-b" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-7"] },
  },
  {
    name: "a second superseding request in the same fix round",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { req: 6, cause: 5, commit: "ccc3333" },
      { req: 7, cause: 6, commit: "ddd4444" },
      { verdict: 8, cause: 7, result: "pass", commit: "ddd4444" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-8"] },
  },
  {
    name: "a superseding request with no cause stays in the fix round",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { req: 6, commit: "ccc3333" },
      { verdict: 7, cause: 6, result: "pass", commit: "ccc3333" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-7"] },
  },
  {
    name: "a fix request with no cause answers the findings just before it",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, commit: "bbb2222" },
      { verdict: 6, cause: 5, result: "findings", commit: "bbb2222" },
      { req: 7, commit: "ccc3333" },
      { verdict: 8, cause: 7, result: "pass", commit: "ccc3333" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-6"], "e-6": [2, "ccc3333", "e-8"] },
  },
  {
    name: "two findings rounds, then a pass",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { verdict: 6, cause: 5, result: "findings", commit: "bbb2222" },
      { req: 7, cause: 6, commit: "ccc3333" },
      { verdict: 8, cause: 7, result: "pass", commit: "ccc3333" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-6"], "e-6": [2, "ccc3333", "e-8"] },
  },
  {
    name: "the T91 chain with one more superseding request (e-2597 → e-2617 → e-2632 → next)",
    steps: [
      { req: 2557, commit: "d73092f" },
      { verdict: 2597, cause: 2557, result: "findings", commit: "d73092f" },
      { req: 2617, cause: 2597, commit: "5ef8dd2" },
      { req: 2632, cause: 2617, commit: "d8646bc" },
      { verdict: 2651, cause: 2632, result: "findings", commit: "d8646bc" },
      { req: 2700, cause: 2651, commit: "fff0000" },
      { req: 2710, cause: 2700, commit: "fff1111" },
      { verdict: 2720, cause: 2710, result: "pass", commit: "fff1111" },
    ],
    expected: { "e-2597": [1, "5ef8dd2", "e-2651"], "e-2651": [2, "fff0000", "e-2720"] },
  },
  {
    name: "an explicit cause beats recency: naming another request supersedes it even after findings",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { verdict: 6, cause: 5, result: "findings", commit: "bbb2222" },
      { req: 7, cause: 5, commit: "ccc3333" },
      { verdict: 8, cause: 7, result: "pass", commit: "ccc3333" },
      { req: 9, cause: 6, commit: "ddd4444" },
      { verdict: 10, cause: 9, result: "pass", commit: "ddd4444" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-6"], "e-6": [2, "ddd4444", "e-10"] },
  },
  {
    name: "a request caused by a visible post answers no findings",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { post: 5 },
      { req: 6, cause: 5, commit: "d0c5000" },
      { verdict: 7, cause: 6, result: "pass", commit: "d0c5000" },
    ],
    expected: {},
  },
  {
    name: "a request caused by an older visible pass answers no findings",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "pass", commit: "aaa1111" },
      { req: 5, cause: 4, commit: "bbb2222" },
      { verdict: 6, cause: 5, result: "findings", commit: "bbb2222" },
      { req: 7, cause: 4, commit: "d0c5000" },
      { verdict: 8, cause: 7, result: "pass", commit: "d0c5000" },
    ],
    expected: {},
  },
  {
    name: "a request whose cause is off the page still uses the recency fallback",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
      { req: 5, cause: 999, commit: "bbb2222" },
      { verdict: 6, cause: 5, result: "pass", commit: "bbb2222" },
    ],
    expected: { "e-4": [1, "bbb2222", "e-6"] },
  },
  {
    name: "findings with no fix request yet stay open",
    steps: [
      { req: 3, commit: "aaa1111" },
      { verdict: 4, cause: 3, result: "findings", commit: "aaa1111" },
    ],
    expected: {},
  },
];

describe("findings link to their fix round and its verdict by cause ids", () => {
  it.each(cases)("$name", ({ steps, expected }) => {
    const found = findings(steps);
    for (const [findingId, finding] of found) {
      const want = expected[findingId];
      if (want === undefined) {
        expect(finding.fix, findingId).toBeUndefined();
        expect(finding.verdict, findingId).toBeUndefined();
        continue;
      }
      const [round, commit, verdict] = want;
      expect(finding.fix, findingId).toMatchObject({ round, sha: commit });
      expect(finding.verdict?.event.id, findingId).toBe(verdict);
    }
    expect([...found.keys()].filter((key) => expected[key] !== undefined).sort()).toEqual(Object.keys(expected).sort());
  });
});
