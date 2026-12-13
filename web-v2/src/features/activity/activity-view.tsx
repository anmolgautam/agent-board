import { useEffect, useId, useMemo, useRef, useState, type ReactElement, type ReactNode } from "react";
import { Link } from "../../app/router";
import { Avatar } from "../../components/ui/avatar";
import type { PublicEvent } from "../../data";
import { ActivityIcon, type ActivityIconName } from "./icons";
import { KeepScroll } from "./keep-scroll";
import {
  ageLabel, buildTimeline, eventLine, isOpen, plainSnippet, toggleGroup,
  type ActivityChapter, type ActivityGroup, type ActivityTask,
} from "./timeline";
import "./activity.css";

export interface ActivityTimelineProps {
  /** Every loaded page merged newest first (see `mergePages`); `null` while the first page loads. */
  events: readonly PublicEvent[] | null;
  /** Title, state and group for the tasks the events name. A task missing here shows its T-number. */
  tasks: ReadonlyMap<string, ActivityTask>;
  /** The clock for chapters and ages, in ms. The caller ticks it. */
  now: number;
  /** The server has an older page (a next cursor). */
  hasMore: boolean;
  loadingOlder?: boolean;
  olderFailed?: boolean;
  /** Fetch the next older page. Called once per page as the end scrolls into view, or from the button. */
  onLoadOlder: () => void;
  /** The row glyph (the five-dot story line) for an ordinary task. Discussions, Stuck, owner-next and cancelled tasks use their own icon. */
  leading?: (task: ActivityTask) => ReactNode;
  /** Renders a message snippet; clamped to two lines by the view. Defaults to plain text. */
  snippet?: (text: string) => ReactNode;
}

type Mark = "glyph" | "talk" | "stuck" | "owner" | "cancelled" | "board";

const MARK_ICON: Partial<Record<Mark, ActivityIconName>> = {
  talk: "talk", stuck: "stuck", owner: "owner", cancelled: "cancelled", board: "board",
};

function markOf(group: ActivityGroup, task: ActivityTask | undefined): Mark {
  if (group.taskId === null) return "board";
  if (task === undefined) return group.events[0]?.type === "decision.ask" ? "owner" : "glyph";
  if (task.task_group === "discussion") return "talk";
  if (task.state === "cancelled") return "cancelled";
  if (task.state === "stale") return "stuck";
  if (task.state === "blocked_owner") return "owner";
  return "glyph";
}

const plain = (text: string): ReactNode => plainSnippet(text);

interface EventRowProps {
  event: PublicEvent;
  now: number;
  discussion: boolean;
  snippet: (text: string) => ReactNode;
}

function EventRow({ event, now, discussion, snippet }: EventRowProps): ReactElement {
  const line = eventLine(event, { discussion });
  const verb = event.author === null ? line.verb.charAt(0).toUpperCase() + line.verb.slice(1) : line.verb;
  return (
    <li className="a-ev" data-anchor={event.id}>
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
      {line.text === null ? null : <div className="a-snip">{snippet(line.text)}</div>}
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
  snippet: (text: string) => ReactNode;
}

function Group({ group, task, open, onToggle, now, leading, snippet }: GroupProps): ReactElement {
  const listId = useId();
  const mark = markOf(group, task);
  const icon = MARK_ICON[mark];
  const shown = open ? group.events : group.events.slice(0, 1);
  const count = group.events.length;
  const title = task?.title ?? group.taskId ?? "Board";
  let lead: ReactNode = <span className="a-blank" />;
  if (icon !== undefined) lead = <ActivityIcon name={icon} />;
  else if (task !== undefined && leading !== undefined) lead = leading(task);
  return (
    <article className={`a-group a-${mark}`}>
      <header className="a-head">
        <span className="a-lead" data-mark={mark}>{lead}</span>
        {group.taskId === null ? (
          <span className="a-title">Board</span>
        ) : (
          <Link className="a-title" to={{ view: "workspace", taskId: group.taskId }}>{title}</Link>
        )}
        {group.taskId !== null && title !== group.taskId ? <span className="a-id mono">{group.taskId}</span> : <span />}
        {count > 1 ? (
          <button type="button" className="a-more" aria-expanded={open} aria-controls={listId} onClick={() => onToggle(group)}>
            <span>{count} updates</span>
            <ActivityIcon name="down" className="a-chev" />
          </button>
        ) : null}
      </header>
      <ol className="a-evs" id={listId}>
        {shown.map((event) => <EventRow key={event.id} event={event} now={now} discussion={mark === "talk"} snippet={snippet} />)}
      </ol>
    </article>
  );
}

function Chapter({ chapter, children }: { chapter: ActivityChapter; children: ReactNode }): ReactElement {
  const headingId = useId();
  return (
    <section className="a-chapter" aria-labelledby={headingId}>
      <h2 className="a-h" id={headingId}>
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
  loadingOlder: boolean;
  olderFailed: boolean;
  onLoadOlder: () => void;
}

/** The list's end: loads the next page as it scrolls into view, with a button for keyboards and short lists. */
function End({ events, hasMore, loadingOlder, olderFailed, onLoadOlder }: EndProps): ReactElement {
  const sentinel = useRef<HTMLDivElement>(null);
  const askedFor = useRef<readonly PublicEvent[] | null>(null);
  const ready = hasMore && !loadingOlder && !olderFailed;

  // A fresh observer per page and readiness change: observing reports the current state at once, so a short page
  // whose end is still on screen loads the next one without waiting for a scroll.
  useEffect(() => {
    const target = sentinel.current;
    if (target === null || !ready || typeof IntersectionObserver === "undefined") return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting) || askedFor.current === events) return;
      askedFor.current = events;
      onLoadOlder();
    }, { rootMargin: "0px 0px 600px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [events, ready, onLoadOlder]);

  let body: ReactNode;
  if (loadingOlder) body = <p className="a-end-note">Loading older activity…</p>;
  else if (olderFailed) {
    body = (
      <p className="a-end-note">
        Older activity did not load. <button type="button" className="a-link" onClick={onLoadOlder}>Retry</button>
      </p>
    );
  } else if (hasMore) body = <button type="button" className="a-link" onClick={onLoadOlder}>Load older activity</button>;
  else body = <p className="a-end-note">No older activity.</p>;

  return (
    <div className="a-end">
      {body}
      <div ref={sentinel} className="a-sentinel" aria-hidden="true" />
    </div>
  );
}

/**
 * The board's story, newest first: time chapters, then one group per run of a task's events. Presentational: the
 * caller loads pages and passes them merged. The row glyph and the Markdown snippet plug in through `leading` and
 * `snippet`.
 */
export function ActivityTimeline({
  events, tasks, now, hasMore, loadingOlder = false, olderFailed = false, onLoadOlder, leading, snippet = plain,
}: ActivityTimelineProps): ReactElement {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const chapters = useMemo(() => (events === null ? [] : buildTimeline(events, now)), [events, now]);
  const onToggle = (group: ActivityGroup) => setExpanded((current) => toggleGroup(group, current));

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
                  snippet={snippet}
                />
              ))}
            </Chapter>
          ))}
        </KeepScroll>
        <End events={events} hasMore={hasMore} loadingOlder={loadingOlder} olderFailed={olderFailed} onLoadOlder={onLoadOlder} />
      </>
    );
  }

  return (
    <section className="act" aria-label="Activity" aria-busy={events === null}>
      {body}
    </section>
  );
}
