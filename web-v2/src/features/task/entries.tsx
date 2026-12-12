import { BoardText } from "../../components/ui/board-text";
import { AgentName } from "../../components/ui/agent-name";
import { createContext, useContext, type ReactElement } from "react";
import { AttachmentList } from "./attachments";
import { formatClock } from "./format";
import { Chevron, Tick } from "./icons";
import { Message, Person, RichText } from "./message";
import { taskHref } from "./route";
import { isCloseWithoutMerge, type Entry } from "./story-model";
import type { BoardEvent, Counts, EventType } from "./types";

/**
 * True when the story is mounted by the shell: every same-task link (milestone permalinks and the
 * cross-references between findings, fix rounds and verdicts) is then fragment-only, so the browser resolves
 * it against the current URL and keeps the board, space and query. Native link actions (new tab, copy link,
 * repeated click scrolling and focus) all work. Standalone pages keep the full task path.
 */
export const FragmentLinks = createContext(false);

/** The one href resolver for a link to a milestone of the task on screen. */
export function useMilestoneHref(): (taskId: string, anchor: string) => string {
  const fragment = useContext(FragmentLinks);
  return fragment ? (_taskId, anchor) => `#${anchor}` : taskHref;
}

export interface EntryContext {
  taskId: string;
  liveIds: ReadonlySet<string>;
  timeZone?: string;
}

function CountsLine({ counts, tone }: { counts: Counts; tone: "find" | "pass" }): ReactElement {
  const levels = (["p0", "p1", "p2"] as const).filter((level) => counts[level] !== undefined);
  return (
    <>
      {levels.map((level) => (
        <span key={level} className="task-count" data-tone={tone}>
          <b>{counts[level]}</b> {level.toUpperCase()}
        </span>
      ))}
    </>
  );
}

function Replies({ events, ctx }: { events: BoardEvent[]; ctx: EntryContext }): ReactElement | null {
  if (events.length === 0) return null;
  return (
    <div className="task-replies">
      {events.map((event) => (
        <Message key={event.id} event={event} verb="replied" live={ctx.liveIds.has(event.id)} timeZone={ctx.timeZone} reply />
      ))}
    </div>
  );
}

function Verdict({ entry, ctx }: { entry: Extract<Entry, { type: "finding" | "verdict" }>; ctx: EntryContext }): ReactElement {
  const event = entry.event;
  const pass = entry.type === "verdict";
  const links = entry.type === "finding" ? entry : undefined;
  const milestoneHref = useMilestoneHref();
  return (
    <article className="task-card task-verdict" aria-label={`${pass ? "Verdict" : "Findings"} from ${event.author}`}>
      <div className="task-card-head">
        <Person name={event.author} size="sm" />
        <AgentName name={event.author} header />
        <time className="task-time" dateTime={event.at}>
          {formatClock(event.at, ctx.timeZone)}
        </time>
      </div>
      <p className="task-verdict-line">
        <span className="task-status" data-tone={pass ? "pass" : "find"}>
          {pass ? <Tick className="task-icon" /> : <span className="task-dot task-dot-find" aria-hidden="true" />}
          {pass ? "Pass" : "Findings"}
        </span>
        {event.counts !== undefined && <CountsLine counts={event.counts} tone={pass ? "pass" : "find"} />}
        {event.tests?.note !== undefined && <span className="task-count"><BoardText text={event.tests.note} /></span>}
      </p>
      <p className="task-text">
        <RichText text={event.text} />
        {event.location !== undefined && <span className="task-loc">{event.location}</span>}
      </p>
      <AttachmentList files={event.attachments} />
      {links !== undefined && (links.fix !== undefined || links.verdict !== undefined) && (
        <p className="task-links">
          {links.fix !== undefined && (
            <a href={milestoneHref(ctx.taskId, links.fix.anchor)}>
              Fix round {links.fix.round} <span className="task-sha">{links.fix.sha}</span>
            </a>
          )}
          {links.verdict !== undefined && (
            <a href={milestoneHref(ctx.taskId, links.verdict.anchor)}>
              {links.verdict.event.verdict === "findings" ? "Findings on" : "Passed on"} <span className="task-sha">{links.verdict.event.sha}</span>
            </a>
          )}
        </p>
      )}
      <Replies events={entry.replies} ctx={ctx} />
    </article>
  );
}

function Question({ entry, ctx }: { entry: Extract<Entry, { type: "question" }>; ctx: EntryContext }): ReactElement {
  const { question, answer } = entry;
  return (
    <article className="task-card task-question" aria-label={`Question ${question.ref ?? question.id}`}>
      <Message event={question} verb="asked" live={ctx.liveIds.has(question.id)} timeZone={ctx.timeZone} />
      {answer !== undefined && (
        <div className="task-answer">
          <Message event={answer} verb="answered" live={ctx.liveIds.has(answer.id)} timeZone={ctx.timeZone} reply />
        </div>
      )}
      <Replies events={entry.replies} ctx={ctx} />
    </article>
  );
}

const VERBS: Partial<Record<EventType, string>> = {
  created: "created the task, lead",
  claim: "claimed",
  review_request: "asked for review",
  fix_ready: "sent a fix",
  pr: "lead",
  merge: "merged",
};

export function verbOf(event: BoardEvent): string | undefined {
  return isCloseWithoutMerge(event) ? "closed" : VERBS[event.type];
}

export function EntryView({ entry, ctx }: { entry: Entry; ctx: EntryContext }): ReactElement {
  switch (entry.type) {
    case "message":
      return (
        <Message event={entry.event} verb={verbOf(entry.event)} live={ctx.liveIds.has(entry.event.id)} timeZone={ctx.timeZone}>
          <Replies events={entry.replies} ctx={ctx} />
        </Message>
      );
    case "question":
      return <Question entry={entry} ctx={ctx} />;
    case "finding":
    case "verdict":
      return <Verdict entry={entry} ctx={ctx} />;
    case "chatter":
      return (
        <details className="task-chatter">
          <summary>
            <Chevron className="task-chev" />
            <span>
              {entry.count} status {entry.count === 1 ? "line" : "lines"}: {entry.summary}
            </span>
          </summary>
        </details>
      );
  }
}
