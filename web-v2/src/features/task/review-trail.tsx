import { AgentName } from "../../components/ui/agent-name";
import { useMemo, type ReactElement, type ReactNode } from "react";
import "./review-trail.css";
import type { LandingStatus, ReviewOutcome, ReviewTrail, ReviewTrailLanding, ReviewTrailRound } from "./api-types";
import { useMilestoneHref } from "./entries";
import { excerptLabel } from "./from-api";
import type { Entry, Story } from "./story-model";
import type { BoardEvent } from "./types";

const OUTCOME_LABEL: Record<ReviewOutcome, string> = {
  pending: "Awaiting verdict",
  superseded: "Superseded",
  findings: "Findings",
  pass: "Passed",
  accepted: "Pass accepted",
};

const LANDING_LABEL: Record<LandingStatus, string> = {
  exact: "Reviewed commit in recorded merge history.",
  equivalent: "Equivalent change verified.",
  unknown: "Landing not verified.",
  not_recorded: "No merge recorded.",
};

const REVIEW_STAGES: ReadonlySet<string> = new Set(["review", "findings", "fix", "verdict"]);

function entryEvents(entry: Entry): BoardEvent[] {
  switch (entry.type) {
    case "message":
    case "finding":
    case "verdict":
      return [entry.event, ...entry.replies];
    case "question":
      return [entry.question, ...(entry.answer === undefined ? [] : [entry.answer]), ...entry.replies];
    case "chatter":
      return entry.events;
  }
}

/** The milestone anchor that holds each loaded event, so a trail row can link to it in the timeline. */
export function eventAnchors(story: Story): ReadonlyMap<string, string> {
  const anchors = new Map<string, string>();
  for (const group of story.groups) {
    for (const entry of group.entries) for (const event of entryEvents(entry)) anchors.set(event.id, group.anchor);
  }
  return anchors;
}

/** Where older rounds start: the first loaded review milestone, if any. */
function timelineStart(story: Story): string | undefined {
  return story.groups.find((group) => REVIEW_STAGES.has(group.stage))?.anchor;
}

/** A commit shown short in mono, with the full value as its title. Legacy short ids stay as served. */
function Sha({ value }: { value: string }): ReactElement {
  return (
    <span className="task-mono" title={value}>
      {value.slice(0, 7)}
    </span>
  );
}

interface Linker {
  /** A link to the milestone holding `eventId`, or the plain content when that event is not loaded. */
  (eventId: string | null, content: ReactNode, label?: string): ReactNode;
}

function useLinker(taskId: string, anchors: ReadonlyMap<string, string>): Linker {
  const href = useMilestoneHref();
  return (eventId, content, label) => {
    const anchor = eventId === null ? undefined : anchors.get(eventId);
    if (anchor === undefined) return content;
    return (
      <a className="task-trail-link" href={href(taskId, anchor)} aria-label={label}>
        {content}
      </a>
    );
  };
}

function Fix({ round, link }: { round: ReviewTrailRound; link: Linker }): ReactElement {
  if (round.fix_commit === null) return <span className="task-trail-fix task-muted">No fix submitted yet</span>;
  return (
    <span className="task-trail-fix">
      Fix submitted {link(round.fix_request_event_id, <Sha value={round.fix_commit} />, `Fix submitted on ${round.fix_commit.slice(0, 7)}`)}
    </span>
  );
}

function Round({ round, number, link }: { round: ReviewTrailRound; number: number | null; link: Linker }): ReactElement {
  const label = OUTCOME_LABEL[round.outcome];
  const findings = round.outcome === "findings";
  const short = round.requested_commit.slice(0, 7);
  return (
    <li className="task-trail-round" data-outcome={round.outcome}>
      <span className="task-trail-n">
        {number !== null && (
          <>
            <span className="sr-only">Round </span>
            {number}
          </>
        )}
      </span>
      <div className="task-trail-main">
        <div className="task-trail-line">
          <span className="task-trail-commit">
            {link(round.request_event_id, <Sha value={round.requested_commit} />, `${number === null ? "Review" : `Round ${number}`} request on ${short}`)}
          </span>
          <span className="task-trail-outcome" data-tone={round.outcome === "pass" || round.outcome === "accepted" ? "pass" : undefined}>
            {link(round.outcome_event_id, label)}
          </span>
          {round.reviewer !== null && <AgentName name={round.reviewer} className="task-trail-who" />}
        </div>
        {findings && round.findings_excerpt !== null && <p className="task-trail-excerpt">{excerptLabel(round.findings_excerpt)}</p>}
        {findings && <Fix round={round} link={link} />}
      </div>
    </li>
  );
}

function Landing({ landing, link }: { landing: ReviewTrailLanding; link: Linker }): ReactElement {
  const { reviewed_commit: reviewed, merged_commit: merged } = landing;
  const verified = landing.status === "exact" || landing.status === "equivalent";
  return (
    <p className="task-trail-landing" role="note" aria-label="Landing" data-status={landing.status}>
      <span className={verified ? "task-dot task-dot-pass" : "task-dot"} aria-hidden="true" />
      <span className="task-trail-landing-body">
        <span className="task-trail-verdict">{LANDING_LABEL[landing.status]}</span>
        {reviewed !== null && (
          <span className="task-trail-fact">
            {link(landing.pass_event_id, <>Passed <Sha value={reviewed} /></>, `Passed ${reviewed.slice(0, 7)}`)}
          </span>
        )}
        {merged !== null && (
          <span className="task-trail-fact">
            {link(landing.close_event_id, <>Merged <Sha value={merged} /></>, `Merged ${merged.slice(0, 7)}`)}
          </span>
        )}
        {merged === null && landing.close_event_id !== null && <span className="task-trail-fact">{link(landing.close_event_id, "Closed")}</span>}
      </span>
    </p>
  );
}

export interface ReviewTrailProps {
  taskId: string;
  trail: ReviewTrail | null;
  story: Story;
}

/**
 * What each review caught, which commit fixed it, the pass on the exact commit and whether it landed,
 * from the served trail. Every event it names links to the milestone holding it. Nothing without rounds.
 */
export function ReviewTrailBlock({ taskId, trail, story }: ReviewTrailProps): ReactElement | null {
  const anchors = useMemo(() => eventAnchors(story), [story]);
  const link = useLinker(taskId, anchors);
  const href = useMilestoneHref();
  if (trail === null || trail.rounds.length === 0) return null;
  const start = timelineStart(story);
  return (
    <section className="task-trail" aria-labelledby="task-trail-heading">
      <h3 id="task-trail-heading" className="task-trail-h">
        Review trail
      </h3>
      {trail.truncated && (
        <p className="task-trail-more">
          Latest {trail.rounds.length} rounds.{" "}
          {start === undefined ? "Older review rounds are not loaded." : <a className="task-trail-link" href={href(taskId, start)}>Older rounds in the timeline</a>}
        </p>
      )}
      {/* The markers are removed in CSS; Safari then drops the list role unless it is explicit. */}
      <ol className="task-trail-rounds" role="list" aria-label="Review rounds">
        {trail.rounds.map((round, index) => (
          <Round key={`${index}-${round.request_event_id}`} round={round} number={trail.truncated ? null : index + 1} link={link} />
        ))}
      </ol>
      <Landing landing={trail.landing} link={link} />
    </section>
  );
}
