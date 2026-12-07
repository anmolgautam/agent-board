import type { BoardEvent } from "./types";

export interface FixRound {
  /** 1 for the first fix round, 2 for the next, and so on. */
  round: number;
  /** The review request that opened the round. */
  request: string;
}

export interface ReviewRounds {
  /** The round of each review request: 0 for the first review, n for the nth fix round. */
  roundOf: ReadonlyMap<string, number>;
  /** For each findings verdict, the fix round that answers it. */
  fixFor: ReadonlyMap<string, FixRound>;
  /** For each findings verdict, the verdict given on its fix round (pass or findings). */
  verdictFor: ReadonlyMap<string, string>;
}

function isRequest(event: BoardEvent): boolean {
  return event.type === "review_request" || event.type === "fix_ready";
}

/**
 * Links review requests and verdicts through their cause ids alone. Reviewer names, commits and
 * task state never decide a link.
 *
 * - A verdict answers the request its cause names.
 * - A request whose cause is a findings verdict opens that verdict's fix round. It answers every
 *   findings verdict on the same request (parallel reviewers), named by their shared cause.
 * - A request whose cause is another request supersedes it and stays in its round, however long
 *   the chain is. A second request naming an answered verdict also joins that verdict's round.
 * - A request whose cause is any other loaded event (a post, a pass, a question) answers no
 *   findings and links nothing: it is a separate review.
 * - Fallback, only for a request with no cause or a cause outside the loaded events: it answers
 *   the findings verdicts given since the latest request if there are any, and otherwise
 *   supersedes the latest request. With nothing before it, it is the first review.
 *
 * A verdict with no cause, or a cause that is not a request here, links nothing. When several
 * verdicts answer a round, a finding links the one by its own reviewer, else the earliest.
 * `events` must be in board order.
 */
export function reviewRounds(events: readonly BoardEvent[]): ReviewRounds {
  const loaded = new Set(events.map((event) => event.id));
  const roundOf = new Map<string, number>();
  const fixFor = new Map<string, FixRound>();
  const findings = new Map<string, BoardEvent>();
  const answers = new Map<number, BoardEvent[]>();
  let sinceRequest: string[] = [];
  let latestRequest: string | undefined;
  let rounds = 0;

  /** Findings verdicts on the same request as `finding` (parallel reviewers), named by their shared cause. */
  function siblingsOf(finding: BoardEvent): string[] {
    if (finding.cause === undefined) return [finding.id];
    return [...findings.values()].filter((item) => item.cause === finding.cause).map((item) => item.id);
  }

  /** The fix round that answers these findings: theirs if one already does, else a new one. */
  function fixRound(answered: string[], request: BoardEvent): number {
    const round = answered.map((id) => fixFor.get(id)?.round).find((known) => known !== undefined) ?? ++rounds;
    for (const id of answered) if (!fixFor.has(id)) fixFor.set(id, { round, request: request.id });
    return round;
  }

  function roundFor(request: BoardEvent): number {
    const cause = request.cause;
    if (cause !== undefined && loaded.has(cause)) {
      const superseded = roundOf.get(cause);
      if (superseded !== undefined) return superseded;
      const finding = findings.get(cause);
      return finding === undefined ? 0 : fixRound(siblingsOf(finding), request);
    }
    if (sinceRequest.length > 0) return fixRound(sinceRequest, request);
    return latestRequest === undefined ? 0 : (roundOf.get(latestRequest) ?? 0);
  }

  for (const event of events) {
    if (isRequest(event)) {
      roundOf.set(event.id, roundFor(event));
      latestRequest = event.id;
      sinceRequest = [];
    } else if (event.type === "review_verdict") {
      const round = event.cause === undefined ? undefined : roundOf.get(event.cause);
      if (round !== undefined) answers.set(round, [...(answers.get(round) ?? []), event]);
      if (event.verdict === "findings") {
        findings.set(event.id, event);
        sinceRequest.push(event.id);
      }
    }
  }

  const verdictFor = new Map<string, string>();
  for (const [findingId, fix] of fixFor) {
    const candidates = answers.get(fix.round) ?? [];
    const author = findings.get(findingId)?.author;
    const match = candidates.find((item) => item.author === author) ?? candidates[0];
    if (match !== undefined) verdictFor.set(findingId, match.id);
  }
  return { roundOf, fixFor, verdictFor };
}
