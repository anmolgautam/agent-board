import { useId, useState, type ReactElement, type ReactNode } from "react";
import { Link, type View } from "../../app/router";
import { useTip } from "../../lib/use-tip";
import { useStoppedAt } from "../../components/stopped-at";
import { LivePill } from "../../components/live-pill";
import { Avatar } from "../../components/ui/avatar";
import { CommitId } from "../../components/ui/commit-id";
import type { NeedsYou, TaskSummary } from "../../data";
import { readStored, storeChoice } from "../../shell-size";
import { allTasksSearch, DEFAULT_QUERY } from "../all-tasks/query";
import { NEEDS_ALL, needsLink } from "../needs/anchors";
import { notices, nothingWaiting, type Notice } from "../needs/items";
import { showAnchor } from "../needs/mark";
import { Glyph, type GlyphName } from "./glyphs";
import { rowActivity } from "./live";
import { countLabel, laneSections, needsRows, rowFacts, type LaneGroup, type LaneSection, type TaskFilter } from "./model";
import "./lane.css";

/** Draws the five-beat story glyph for a row (U4). `done` asks for the complete line of a merged task. */
export type GlyphSlot = (task: TaskSummary, done: boolean) => ReactNode;

type RowContext = {
  selectedTaskId: string | null;
  now: Date;
  glyph?: GlyphSlot;
  /** The one list of what waits for the owner: its things that are no tasks come from here. */
  needs?: NeedsYou | null;
  /** The page beside it lists what needs the owner: here the group is one line, with its number and the way there. */
  needsInPage?: boolean;
};

type LaneProps = RowContext & {
  /** The lane read. `null` until its first answer: skeleton rows, never a zero. */
  groups: readonly LaneGroup[] | null;
  /** The view the content area shows. */
  view: View;
  /** Activity and All tasks fold the lane to views plus group names. */
  folded: boolean;
  /** The All tasks filter in the URL, marked in the folded lane. */
  activeFilter: TaskFilter | null;
  /** Total tasks on the board, beside All tasks. Hidden while unknown. */
  allCount: number | null;
  switcher: ReactNode;
  search: ReactNode;
  /** Agent names working now, for the footer. `null` while the presence read is unknown: never "No one working". */
  working: readonly string[] | null;
  /** The roster has another page: the count is a lower bound. */
  workingMore?: boolean;
  /** Repeats a failed presence read. */
  workingRetry?: () => void;
  /** The theme control; `null` where the layout shows it elsewhere. */
  theme: ReactNode;
  /** A notice for the lane read (stale or failed), shown above the groups. With no groups yet it replaces the skeleton. */
  notice?: ReactNode;
};

const VIEWS: { view: View; label: string; icon: GlyphName }[] = [
  { view: "workspace", label: "Workspace", icon: "work" },
  { view: "activity", label: "Activity", icon: "pulse" },
  { view: "all", label: "All tasks", icon: "list" },
  { view: "agents", label: "Agents", icon: "agents" },
  { view: "dashboard", label: "Dashboard", icon: "dash" },
];

const LEAD: Record<"ask" | "stuck" | "talk", GlyphName> = { ask: "ask", stuck: "stuck", talk: "talk" };

/** All tasks' own URL for a group (`allTasksHref`'s query), through the shell's Link so the board is kept. */
const filterLink = (filter: TaskFilter) => ({ view: "all" as const, viewQuery: allTasksSearch({ ...DEFAULT_QUERY, group: filter }), hash: "" });
/** Where all of a group is listed. Needs you holds more than tasks, so its whole list is on the Dashboard. */
const allLink = (section: LaneSection) => (section.key === "needs_you"
  ? { to: needsLink(NEEDS_ALL), onClick: () => showAnchor(NEEDS_ALL) }
  : { to: filterLink(section.filter) });
/** A view opened from navigation starts clean: no filter or anchor carried over from the same view. */
export const viewLink = (view: View) => ({ view, viewQuery: null, hash: "" });

function LaneRow({ section, task, ctx }: { section: LaneSection; task: TaskSummary; ctx: RowContext }): ReactElement {
  const facts = rowFacts(section.key, task, ctx);
  const selected = task.id === ctx.selectedTaskId;
  const stopped = useStoppedAt() !== null;
  const live = section.key === "in_motion" && !stopped ? rowActivity(task) : null;
  const lead =
    facts.kind === "glyph" || facts.kind === "merged" ? (
      <span className="ln-lead" aria-hidden="true">{ctx.glyph?.(task, facts.kind === "merged")}</span>
    ) : (
      <Glyph name={LEAD[facts.kind]} className={`ln-ico ln-lead ln-${facts.kind}`} />
    );
  return (
    <li>
      <Link to={{ view: "workspace", taskId: task.id }} className="ln-row" data-nav-row="" data-task={task.id} data-group={section.key} data-owner={facts.kind === "ask" ? "" : undefined} aria-current={selected ? "true" : undefined}>
        {lead}
        <span className="ln-title">{task.title}</span>
        <span className="ln-sub" data-pill={live ? "" : undefined}>
          {live ? <LivePill activity={live} now={ctx.now} /> : facts.meta ? <span className="ln-meta">{facts.meta}</span> : null}
          {facts.id && !live ? <span className="ln-mono">{facts.id}</span> : null}
          {facts.age && !live ? <span className="ln-mono ln-age">{facts.age}</span> : null}
        </span>
      </Link>
      {facts.commit === undefined ? null : <CommitId sha={facts.commit} board={task.board} className="ln-commit" />}
    </li>
  );
}

/** What needs the owner and is no task. Its item on the Dashboard says what to do. */
function NoticeRow({ notice: { anchor, title, meta, age, problem } }: { notice: Notice }): ReactElement {
  return (
    <li>
      <Link to={needsLink(anchor)} onClick={() => showAnchor(anchor)} className="ln-row" data-nav-row="" data-group="needs_you">
        <Glyph name={problem ? "stuck" : "agents"} className={`ln-ico ln-lead${problem ? " ln-stuck" : ""}`} />
        <span className="ln-title">{title}</span>
        <span className="ln-sub">
          <span className="ln-meta">{meta}</span>
          <span className="ln-mono ln-age">{age}</span>
        </span>
      </Link>
    </li>
  );
}

function Empty({ section, unsure }: { section: LaneSection; unsure?: boolean }): ReactElement | null {
  const readAt = useStoppedAt();
  if (section.key === "needs_you") {
    if (unsure) return <p className="ln-empty">Could not check everything</p>;
    return (
      <p className="ln-empty">
        {readAt === null ? <Glyph name="clear" /> : null}
        {nothingWaiting(readAt)}
      </p>
    );
  }
  return section.key === "in_motion" ? <p className="ln-empty">Nothing in motion</p> : null;
}

function GroupSection({ section, ctx }: { section: LaneSection; ctx: RowContext }): ReactElement {
  const storeKey = `ab-lane-${section.key}`;
  const [open, setOpen] = useState(() => {
    const saved = readStored(storeKey);
    return saved === null ? !section.folded : saved === "open";
  });
  const bodyId = useId();
  const toggle = () => {
    setOpen(!open);
    storeChoice(storeKey, open ? "closed" : "open");
  };
  // Needs you at zero says "Nothing waiting" instead of a count and a link to an empty list (the all-clear
  // mock); every other group keeps both. A folded group with nothing in it has nothing to unfold.
  const clear = section.key === "needs_you" && section.count === 0 && !ctx.needs?.capped;
  const line = section.key === "needs_you" && ctx.needsInPage === true;
  const count = clear && !line ? null : <span className="ln-n">{countLabel(section.count, section.key === "needs_you" && ctx.needs?.capped)}</span>;
  const rows = section.key === "needs_you" && ctx.needs ? needsRows(section.rows, notices(ctx.needs, ctx.now)) : { problems: [], tasks: section.rows, asks: [] };
  const toggles = section.folded && section.count > 0;
  const shown = !line && open && (!section.folded || toggles);
  return (
    <section className="ln-sec" data-key={section.key} aria-label={section.label}>
      <h2 className="ln-h">
        {toggles ? (
          <button type="button" className="ln-toggle" aria-expanded={open} aria-controls={bodyId} onClick={toggle}>
            <span className="ln-name">{section.label}</span>
            {count}
            <Glyph name="down" className="ln-ico ln-chev" />
          </button>
        ) : (
          <span className="ln-label">
            <span className="ln-name">{section.label}</span>
            {count}
          </span>
        )}
        {!clear ? (
          <Link {...allLink(section)} className="ln-all" aria-label={`View all ${section.label}`}>
            View all
          </Link>
        ) : null}
      </h2>
      <div id={bodyId} hidden={!shown}>
        {!shown ? null : section.count === 0 ? (
          <Empty section={section} unsure={ctx.needs?.capped} />
        ) : rows.problems.length + rows.tasks.length + rows.asks.length === 0 ? null : (
          <ul className="ln-rows">
            {rows.problems.map((notice) => <NoticeRow key={notice.anchor} notice={notice} />)}
            {rows.tasks.map((task) => (
              <LaneRow key={task.id} section={section} task={task} ctx={ctx} />
            ))}
            {rows.asks.map((notice) => <NoticeRow key={notice.anchor} notice={notice} />)}
          </ul>
        )}
      </div>
    </section>
  );
}

/** The task groups alone: the lane body on desktop, and the Workspace page on a phone. */
export function LaneGroups({ groups, ...ctx }: RowContext & { groups: readonly LaneGroup[] }): ReactElement {
  return (
    <div className="ln-groups">
      {laneSections(groups).map((section) => (
        <GroupSection key={section.key} section={section} ctx={ctx} />
      ))}
    </div>
  );
}

/** Activity and All tasks: group names with counts, each opening its All tasks filter. */
function FoldedGroups({ groups, needs, activeFilter, view }: { groups: readonly LaneGroup[]; needs?: NeedsYou | null; activeFilter: TaskFilter | null; view: View }): ReactElement {
  return (
    <nav aria-label="Task groups" className="ln-folded">
      {laneSections(groups).map((section) => (
        <Link
          key={section.key}
          {...allLink(section)}
          className="ln-glink"
          data-key={section.key}
          aria-current={view === "all" && activeFilter === section.filter ? "true" : undefined}
        >
          <span className="ln-name">{section.label}</span>
          <span className="ln-n">{countLabel(section.count, section.key === "needs_you" && needs?.capped)}</span>
        </Link>
      ))}
    </nav>
  );
}

/** Rows that hold the lane's shape while its read loads. No spinner. */
export function LaneSkeleton({ rows = 6 }: { rows?: number }): ReactElement {
  return (
    <div role="status" aria-label="Loading tasks" className="ln-skeleton">
      {Array.from({ length: rows }, (_, index) => (
        <span key={index} data-skeleton="" className="ln-bone" />
      ))}
    </div>
  );
}

/** The first agents at work. A mark is short, so hover, focus and a screen reader give the full names. */
function WorkingMarks({ names }: { names: readonly string[] }): ReactElement {
  const list = names.join(", ");
  return (
    <span className="ln-marks" {...useTip()}>
      <button type="button" className="ln-stack" aria-label={`Working: ${list}`}>
        {names.map((name) => <Avatar key={name} name={name} named className="ln-av" />)}
      </button>
      <span className="name-tip" aria-hidden="true">{list}</span>
    </span>
  );
}

function Working({ names, more, retry }: { names: readonly string[] | null; more: boolean; retry?: () => void }): ReactElement {
  // Unknown is never "No one working": blank while the read is out, "Working unknown" with Retry once it failed.
  if (names === null) {
    return (
      <span className="ln-working">
        {retry ? (
          <>
            Working unknown
            <button type="button" className="ab-retry ln-retry" onClick={retry}>
              Retry
            </button>
          </>
        ) : null}
      </span>
    );
  }
  return (
    <span className="ln-working">
      {names.length > 0 ? (
        <WorkingMarks names={names.slice(0, 3)} />
      ) : null}
      {names.length > 0 ? `${names.length}${more ? "+" : ""} working` : more ? "None working on this page" : "No one working"}
      {/* A roster kept after a failed refresh: say it may be out of date, and offer the retry. */}
      {retry ? (
        <>
          , not current
          <button type="button" className="ab-retry ln-retry" onClick={retry}>
            Retry
          </button>
        </>
      ) : null}
    </span>
  );
}

/**
 * The lane: the board switcher and search, the views, the task groups and the footer. The only navigation on
 * a desktop. Reads nothing itself: the shell hands it the lane read and the slots.
 */
export function Lane(props: LaneProps): ReactElement {
  const { groups, view, folded, activeFilter, allCount, switcher, search, working, workingMore = false, workingRetry, theme, notice } = props;
  return (
    <div className="ln">
      <div className="ln-head">
        {switcher}
        <span className="ln-search">{search}</span>
      </div>
      <nav aria-label="Views" className="ln-views">
        {VIEWS.map((item) => (
          <Link key={item.view} to={viewLink(item.view)} className="ln-view" aria-current={view === item.view ? "page" : undefined}>
            <Glyph name={item.icon} />
            {item.label}
            {item.view === "all" && allCount !== null ? <span className="ln-n">{allCount}</span> : null}
          </Link>
        ))}
      </nav>
      {notice}
      {groups === null ? (
        notice ? null : <LaneSkeleton />
      ) : folded ? (
        <FoldedGroups groups={groups} needs={props.needs} activeFilter={activeFilter} view={view} />
      ) : (
        <LaneGroups groups={groups} needs={props.needs} needsInPage={view === "dashboard"} selectedTaskId={props.selectedTaskId} now={props.now} glyph={props.glyph} />
      )}
      <footer className="ln-foot">
        <Working names={working} more={workingMore} retry={workingRetry} />
        {theme}
      </footer>
    </div>
  );
}
