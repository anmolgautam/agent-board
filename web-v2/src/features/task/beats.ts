import type { TaskDetail, TaskState } from "./api-types";
import { formatClock } from "./format";
import { ownerNext } from "./next";
import { reviewRounds } from "./review-rounds";
import { eventNumber, isCloseWithoutMerge, type Story } from "./story-model";
import type { BoardEvent, Stage } from "./types";

/**
 * The five beats every task's story is told in. A display grouping only: the nine stages, their
 * milestone anchors and the API stay as they are.
 */
export type Beat = "brief" | "claim" | "build" | "review" | "merge";

export const BEATS: readonly Beat[] = ["brief", "claim", "build", "review", "merge"];

export const BEAT_LABEL: Record<Beat, string> = { brief: "Brief", claim: "Claim", build: "Build", review: "Review", merge: "Merge" };

export const BEAT_OF_STAGE: Record<Stage, Beat> = {
  brief: "brief",
  claim: "claim",
  qa: "build",
  findings: "build",
  fix: "build",
  review: "review",
  verdict: "review",
  pr: "merge",
  merge: "merge",
};

export type BeatState = "done" | "current" | "upcoming";

/**
 * `owner`: an owner decision is open. `complete`: merged. `closed`: done without a merge, a complete
 * but muted line. `muted`: cancelled.
 */
export type LineTone = "normal" | "owner" | "complete" | "closed" | "muted";

export interface RowProgress {
  beats: BeatState[];
  tone: LineTone;
}

/**
 * The current beat for a state, from the state alone (the spec's row rule: a summary exposes no
 * history). Null for a finished task. Stale is a claim that expired, so it sits at Claim.
 */
function beatOfState(state: TaskState): number | null {
  switch (state) {
    case "ready":
      return 0;
    case "stale":
      return 1;
    case "building":
    case "fixing":
    case "blocked_owner":
      return 2;
    case "in_review":
    case "passed_review":
      return 3;
    case "backlog":
    case "done":
    case "cancelled":
      return null;
  }
}

function statesUpTo(current: number): BeatState[] {
  return BEATS.map((_, index) => (index < current ? "done" : index === current ? "current" : "upcoming"));
}

/** The five-dot row glyph's progress. `ownerNext` is true only for an open owner decision. */
export function rowProgress(state: TaskState, ownerNext = false): RowProgress {
  if (state === "done") return { beats: statesUpTo(BEATS.length), tone: "complete" };
  if (state === "cancelled") return { beats: statesUpTo(-1).map(() => "upcoming"), tone: "muted" };
  const current = beatOfState(state) ?? 0;
  return { beats: statesUpTo(current), tone: ownerNext ? "owner" : "normal" };
}

export interface BeatFact {
  text: string;
  /** A shorter form for narrow screens. */
  short?: string;
  /** SHAs and times are set in mono. */
  mono?: boolean;
  /** The whole id when the fact is a commit. */
  commit?: string;
  /** The owner's turn: drawn in the owner colour. */
  owner?: boolean;
}

export interface BeatNode {
  beat: Beat;
  state: BeatState;
  /** The first milestone of this beat, when history has one. */
  anchor?: string;
  fact?: BeatFact;
}

export interface PageBeats {
  nodes: BeatNode[];
  tone: LineTone;
}

export interface PageBeatsInput {
  detail: TaskDetail;
  story: Story;
  events: readonly BoardEvent[];
  timeZone?: string;
}


/**
 * The server's verdict on the active review request. A verdict that belongs to another request (a
 * detail that has not caught up) counts as none.
 */
function activeVerdict(detail: TaskDetail): TaskDetail["current_verdict"] {
  const verdict = detail.current_verdict;
  if (verdict === null) return null;
  const request = detail.review_request_id;
  return request === null || verdict.cause_id === null || verdict.cause_id === request ? verdict : null;
}

/**
 * What history can say about each beat. Only real facts: a time, the fix rounds, a verdict, a SHA.
 * The current Review beat reads only the server's verdict on the active request; a finished one may
 * fall back to the last verdict in history.
 */
function historyFact(beat: Beat, input: PageBeatsInput, startAt: string | undefined, current: boolean): BeatFact | undefined {
  const { events, timeZone } = input;
  switch (beat) {
    case "brief":
    case "claim":
      return startAt === undefined ? undefined : { text: formatClock(startAt, timeZone), mono: true };
    case "build": {
      // The board serves reviewed heads, not commit counts: Build states its fix rounds, each once
      // (a superseding request can split one round across two milestones on the page).
      const rounds = fixRounds(events);
      return rounds === 0 ? undefined : { text: rounds === 1 ? "1 fix round" : `${rounds} fix rounds` };
    }
    case "review": {
      const served = activeVerdict(input.detail);
      if (served !== null) return { text: served.payload.result === "pass" ? "Passed" : "Findings" };
      if (current) return undefined;
      const verdict = [...events].reverse().find((event) => event.type === "review_verdict");
      return verdict === undefined ? undefined : { text: verdict.verdict === "pass" ? "Passed" : "Findings" };
    }
    case "merge": {
      // The served merge commit holds even when the merge event is older than the loaded history.
      const merge = [...events].reverse().find((event) => event.type === "merge" && !isCloseWithoutMerge(event));
      const sha = input.detail.merged_commit ?? merge?.sha;
      return sha == null ? undefined : { text: sha.slice(0, 7), mono: true, commit: sha };
    }
  }
}

/** Fixed facts for a finished line, and the lead on Merge once the review passed. */
function finishFact(beat: Beat, detail: TaskDetail, tone: LineTone): BeatFact | undefined {
  if (beat !== "merge") return undefined;
  if (tone === "closed") return { text: "Closed" };
  if (tone === "muted") return { text: "Cancelled" };
  if (detail.state === "passed_review" && detail.coordinator !== null) return { text: detail.coordinator };
  return undefined;
}

function toneOf(detail: TaskDetail, events: readonly BoardEvent[]): LineTone {
  if (detail.state === "cancelled") return "muted";
  if (detail.state === "done") {
    // The served close basis decides; history decides only for a detail without one.
    if (detail.close_basis === "closed_unmerged") return "closed";
    if (detail.close_basis != null) return "complete";
    return events.some(isCloseWithoutMerge) ? "closed" : "complete";
  }
  return ownerNext(detail) ? "owner" : "normal";
}

function inBoardOrder(events: readonly BoardEvent[]): BoardEvent[] {
  return [...events].sort((a, b) => eventNumber(a.id) - eventNumber(b.id));
}

/** Distinct fix rounds, from the review-round model (cause chains), not from display milestones. */
function fixRounds(events: readonly BoardEvent[]): number {
  return new Set([...reviewRounds(inBoardOrder(events)).roundOf.values()].filter((round) => round > 0)).size;
}

/**
 * The workflow beat an event moves the task into, or null for one that moves nothing. Independent
 * of the thread's milestones: an assignment is not a claim, and a submitted fix enters Review.
 */
function workflowBeat(event: BoardEvent): Beat | null {
  switch (event.type) {
    case "created":
      return "brief";
    case "claim":
      return event.namedAgents === undefined ? "build" : null;
    case "review_request":
    case "fix_ready":
      return "review";
    case "review_verdict":
      return event.verdict === "pass" ? "review" : "build";
    case "pr":
    case "merge":
      return "merge";
    default:
      return null;
  }
}

/**
 * The page's current beat. Same as a row's, except that an owner decision pauses the task where its
 * workflow was when the owner was asked: the beat of the latest workflow event before the ask (all
 * loaded events if the ask is not loaded). With none loaded, the state's own beat.
 */
function pageCurrent(detail: TaskDetail, events: readonly BoardEvent[]): number | null {
  if (detail.state !== "blocked_owner") return beatOfState(detail.state);
  const askId = detail.open_decisions[0]?.event_id;
  const asked = askId === undefined || !events.some((event) => event.id === askId) ? Number.POSITIVE_INFINITY : eventNumber(askId);
  const latest = inBoardOrder(events)
    .filter((event) => eventNumber(event.id) < asked)
    .map(workflowBeat)
    .filter((beat): beat is Beat => beat !== null)
    .at(-1);
  return latest === undefined ? beatOfState(detail.state) : BEATS.indexOf(latest);
}

/**
 * The task page's story line. The server's state picks the current beat (the same rule as the row
 * glyph); history only supplies anchors and facts. A cancelled task keeps the beats it reached.
 */
export function pageBeats(input: PageBeatsInput): PageBeats {
  const { detail, story } = input;
  const tone = toneOf(detail, input.events);
  const first = new Map<Beat, { anchor: string; startAt: string }>();
  for (const group of story.groups) {
    const beat = BEAT_OF_STAGE[group.stage];
    if (!first.has(beat)) first.set(beat, { anchor: group.anchor, startAt: group.startAt });
  }
  const current = pageCurrent(detail, input.events);
  const nodes = BEATS.map((beat, index): BeatNode => {
    const reached = first.get(beat);
    let state: BeatState;
    if (tone === "complete" || tone === "closed") state = "done";
    else if (tone === "muted") state = reached === undefined ? "upcoming" : "done";
    else state = index < (current ?? 0) ? "done" : index === current ? "current" : "upcoming";

    let fact = finishFact(beat, detail, tone) ?? (state === "upcoming" ? undefined : historyFact(beat, input, reached?.startAt, state === "current"));
    if (state === "current" && tone === "owner") fact = { text: "Your decision", short: "You", owner: true };
    else if (state === "current" && fact === undefined && detail.next_to_act !== null) fact = { text: detail.next_to_act };
    return { beat, state, ...(reached === undefined ? {} : { anchor: reached.anchor }), ...(fact === undefined ? {} : { fact }) };
  });
  return { nodes, tone };
}
