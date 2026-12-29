import type { ReviewTrail } from "../api-types";
import type { Beat } from "../beats";
import { excerptLabel } from "../from-api";
import { reviewRounds } from "../review-rounds";
import type { BoardEvent } from "../types";

/** What a tick, a state dot or a tint says. Colour is for status only. */
export type Tone = "n" | "find" | "pass" | "you" | "done";

/** A piece of a one-line summary; commits are set apart as mono. */
export interface Segment {
  text: string;
  /** The whole id when the segment is a commit. */
  sha?: string;
}

/** The task as of one event: the state, what just happened and the counters. Nothing here is a count of commits or CI checks, which the board does not record. */
export interface Step {
  eventId: string;
  /** The event's place in the full history. The thread shows events up to and including it. */
  eventIndex: number;
  at: string;
  tone: Tone;
  word: string;
  wordTone: Tone;
  line: Segment[];
  /** Review rounds started so far. */
  round: number;
  /** The last commit sent for review or opened as a PR. */
  head: string | null;
  /** Findings verdicts so far, and how many of them a later fix round has answered. */
  found: number;
  fixed: number;
  /** One outcome per review round that has ended so far: findings or pass. */
  outcomes: ("find" | "pass")[];
  /** The commit on main, once merged. */
  main: string | null;
  /** Set on the step where one of the five story beats is first reached; it labels the scrubber. */
  beat?: Beat;
}

/** A review round on the scrubber, as inclusive step indexes. */
export interface Band {
  round: number;
  from: number;
  to: number;
}

export interface Replay {
  steps: Step[];
  bands: Band[];
  /** Earlier steps left out by the cap. */
  omitted: number;
  /** The brief's time, for "time since brief"; empty when the created event is not loaded. */
  startAt: string;
}

export const STEP_CAP = 500;
const EXCERPT = 90;
const SHORT = 7;

const short = (sha: string | undefined) => (sha === undefined ? "" : sha.slice(0, SHORT));

function isStep(event: BoardEvent): boolean {
  return event.type !== "status";
}

interface Running {
  word: string;
  wordTone: Tone;
  round: number;
  head: string | null;
  found: number;
  fixed: number;
  outcomes: ("find" | "pass")[];
  main: string | null;
}

function clipExcerpt(text: string): string {
  const flat = excerptLabel(text);
  const chars = [...flat];
  return chars.length > EXCERPT ? `${chars.slice(0, EXCERPT - 1).join("")}…` : flat;
}

const text = (value: string): Segment => ({ text: value });
const commit = (sha: string | undefined): Segment => ({ text: short(sha), sha });

/** Work after the claim and before the first review request. */
const buildWork = (state: Running, tone: Tone): boolean => state.round === 0 && state.word === "Building" && tone !== "you";

/** The beat this event first reaches, if any: Brief, Claim, Build (first work note after the claim), Review, Merge (a PR, an owner decision after a pass, or the close). */
function beatOf(event: BoardEvent, tone: Tone, state: Running, reach: (beat: Beat) => Beat | undefined): Beat | undefined {
  switch (event.type) {
    case "created":
      return reach("brief");
    case "claim":
      return event.namedAgents === undefined ? reach("claim") : undefined;
    case "ask":
      if (tone === "you" && state.outcomes.includes("pass")) return reach("merge");
      return buildWork(state, tone) ? reach("build") : undefined;
    case "post":
    case "answer":
      return buildWork(state, tone) ? reach("build") : undefined;
    case "review_request":
    case "fix_ready":
      return reach("review");
    case "pr":
    case "merge":
      return reach("merge");
    default:
      return undefined;
  }
}

/**
 * Builds the replay from the task's events, in board order, and its review trail. Every step is
 * derived from events alone: the state word, the one-line summary and the counters. Status chatter
 * (pickups, stale marks, grants) is not a step. At most `cap` steps are kept, the newest ones.
 */
export function buildReplay(events: readonly BoardEvent[], trail: ReviewTrail | null, cap: number = STEP_CAP): Replay {
  const rounds = reviewRounds(events);
  const indexOf = new Map(events.map((event, index) => [event.id, index]));
  const askedOwner = new Set(events.filter((event) => event.type === "ask" && event.toOwner === true).map((event) => event.id));
  const trailByOutcome = new Map((trail?.rounds ?? []).filter((round) => round.outcome_event_id !== null).map((round) => [round.outcome_event_id as string, round]));
  const trailByRequest = new Map((trail?.rounds ?? []).map((round) => [round.request_event_id, round]));
  // For each fix request, how many findings it answers: used to count findings fixed at that step.
  const fixesAt = new Map<string, number>();
  for (const fix of rounds.fixFor.values()) fixesAt.set(fix.request, (fixesAt.get(fix.request) ?? 0) + 1);

  const startAt = events.find((event) => event.type === "created")?.at ?? "";
  const state: Running = { word: startAt === "" ? "Unknown" : "Ready", wordTone: "n", round: 0, head: null, found: 0, fixed: 0, outcomes: [], main: null };
  let band = -1;
  let lastRoundOf: number | undefined;
  const reached = new Set<Beat>();
  /** A beat is labelled once, on the first step that reaches it. */
  const reach = (beat: Beat): Beat | undefined => (reached.has(beat) ? undefined : (reached.add(beat), beat));
  const bandOfStep: number[] = [];
  const bandStarts: number[] = [];
  const bandLast: number[] = [];
  const all: Step[] = [];

  events.forEach((event, eventIndex) => {
    if (!isStep(event)) return;
    const stepIndex = all.length;
    let tone: Tone = "n";
    let line: Segment[];
    const who = event.author;
    switch (event.type) {
      case "created":
        line = [text(`${who} opened the task`)];
        break;
      case "claim":
        if (event.namedAgents !== undefined) {
          line = [text(`${who} assigned the task`)];
        } else {
          line = [text(`${who} claimed it`)];
          state.word = "Building";
          state.wordTone = "n";
        }
        break;
      case "post":
        line = [text(`${who} posted an update`)];
        break;
      case "review_request":
      case "fix_ready": {
        const round = rounds.roundOf.get(event.id) ?? 0;
        if (lastRoundOf === undefined || round !== lastRoundOf) {
          band += 1;
          bandStarts[band] = stepIndex;
          state.round += 1;
        }
        lastRoundOf = round;
        bandLast[band] = stepIndex;
        bandOfStep[stepIndex] = band;
        state.head = event.sha || state.head;
        state.fixed += fixesAt.get(event.id) ?? 0;
        state.word = `In review, round ${state.round}`;
        state.wordTone = "n";
        const reviewer = trailByRequest.get(event.id)?.reviewer;
        line = [text(`${round > 0 ? "Review requested again" : "Review requested"} on `), commit(event.sha)];
        if (reviewer) line.push(text(` from ${reviewer}`));
        break;
      }
      case "review_verdict": {
        const answered = event.cause === undefined ? undefined : rounds.roundOf.get(event.cause);
        if (answered !== undefined && band >= 0) bandLast[band] = stepIndex;
        bandOfStep[stepIndex] = band;
        if (event.verdict === "pass") {
          tone = "pass";
          state.word = "Passed review";
          state.wordTone = "pass";
          state.outcomes.push("pass");
          line = [text(`${who} passed `), commit(event.sha)];
        } else {
          tone = "find";
          state.word = "Fixing";
          state.wordTone = "find";
          state.found += 1;
          state.outcomes.push("find");
          const excerpt = trailByOutcome.get(event.id)?.findings_excerpt;
          line = [text(`${who} found issues on `), commit(event.sha)];
          if (excerpt) line.push(text(`: ${clipExcerpt(excerpt)}`));
        }
        break;
      }
      case "ask":
        if (event.toOwner === true) {
          tone = "you";
          state.word = "Waiting on you";
          state.wordTone = "you";
          line = [text(`${who} asked you to decide`)];
        } else {
          line = [text(`${who} asked a question`)];
        }
        break;
      case "answer":
        if (event.cause !== undefined && askedOwner.has(event.cause)) {
          tone = "you";
          state.word = "Answered";
          state.wordTone = "n";
          line = [text("You answered the decision")];
        } else {
          line = [text(`${who} answered a question`)];
        }
        break;
      case "pr":
        state.head = event.sha || state.head;
        state.word = "PR opened";
        state.wordTone = "n";
        line = [text(`${who} opened a pull request`)];
        break;
      case "merge":
        tone = "done";
        state.wordTone = "done";
        if (event.sha !== undefined) {
          state.word = "Merged";
          state.main = event.sha;
          line = [text(`${who} merged it as `), commit(event.sha)];
        } else {
          state.word = "Closed";
          line = [text(`${who} closed it without a merge`)];
        }
        break;
      case "withdraw":
        state.word = "Review taken back";
        state.wordTone = "n";
        line = [text(`${who} took the review of `), commit(event.sha), text(" back")];
        break;
      case "cancel":
        tone = "done";
        state.word = "Cancelled";
        state.wordTone = "done";
        line = [text(`${who} cancelled it`)];
        break;
      default:
        line = [text(`${who} posted an update`)];
    }
    all.push({
      beat: beatOf(event, tone, state, reach),
      eventId: event.id, eventIndex: indexOf.get(event.id) ?? eventIndex, at: event.at, tone,
      word: state.word, wordTone: state.wordTone, line,
      round: state.round, head: state.head, found: state.found, fixed: state.fixed, outcomes: [...state.outcomes], main: state.main,
    });
  });

  const omitted = Math.max(0, all.length - cap);
  const steps = all.slice(omitted);
  const bands: Band[] = [];
  bandStarts.forEach((start, index) => {
    const next = bandStarts[index + 1];
    const end = next === undefined ? bandLast[index] : next - 1;
    const from = Math.max(start, omitted) - omitted;
    const to = end - omitted;
    if (to >= 0 && to >= from) bands.push({ round: index + 1, from, to });
  });
  return { steps, bands, omitted, startAt };
}
