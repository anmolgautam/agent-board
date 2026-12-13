import {
  useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FocusEvent, type ReactElement, type ReactNode,
} from "react";
import { Link } from "../../app/router";
import { Markdown } from "../../components/markdown";
import { Avatar } from "../../components/ui/avatar";
import type { PublicEvent } from "../../data";
import { ActivityIcon, type ActivityIconName } from "./icons";
import { KeepScroll, scrollerOf } from "./keep-scroll";
import {
  ageLabel, buildTimeline, eventLine, factsOf, isOpen, keepKeys, toggleGroup,
  type ActivityChapter, type ActivityGroup, type ActivityTask,
} from "./timeline";
import "./activity.css";

export interface ActivityTimelineProps {
  /** Every loaded page merged newest first (see `mergePages`); `null` while the first page loads. */
  events: readonly PublicEvent[] | null;
  /** The clock for chapters and ages, in ms. The caller ticks it. */
  now: number;
  /** The server has an older page (a next cursor). */
  hasMore: boolean;
  /** The feed stopped at its cap: older events exist but are not read here. The end note says how many are shown. */
  capped?: boolean;
  loadingOlder?: boolean;
  olderFailed?: boolean;
  /**
   * Fetch the next older page. Called at most once per page, and only from the reader: a scroll that brings the end
   * into view, or the button. A page that arrives with the end still on screen does not chain another request.
   */
  onLoadOlder: () => void;
  /** A line above the chapters, such as the stale-feed notice. */
  notice?: ReactNode;
  /** The row glyph (the five-dot story line) for an ordinary task. Discussions, Stuck, owner-next and cancelled tasks use their own icon. */
  leading?: (task: ActivityTask) => ReactNode;
}

type Mark = "glyph" | "talk" | "stuck" | "owner" | "cancelled" | "board";

const MARK_ICON: Partial<Record<Mark, ActivityIconName>> = {
  talk: "talk", stuck: "stuck", owner: "owner", cancelled: "cancelled", board: "board",
};

/** Words for screen readers where the icon carries meaning. The Board group's title already says what it is. */
const MARK_LABEL: Partial<Record<Mark, string>> = {
  talk: "Discussion", stuck: "Stuck", owner: "Needs you", cancelled: "Cancelled",
};

/** The most events the feed shows; the end note then says how many it shows. */
export const FEED_CAP = 1000;

/** Rows an opened run shows at first, and adds per "Show more". */
const OPEN_STEP = 50;

/**
 * The mark comes from the task's current facts only. Without them it stays neutral: an old ask may be answered.
 * Owner-next is the open owner decision alone (never the task state), and wins over Stuck and discussion, in the
 * lane's group order.
 */
function markOf(group: ActivityGroup, task: ActivityTask | undefined): Mark {
  if (group.taskId === null) return "board";
  if (task === undefined) return "glyph";
  if (task.owner_next) return "owner";
  if (task.state === "stale") return "stuck";
  if (task.task_group === "discussion") return "talk";
  if (task.state === "cancelled") return "cancelled";
  return "glyph";
}

interface EventRowProps {
  event: PublicEvent;
  now: number;
  discussion: boolean;
}

function EventRow({ event, now, discussion }: EventRowProps): ReactElement {
  const line = eventLine(event, { discussion });
  const verb = event.author === null ? line.verb.charAt(0).toUpperCase() + line.verb.slice(1) : line.verb;
  return (
    <li className="a-ev" data-anchor={event.id} tabIndex={-1}>
      {event.author === null ? (
        <span className="av a-av a-av-sys" aria-hidden="true"><ActivityIcon name="board" /></span>
      ) : (
        <Avatar name={event.author} className="a-av" />
      )}
      <span className="a-line">
        {event.author === null ? null : <><b>{event.author}</b> </>}
        {verb}
        {line.sha === null ? null : <> <span className="a-sha mono">{line.sha}</span></>}
      </span>
      <time className="a-age mono" dateTime={event.created_at}>{ageLabel(event.created_at, now)}</time>
      {line.text === null ? null : <div className="a-snip"><Markdown text={line.text} clamp={2} /></div>}
    </li>
  );
}

interface GroupProps {
  group: ActivityGroup;
  task: ActivityTask | undefined;
  open: boolean;
  onToggle: (group: ActivityGroup) => void;
  now: number;
  leading?: (task: ActivityTask) => ReactNode;
}

function Group({ group, task, open, onToggle, now, leading }: GroupProps): ReactElement {
  const listId = useId();
  const article = useRef<HTMLElement>(null);
  const focusRow = useRef<string | null>(null);
  // The oldest revealed event, by id: a live post joining the run on top does not push a revealed row out.
  const [revealed, setRevealed] = useState<string | null>(null);
  const mark = markOf(group, task);
  const icon = MARK_ICON[mark];
  const label = MARK_LABEL[mark];
  const count = group.events.length;
  // The rows the last render showed: when a refresh drops the oldest revealed event off the loaded window, every
  // row that was shown and is still loaded stays shown (and keeps any focus inside it).
  const lastShown = useRef<ReadonlySet<string>>(new Set());
  let pinned = revealed === null ? -1 : group.events.findIndex((event) => event.id === revealed);
  if (pinned < 0 && open && revealed !== null) {
    for (let i = count - 1; i >= 0 && pinned < 0; i -= 1) if (lastShown.current.has(group.events[i]?.id ?? "")) pinned = i;
  }
  const end = pinned >= 0 ? pinned + 1 : Math.min(OPEN_STEP, count);
  const shown = open ? group.events.slice(0, end) : group.events.slice(0, 1);
  const rest = open ? Math.min(OPEN_STEP, count - shown.length) : 0;

  useLayoutEffect(() => {
    lastShown.current = new Set(open ? shown.map((event) => event.id) : []);
  });

  useLayoutEffect(() => {
    if (!open) {
      if (revealed !== null) setRevealed(null);
      return;
    }
    const boundary = group.events[end - 1]?.id ?? null;
    if (boundary !== revealed) setRevealed(boundary);
  }, [open, revealed, end, group.events]);

  useLayoutEffect(() => {
    const id = focusRow.current;
    if (id === null || article.current === null) return;
    focusRow.current = null;
    [...article.current.querySelectorAll<HTMLElement>("[data-anchor]")].find((row) => row.dataset.anchor === id)?.focus();
  });

  const showMore = () => {
    const next = Math.min(end + OPEN_STEP, count);
    // The control goes away with the last batch; focus moves to the first row it revealed.
    if (next === count) focusRow.current = group.events[end]?.id ?? null;
    setRevealed(group.events[next - 1]?.id ?? null);
  };
  const title = task !== undefined && task.title.trim() !== "" ? task.title : (group.taskId ?? "Board");
  let lead: ReactNode = <span className="a-blank" />;
  if (icon !== undefined) lead = <ActivityIcon name={icon} />;
  else if (task !== undefined && leading !== undefined) lead = leading(task);
  return (
    <article ref={article} className={`a-group a-${mark}`} data-anchor-group={group.key}>
      <header className="a-head">
        <span className="a-lead" data-mark={mark}>{lead}{label === undefined ? null : <span className="sr-only">{label}</span>}</span>
        {group.taskId === null ? (
          <span className="a-title">Board</span>
        ) : (
          <Link className="a-title" to={{ view: "workspace", taskId: group.taskId }}>{title}</Link>
        )}
        <span className="a-id mono">{group.taskId !== null && title !== group.taskId ? group.taskId : null}</span>
        {count > 1 ? (
          <button type="button" className="a-more" aria-expanded={open} aria-controls={listId} onClick={() => onToggle(group)}>
            <span>{count} updates</span>
            <ActivityIcon name="down" className="a-chev" />
          </button>
        ) : null}
      </header>
      <ol className="a-evs" id={listId}>
        {shown.map((event) => <EventRow key={event.id} event={event} now={now} discussion={task?.task_group === "discussion"} />)}
      </ol>
      {rest > 0 ? (
        <button type="button" className="a-link a-show" onClick={showMore}>
          Show {rest} more
        </button>
      ) : null}
    </article>
  );
}

function Chapter({ chapter, children }: { chapter: ActivityChapter; children: ReactNode }): ReactElement {
  const headingId = useId();
  return (
    <section className="a-chapter" aria-labelledby={headingId}>
      <h2 className="a-h" id={headingId} tabIndex={-1}>
        {chapter.label}
        {chapter.detail === null ? null : <span className="a-h-detail mono">{chapter.detail}</span>}
      </h2>
      {children}
    </section>
  );
}

function Skeleton(): ReactElement {
  return (
    <div className="a-chapter" aria-hidden="true">
      <div className="a-skel a-skel-h" />
      {[0, 1, 2, 3].map((row) => (
        <div key={row} className="a-group">
          <div className="a-skel a-skel-title" />
          <div className="a-skel a-skel-line" />
        </div>
      ))}
    </div>
  );
}

interface EndProps {
  events: readonly PublicEvent[];
  hasMore: boolean;
  capped: boolean;
  loadingOlder: boolean;
  olderFailed: boolean;
  onLoadOlder: () => void;
}

/**
 * The list's end. A page is fetched only when the reader scrolls the end into view (or presses the button), never
 * because a page arrived with the end still on screen; so one long collapsed run cannot pull the whole history.
 * The button stays one element through loading and failure, so keyboard focus stays on it; the outcome is announced.
 */
function End({ events, hasMore, capped, loadingOlder, olderFailed, onLoadOlder }: EndProps): ReactElement {
  const sentinel = useRef<HTMLDivElement>(null);
  const note = useRef<HTMLParagraphElement>(null);
  const visible = useRef(false);
  const scrolled = useRef(false);
  const focused = useRef(false);
  const askedFor = useRef<readonly PublicEvent[] | null>(null);
  const wasLoading = useRef(loadingOlder);
  const [status, setStatus] = useState("");
  const ready = hasMore && !loadingOlder && !olderFailed;
  const canAsk = !loadingOlder && (hasMore || olderFailed);
  const latest = useRef({ events, ready, canAsk, onLoadOlder });

  useLayoutEffect(() => {
    latest.current = { events, ready, canAsk, onLoadOlder };
  });

  /** The one way a page is asked for, from a scroll or the button: once per page, however it is triggered. */
  const request = useCallback((manual: boolean) => {
    const state = latest.current;
    if (!(manual ? state.canAsk : state.ready) || askedFor.current === state.events) return;
    askedFor.current = state.events;
    scrolled.current = false;
    setStatus("Loading older activity.");
    state.onLoadOlder();
  }, []);

  useEffect(() => {
    const target = sentinel.current;
    if (target === null || typeof IntersectionObserver === "undefined") return undefined;
    const observer = new IntersectionObserver((entries) => {
      const now = entries.some((entry) => entry.isIntersecting);
      const entered = now && !visible.current;
      visible.current = now;
      if (entered && scrolled.current) request(false);
    }, { rootMargin: "0px 0px 600px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [request]);

  useEffect(() => {
    const target = sentinel.current;
    if (target === null) return undefined;
    const scroller = scrollerOf(target).target;
    const onScroll = () => {
      scrolled.current = true;
      if (visible.current) request(false);
    };
    scroller.addEventListener("scroll", onScroll, { passive: true });
    return () => scroller.removeEventListener("scroll", onScroll);
  }, [request]);

  // Every request changes the region before its outcome lands, so a repeated outcome is announced again.
  useEffect(() => {
    if (loadingOlder && !wasLoading.current) setStatus("Loading older activity.");
    if (wasLoading.current && !loadingOlder) setStatus(olderFailed ? "Could not load older activity." : "Older activity loaded.");
    wasLoading.current = loadingOlder;
  }, [loadingOlder, olderFailed]);

  // A failed page may be asked for again, by Retry.
  useEffect(() => {
    if (olderFailed && !loadingOlder) askedFor.current = null;
  }, [olderFailed, loadingOlder]);

  const showButton = hasMore || loadingOlder || olderFailed;
  useLayoutEffect(() => {
    if (showButton || !focused.current) return;
    focused.current = false;
    note.current?.focus();
  }, [showButton]);

  let label = "Load older activity";
  if (loadingOlder) label = "Loading older activity…";
  else if (olderFailed) label = "Retry";

  return (
    <div className="a-end">
      {showButton ? (
        <p className="a-end-note">
          {olderFailed && !loadingOlder ? "Older activity did not load. " : null}
          <button
            type="button"
            className="a-link"
            aria-disabled={loadingOlder || undefined}
            onFocus={() => { focused.current = true; }}
            onBlur={() => { focused.current = false; }}
            onClick={() => request(true)}
          >
            {label}
          </button>
        </p>
      ) : (
        <p ref={note} tabIndex={-1} className="a-end-note">{capped ? `Showing the newest ${events.length.toLocaleString("en-GB")} events.` : "No older activity."}</p>
      )}
      <p role="status" className="sr-only">{status}</p>
      <div ref={sentinel} className="a-sentinel" aria-hidden="true" />
    </div>
  );
}

/**
 * Keep keyboard focus inside Activity when a render removes the focused control (a refresh that ends a "Show more",
 * a stale line that clears, a group that leaves the window). Focus goes to the same group's disclosure, title or a
 * row, else to the first chapter heading. Controls that hand focus on themselves (the last batch, the end note) do so
 * first, in their own effects; focus that the reader moved elsewhere is left alone.
 */
function useKeepFocus() {
  const section = useRef<HTMLElement>(null);
  const last = useRef<{ element: HTMLElement; group: string | null } | null>(null);
  const onFocus = (event: FocusEvent<HTMLElement>) => {
    const element = event.target;
    last.current = { element, group: element.closest<HTMLElement>("[data-anchor-group]")?.dataset.anchorGroup ?? null };
  };
  // Focus moving to a real target is the reader's move; a removal blurs to nothing and is handled below.
  const onBlur = (event: FocusEvent<HTMLElement>) => {
    if (event.relatedTarget !== null) last.current = null;
  };
  useLayoutEffect(() => {
    const held = last.current;
    const root = section.current;
    if (held === null || held.element.isConnected || root === null) return;
    last.current = null;
    if (document.activeElement !== null && document.activeElement !== document.body) return;
    const group = held.group === null ? undefined : [...root.querySelectorAll<HTMLElement>("[data-anchor-group]")]
      .find((node) => node.dataset.anchorGroup === held.group);
    const target = group?.querySelector<HTMLElement>(".a-more") ?? group?.querySelector<HTMLElement>("a.a-title, [data-anchor]")
      ?? root.querySelector<HTMLElement>(".a-h");
    target?.focus();
  });
  return { section, onFocus, onBlur };
}

/**
 * The board's story, newest first: time chapters, then one group per run of a task's events. Presentational: the
 * caller loads pages and passes them merged. Task titles and marks come from the facts on the events; message
 * snippets render as Markdown, two lines. The row glyph plugs in through `leading`.
 */
export function ActivityTimeline({
  events, now, hasMore, capped = false, loadingOlder = false, olderFailed = false, onLoadOlder, notice, leading,
}: ActivityTimelineProps): ReactElement {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  // Group keys carried across renders, so a run that grows at either end keeps its DOM (and the reader's focus).
  const keys = useRef<ReadonlyMap<string, string>>(new Map());
  const chapters = useMemo(() => {
    if (events === null) return [];
    const kept = keepKeys(buildTimeline(events, now), keys.current);
    keys.current = kept.memory;
    return kept.chapters;
  }, [events, now]);
  // Each event carries its task's current facts; the newest loaded event speaks for the task.
  const tasks = useMemo(() => factsOf(events ?? []), [events]);
  const onToggle = (group: ActivityGroup) => setExpanded((current) => toggleGroup(group, current));
  const { section, onFocus, onBlur } = useKeepFocus();

  let body: ReactNode;
  if (events === null) body = <Skeleton />;
  else if (events.length === 0) body = <p className="a-empty">No activity yet.</p>;
  else {
    body = (
      <>
        <KeepScroll version={events}>
          {chapters.map((chapter) => (
            <Chapter key={chapter.key} chapter={chapter}>
              {chapter.groups.map((group) => (
                <Group
                  key={group.key}
                  group={group}
                  task={group.taskId === null ? undefined : tasks.get(group.taskId)}
                  open={isOpen(group, expanded)}
                  onToggle={onToggle}
                  now={now}
                  leading={leading}
                />
              ))}
            </Chapter>
          ))}
        </KeepScroll>
        <End events={events} hasMore={hasMore} capped={capped} loadingOlder={loadingOlder} olderFailed={olderFailed} onLoadOlder={onLoadOlder} />
      </>
    );
  }

  return (
    <section ref={section} className="act" aria-label="Activity" aria-busy={events === null} onFocus={onFocus} onBlur={onBlur}>
      {notice}
      {body}
    </section>
  );
}
