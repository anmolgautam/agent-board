import { useClampEnd } from "../../components/clamp-end";
import { markdownLabel, SafeLink } from "../../components/markdown";
import { AgentName } from "../../components/ui/agent-name";
import { BoardText } from "../../components/ui/board-text";
import { CommitId } from "../../components/ui/commit-id";
import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactElement, type ReactNode, type RefObject } from "react";
import { WordReveal } from "../../components/word-reveal";
import { ellipsize } from "../../lib/utils";
import { useBody } from "./body";
import { briefLines, FOLD_LINES, renderedLines } from "./brief";
import { useClipped } from "./clip";
import { formatClock } from "./format";
import { Chevron, Tick } from "./icons";
import { Message, Person } from "./message";
import { taskHref } from "./route";
import { isCloseWithoutMerge, statusLabel, type Entry } from "./story-model";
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
  /** The milestone anchor from the deep link, if any. */
  target?: string | null;
  /** An event to bring into view, such as the source of a file picked in the rail. A new object each time. */
  reveal?: { id: string } | null;
}

/** How long a live reveal runs: 30 ms a word, 1.5 s at most (`revealCount`). */
function revealMs(text: string): number {
  const words = text.split(/\s+/).filter((word) => word.length > 0).length;
  return Math.min(30 * words, 1500);
}

function prefersReducedMotion(): boolean {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Collapses whitespace, so words compare the same however they wrap. */
const wordsOf = (text: string) => text.split(/\s+/).filter((word) => word.length > 0).join(" ");

/**
 * True when the body renderer showed `text` as one plain paragraph of exactly its own words: no link,
 * code, heading, quote, list or break, and no decoded entity. Only then does a word-by-word reveal
 * of the raw text look the same as the rendered body it hands over to.
 */
function readsAsWords(rendered: HTMLElement, text: string): boolean {
  // A paragraph's closing stops sit in their own span (for line clamps); they are still its plain words.
  const elements = [...rendered.querySelectorAll("*")].filter((element) => !element.matches(".markdown-stop"));
  const plain = elements.every((element) => (element.tagName === "P" || element.tagName === "DIV") && !element.matches("p[class]"));
  return plain && elements.filter((element) => element.tagName === "P").length <= 1 && wordsOf(rendered.textContent ?? "") === wordsOf(text);
}

/**
 * A live post reveals word by word, then hands its text to the body renderer: when the reveal ends,
 * when the reader skips it, or at once under reduced motion. Before the first paint, the body renders
 * once, hidden: a post the renderer would format (`readsAsWords` is false) shows formatted at once.
 */
function LiveBody({ event }: { event: BoardEvent }): ReactNode {
  const render = useBody();
  const [mode, setMode] = useState<"check" | "reveal" | "done">(() => (prefersReducedMotion() ? "done" : "check"));
  const done = mode === "done";
  const ref = useRef<HTMLDivElement>(null);
  const check = useRef<HTMLDivElement>(null);
  const focused = useRef(false);
  useLayoutEffect(() => {
    if (mode === "check" && check.current) setMode(readsAsWords(check.current, event.text) ? "reveal" : "done");
  }, [mode, event.text]);
  useEffect(() => {
    if (mode !== "reveal") return;
    const timer = window.setTimeout(() => {
      focused.current = ref.current?.contains(document.activeElement) ?? false;
      setMode("done");
    }, revealMs(event.text));
    return () => window.clearTimeout(timer);
  }, [mode, event.text]);
  useEffect(() => {
    if (done && focused.current) ref.current?.focus();
  }, [done]);
  if (done) {
    return (
      <div ref={ref} tabIndex={-1} className="task-live">
        {render(event.text)}
      </div>
    );
  }
  if (mode === "check") {
    return (
      <div ref={ref} className="task-live">
        <div ref={check} hidden>
          {render(event.text)}
        </div>
      </div>
    );
  }
  const skip = () => {
    focused.current = ref.current?.contains(document.activeElement) ?? false;
    setMode("done");
  };
  return (
    <div ref={ref} className="task-live" onClick={skip} onKeyDown={(key) => key.key !== "Tab" && skip()}>
      <WordReveal text={event.text} names={event.namedAgents} live />
    </div>
  );
}

/** An event's body block: a live post reveals first; everything renders through the body renderer. */
function useEventBody(event: BoardEvent, ctx: EntryContext): ReactNode {
  const render = useBody();
  if (ctx.liveIds.has(event.id)) return <LiveBody key={event.id} event={event} />;
  return render(event.text);
}

function CountsLine({ counts }: { counts: Counts }): ReactElement {
  const levels = (["p0", "p1", "p2"] as const).filter((level) => counts[level] !== undefined);
  return (
    <>
      {levels.map((level) => (
        <span key={level} className="task-count">
          <b>{counts[level]}</b> {level.toUpperCase()}
        </span>
      ))}
    </>
  );
}

function Reply({ event, ctx }: { event: BoardEvent; ctx: EntryContext }): ReactElement {
  return <Message event={event} body={useEventBody(event, ctx)} verb="replied" live={ctx.liveIds.has(event.id)} timeZone={ctx.timeZone} reply />;
}

function Replies({ events, ctx }: { events: BoardEvent[]; ctx: EntryContext }): ReactElement | null {
  if (events.length === 0) return null;
  return (
    <div className="task-replies">
      {events.map((event) => (
        <Reply key={event.id} event={event} ctx={ctx} />
      ))}
    </div>
  );
}

function Verdict({ entry, ctx }: { entry: Extract<Entry, { type: "finding" | "verdict" }>; ctx: EntryContext }): ReactElement {
  const event = entry.event;
  const pass = entry.type === "verdict";
  const links = entry.type === "finding" ? entry : undefined;
  const milestoneHref = useMilestoneHref();
  const tag = (
    <>
      <span className="task-tag" data-tone={pass ? "pass" : "find"}>
        {pass ? <Tick className="task-icon" /> : <span className="task-dot task-dot-find" aria-hidden="true" />}
        {pass ? "Passed" : "Findings"}
      </span>
      {event.counts !== undefined && <CountsLine counts={event.counts} />}
      {event.sha !== undefined && <CommitId sha={event.sha} words className="task-sha" />}
    </>
  );
  return (
    <article className="task-entry" aria-label={`${pass ? "Verdict" : "Findings"} from ${event.author}`}>
      <Message event={event} body={useEventBody(event, ctx)} tag={tag} live={ctx.liveIds.has(event.id)} timeZone={ctx.timeZone}>
        {event.location !== undefined && <p className="task-loc">{event.location}</p>}
        {links !== undefined && (links.fix !== undefined || links.verdict !== undefined) && (
          <p className="task-links">
            {links.fix !== undefined && (
              <span>
                <a href={milestoneHref(ctx.taskId, links.fix.anchor)}>Fix round {links.fix.round}</a> <CommitId sha={links.fix.sha} words className="task-sha" />
              </span>
            )}
            {links.verdict !== undefined && (
              <span>
                <a href={milestoneHref(ctx.taskId, links.verdict.anchor)} aria-label={links.verdict.event.sha === undefined ? undefined : `${links.verdict.event.verdict === "findings" ? "Findings on" : "Passed on"} ${links.verdict.event.sha.slice(0, 7)}`}>{links.verdict.event.verdict === "findings" ? "Findings on" : "Passed on"}</a>
                {links.verdict.event.sha === undefined ? null : <> <CommitId sha={links.verdict.event.sha} words className="task-sha" /></>}
              </span>
            )}
          </p>
        )}
        <Replies events={entry.replies} ctx={ctx} />
      </Message>
    </article>
  );
}

function Question({ entry, ctx }: { entry: Extract<Entry, { type: "question" }>; ctx: EntryContext }): ReactElement {
  const { question, answer } = entry;
  return (
    <article className="task-entry" aria-label={`Question ${question.ref ?? question.id}`}>
      <Message
        event={question}
        body={useEventBody(question, ctx)}
        verb={question.toOwner === true ? "asked you" : "asked"}
        tag={question.ref === undefined ? undefined : <span className="task-ref">{question.ref}</span>}
        live={ctx.liveIds.has(question.id)}
        timeZone={ctx.timeZone}
      >
        {answer !== undefined && (
          <div className="task-answer">
            <Answer event={answer} ctx={ctx} />
          </div>
        )}
        <Replies events={entry.replies} ctx={ctx} />
      </Message>
    </article>
  );
}

/** The first line of a parent's text, for a reply shown without it. */
function contextOf(text: string): string {
  const line = markdownLabel(text.split("\n").find((part) => part.trim() !== "") ?? "");
  return line.length > 140 ? ellipsize(line.slice(0, 139)) : line;
}

/**
 * A reply or answer whose parent is folded: one context line naming the parent, then the reply.
 * `continued` replies follow another reply to the same parent and share its context line.
 */
export function LoneReply({ event, parent, answer, continued = false, ctx }: { event: BoardEvent; parent: BoardEvent; answer: boolean; continued?: boolean; ctx: EntryContext }): ReactElement {
  return (
    <div className="task-lone" data-continued={continued || undefined}>
      {!continued && (
        <p className="task-context">
          <span>{answer ? "Answer to" : "Reply to"}</span> <AgentName name={parent.author} />
          <span className="task-context-text">{contextOf(parent.text)}</span>
        </p>
      )}
      <Message event={event} body={useEventBody(event, ctx)} verb={answer ? "answered" : "replied"} live={ctx.liveIds.has(event.id)} timeZone={ctx.timeZone} reply />
    </div>
  );
}

function Answer({ event, ctx }: { event: BoardEvent; ctx: EntryContext }): ReactElement {
  return <Message event={event} body={useEventBody(event, ctx)} verb="answered" live={ctx.liveIds.has(event.id)} timeZone={ctx.timeZone} reply />;
}

const VERBS: Partial<Record<EventType, string>> = {
  created: "created the task, lead",
  claim: "claimed",
  review_request: "asked for review",
  fix_ready: "sent a fix",
  pr: "opened a pull request",
  merge: "merged",
};

export function verbOf(event: BoardEvent): string | undefined {
  return isCloseWithoutMerge(event) ? "closed" : VERBS[event.type];
}

const URL_ONLY = /^https?:\/\/\S+$/;
const PULL = /\/pull\/(\d+)/;

/**
 * True for an event whose text the board generated (a claim, an assignment, a review request, a PR,
 * a merge, a close, a cancellation or a review taken back). Those are one-line system rows; text an agent wrote keeps its
 * body block.
 */
export function isSystemEvent(event: BoardEvent): boolean {
  switch (event.type) {
    case "claim":
      return event.text === "Claimed the task." || event.namedAgents !== undefined;
    case "review_request":
      return event.text === "Sent for review.";
    case "pr":
      return event.text === "" || URL_ONLY.test(event.text);
    case "merge":
      return event.text === "Merged." || isCloseWithoutMerge(event);
    case "cancel":
      return event.text.startsWith("Cancelled");
    case "withdraw":
      return true;
    default:
      return false;
  }
}

function Reason({ text }: { text?: string }): ReactElement | null {
  if (text === undefined || text === "") return null;
  return (
    <span className="task-muted">
      : <BoardText text={text} />
    </span>
  );
}

function SystemText({ event }: { event: BoardEvent }): ReactElement {
  const sha = event.sha === undefined ? null : <CommitId sha={event.sha} words className="task-sha" />;
  switch (event.type) {
    case "claim": {
      if (event.namedAgents === undefined) return <>claimed it</>;
      const [builder, reviewer] = event.namedAgents;
      return (
        <>
          assigned {builder ? <AgentName name={builder} /> : "nobody"} to build, {reviewer ? <AgentName name={reviewer} /> : "nobody"} to review
        </>
      );
    }
    case "review_request":
      return <>asked for review on {sha}</>;
    case "pr": {
      const number = PULL.exec(event.text)?.[1];
      return (
        <>
          opened {number === undefined ? "a pull request" : <span className="task-mono"><SafeLink href={event.text}>#{number}</SafeLink></span>} on {sha}
        </>
      );
    }
    case "merge":
      return isCloseWithoutMerge(event) ? (
        <>
          closed it without merge
          <Reason text={event.reason} />
        </>
      ) : (
        <>merged {sha}</>
      );
    case "withdraw":
      return (
        <>
          took the review of {sha} back
          <Reason text={event.reason} />
        </>
      );
    default:
      return (
        <>
          cancelled it
          <Reason text={event.reason} />
        </>
      );
  }
}

/** A board-generated event as one line: avatar, name, what happened, time. */
function SystemRow({ event, replies, ctx }: { event: BoardEvent; replies: BoardEvent[]; ctx: EntryContext }): ReactElement {
  return (
    <div className="task-sys-wrap">
      <p className="task-sys" data-row="" data-event={event.id}>
        <Person name={event.author} size="sm" />
        <span className="task-sys-text">
          <AgentName name={event.author} /> <SystemText event={event} />
        </span>
        <time className="task-mono" dateTime={event.at}>
          {formatClock(event.at, ctx.timeZone)}
        </time>
      </p>
      <Replies events={replies} ctx={ctx} />
    </div>
  );
}

/** A status line (a pickup, a state change): who, what, when, on one line. */
function StatusRow({ event, ctx }: { event: BoardEvent; ctx: EntryContext }): ReactElement {
  return (
    <p className="task-sys" data-row="" data-event={event.id}>
      <Person name={event.author} size="sm" />
      <span className="task-sys-text">
        <AgentName name={event.author} /> <span className="task-muted">{statusLabel(event)}</span>
      </span>
      <time className="task-mono" dateTime={event.at}>
        {formatClock(event.at, ctx.timeZone)}
      </time>
    </p>
  );
}

/**
 * The brief's rendered line count at its reading width, rechecked when a resize changes the wrap.
 * It counts text lines with the clamp lifted for the measurement (`data-measure`): a browser lays out
 * no lines after a clamp that falls inside a block, and block margins are not lines. Without line
 * boxes to count, it falls back to the height in lines, then to the source estimate.
 */
function useBriefLines(ref: RefObject<HTMLDivElement | null>, text: string): number {
  const [measured, setMeasured] = useState<{ text: string; lines: number } | null>(null);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => {
      const line = Number.parseFloat(getComputedStyle(element).lineHeight);
      if (!(line > 0)) return;
      // Lifted and restored in one task, before paint: the box never shows unclamped.
      element.setAttribute("data-measure", "");
      const counted = renderedLines(element);
      const height = element.scrollHeight;
      element.removeAttribute("data-measure");
      const lines = counted > 0 ? counted : Math.round(height / line);
      if (lines === 0) return;
      setMeasured((last) => (last?.text === text && last.lines === lines ? last : { text, lines }));
    };
    measure();
    if (typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref, text]);
  return measured?.text === text ? measured.lines : briefLines(text).lines;
}

/**
 * The brief folds past eight rendered lines; the `#m-brief` deep link opens it unfolded. Folded, the
 * one rendered body is clipped to eight whole lines (CSS line clamp, with an ellipsis), so every
 * visible link is the full brief's own link. What lies below the clip is inert until shown.
 */
function BriefBody({ event, ctx }: { event: BoardEvent; ctx: EntryContext }): ReactElement {
  const body = useEventBody(event, ctx);
  const ref = useRef<HTMLDivElement>(null);
  const lines = useBriefLines(ref, event.text);
  const fold = lines > FOLD_LINES;
  const deepLinked = ctx.target === "m-brief";
  const [open, setOpen] = useState(deepLinked);
  useEffect(() => {
    if (deepLinked) setOpen(true);
  }, [deepLinked]);
  const id = `brief-${event.id}`;
  const shown = open || !fold;
  useClipped(ref, !shown, event.text);
  useClampEnd(ref, !shown, event.text);
  return (
    <div className="task-brief">
      <div ref={ref} id={id} className="task-fold" data-open={shown}>
        {body}
      </div>
      {fold && (
        <button type="button" className="task-unfold" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          <span>{open ? "Fold brief" : "Show full brief"}</span>
          <span className="task-mono">{lines === 1 ? "1 line" : `${lines} lines`}</span>
        </button>
      )}
    </div>
  );
}

function PlainMessage({ entry, ctx }: { entry: Extract<Entry, { type: "message" }>; ctx: EntryContext }): ReactElement {
  const event = entry.event;
  const body = useEventBody(event, ctx);
  const brief = event.type === "created";
  return (
    <Message
      event={event}
      body={brief ? <BriefBody event={event} ctx={ctx} /> : body}
      verb={brief || event.type === "post" ? undefined : verbOf(event)}
      live={ctx.liveIds.has(event.id)}
      timeZone={ctx.timeZone}
    >
      <Replies events={entry.replies} ctx={ctx} />
    </Message>
  );
}

export function EntryView({ entry, ctx }: { entry: Entry; ctx: EntryContext }): ReactElement {
  switch (entry.type) {
    case "message":
      return isSystemEvent(entry.event) ? <SystemRow event={entry.event} replies={entry.replies} ctx={ctx} /> : <PlainMessage entry={entry} ctx={ctx} />;
    case "question":
      return <Question entry={entry} ctx={ctx} />;
    case "finding":
    case "verdict":
      return <Verdict entry={entry} ctx={ctx} />;
    case "chatter":
      if (entry.events.length === 1) return <StatusRow event={entry.events[0]} ctx={ctx} />;
      return (
        <details className="task-chatter" data-row="">
          <summary>
            <Chevron className="task-icon task-chev" />
            <span>
              {entry.count} status lines: {entry.summary}
            </span>
          </summary>
          <div className="task-chatter-rows">
            {entry.events.map((event) => (
              <StatusRow key={event.id} event={event} ctx={ctx} />
            ))}
          </div>
        </details>
      );
  }
}
