// All tasks (`/all`): search, group chips with counts, sort, dense rows and "Show more".
// Presentational: the rows, counts and paging state come in as props; changes go out through
// `onQueryChange` (search replaces the URL entry, chips, sort and Clear filter push one).
import { memo, useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactElement, type ReactNode, type Ref } from "react";
import { lastUpdated } from "../../components/last-updated";
import { useStoppedAt } from "../../components/stopped-at";
import { Link } from "../../app/router";
import { CommitId } from "../../components/ui/commit-id";
import { Avatar } from "../../components/ui/avatar";
import { useTip } from "../../lib/use-tip";
import { Glyph, type GlyphName } from "../lane/glyphs";
import { AtIcon } from "./icons";
import { footerLabel, formatCount } from "./paging";
import { DEFAULT_QUERY, MAX_QUERY_LENGTH, SCOPES, SCOPE_GROUP, SORTS, STATUS_GROUPS, catalogGroup, cleanQ, scopeForGroup, type AllTasksQuery, type GroupFilter, type TaskScope } from "./query";
import type { TaskSort, TaskSummary } from "../../data";
import { ageLabel, isDiscussion, people, rowKind, rowTitle, stateWord } from "./rows";
import "./all-tasks.css";

export type QueryChange = "push" | "replace";

export type AllTasksProps = {
  query: AllTasksQuery;
  onQueryChange: (next: AllTasksQuery, how: QueryChange) => void;
  /** The loaded rows, in server order. */
  rows: readonly TaskSummary[];
  /** The read's `group_counts` (key `all` plus the group keys), or null until known. */
  counts: Readonly<Record<string, number>> | null;
  /** The first page: loading shows skeleton rows, error shows what failed and Retry. */
  status: "loading" | "ready" | "error";
  now: Date;
  hasMore?: boolean;
  /** The page after the last one: idle, loading, or failed (with Retry). */
  more?: "idle" | "loading" | "error";
  /** A new search, filter or sort is loading: the last rows stay on screen (or skeletons, if there were none) and the count waits. */
  refreshing?: boolean;
  /** A refresh of a page already on screen failed: its rows stay, the footer says so and offers Retry (`onRetry`). */
  refreshFailed?: boolean;
  /** When the oldest row on screen was read. */
  updatedAt?: number;
  /** The newest head is visible over the accepted rows while a live repair completes. */
  updating?: boolean;
  /** Places held for confirmed departures until their replacement rows arrive. */
  reservedRows?: number;
  /** The page cap is reached while the group has more rows. */
  capped?: boolean;
  onShowMore?: () => void;
  onRetry?: () => void;
  /** The five-dot story glyph for a row (U4's StoryGlyph). Discussions get the speech mark instead. Keep it stable (module-level or memoised) so rows are not drawn again. */
  glyph?: (task: TaskSummary) => ReactNode;
  /** How long typing pauses before the search runs, in ms. */
  searchDelay?: number;
};

const LABELS: Record<GroupFilter, string> = {
  all: "All",
  needs_you: "Needs you",
  in_motion: "In motion",
  stuck: "Stuck",
  discussions: "Discussions",
  ready: "Ready",
  backlog: "Backlog",
  closed: "Closed",
  done: "Done",
  cancelled: "Cancelled",
};
const FILTER_ICONS: Partial<Record<GroupFilter, GlyphName>> = {
  needs_you: "ask",
  in_motion: "pulse",
  stuck: "stuck",
  discussions: "talk",
  ready: "ready",
  done: "clear",
  cancelled: "cancelled",
};

const SCOPE_LABEL: Record<TaskScope, string> = { open: "Open", backlog: "Backlog", closed: "Closed" };
const SORT_LABELS: Record<TaskSort, string> = { updated: "Updated", created: "Created", id: "ID" };
const SKELETON_ROWS = 8;


/** `take` ends a pending search and returns its words, so a chip or sort change carries them. */
type SearchHandle = { reset(): void; focus(): void; take(): string };

/**
 * The search box. Its text lives here, so typing never redraws the list. The text is committed to the query
 * after a pause, on Enter, or at once when cleared; a change of the URL from outside wins over a pending commit.
 */
function SearchBox({ q, scope, onCommit, delay, handle }: { q: string; scope: string; onCommit: (q: string) => void; delay: number; handle: Ref<SearchHandle> }): ReactElement {
  const [text, setText] = useState(q);
  const committed = useRef(q);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const input = useRef<HTMLInputElement>(null);

  // The query changed (Back, a lane link, Clear filter, or a chip or sort change that already took the draft):
  // show what the URL says and drop any pending search, so it cannot replace the entry the owner went back to.
  // `scope` (group and sort) counts too: Back to another group with the same search is still an outside change.
  const seen = useRef({ q, scope });
  useEffect(() => {
    const before = seen.current;
    seen.current = { q, scope };
    if (q === before.q && scope === before.scope) return;
    // Our own search arriving back: keep whatever the owner has typed since.
    if (scope === before.scope && q === committed.current) return;
    clearTimeout(timer.current);
    committed.current = q;
    setText(q);
  }, [q, scope]);
  useEffect(() => () => clearTimeout(timer.current), []);

  const flush = (raw: string) => {
    clearTimeout(timer.current);
    const next = cleanQ(raw);
    if (next === committed.current) return;
    committed.current = next;
    onCommit(next);
  };
  const change = (raw: string) => {
    setText(raw);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => flush(raw), delay);
  };
  useImperativeHandle(handle, () => ({
    reset() {
      clearTimeout(timer.current);
      committed.current = "";
      setText("");
    },
    focus() {
      input.current?.focus();
    },
    take() {
      clearTimeout(timer.current);
      committed.current = cleanQ(text);
      return committed.current;
    },
  }));

  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault();
      flush(text);
    } else if (event.key === "Escape" && text !== "") {
      event.preventDefault();
      setText("");
      flush("");
    }
  };

  return (
    <label className="at-search">
      <AtIcon name="search" />
      <span className="sr-only">Filter tasks</span>
      <input
        ref={input}
        type="search"
        data-search-input
        placeholder="Filter by title, ID, agent or SHA"
        maxLength={MAX_QUERY_LENGTH}
        autoComplete="off"
        spellCheck={false}
        value={text}
        onChange={(event) => change(event.target.value)}
        onKeyDown={onKey}
      />
      <kbd aria-hidden="true">/</kbd>
    </label>
  );
}

export function AllTasks(props: AllTasksProps): ReactElement {
  const { query, onQueryChange, rows, counts, status, now, hasMore = false, more = "idle", refreshing = false, refreshFailed = false, updatedAt, updating = false, reservedRows = 0, capped = false, onShowMore, onRetry, glyph, searchDelay = 250 } = props;
  const stopped = useStoppedAt() !== null;
  const latest = useRef({ query, onQueryChange });
  latest.current = { query, onQueryChange };
  const search = useRef<SearchHandle>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const moreRef = useRef<HTMLButtonElement>(null);
  const scopeName = useId();

  const commitSearch = useCallback((q: string) => latest.current.onQueryChange({ ...latest.current.query, q }, "replace"), []);

  const pick = (group: GroupFilter) => {
    if (group !== query.group) onQueryChange({ ...query, group, q: search.current?.take() ?? query.q }, "push");
  };
  const clearFilter = () => {
    search.current?.reset();
    onQueryChange({ ...DEFAULT_QUERY, sort: query.sort }, "push");
    search.current?.focus();
  };

  // After "Show more", focus moves to the first new row, unless the owner has moved focus elsewhere.
  const pendingFocus = useRef<number | null>(null);
  const showMore = () => {
    if (more === "loading") return;
    pendingFocus.current = rows.length;
    onShowMore?.();
  };
  useLayoutEffect(() => {
    const from = pendingFocus.current;
    if (from === null) return;
    if (rows.length < from) pendingFocus.current = null;
    if (rows.length <= from || more !== "idle") return;
    pendingFocus.current = null;
    const active = document.activeElement;
    if (active !== null && active !== document.body && active !== moreRef.current) return;
    listRef.current?.querySelectorAll<HTMLElement>("[data-nav-row]")[from]?.focus();
  }, [rows.length, more]);

  const scope = scopeForGroup(query.group);
  const filters = STATUS_GROUPS[scope];
  const total = counts?.[catalogGroup(query.group)] ?? null;
  const displayedTotal = updating && total !== null && rows.length > total ? null : total;
  const filtered = query.group !== "all" || query.q !== "";
  // Skeletons for a first load, and for a refresh with nothing on screen yet: never "No tasks match" before the answer.
  const skeleton = status === "loading" || (status === "ready" && refreshing && rows.length === 0);
  const settled = status === "ready" && !refreshing && !updating;
  // A failed refresh with nothing on screen is a failed load.
  const failed = status === "error" || (settled && refreshFailed && rows.length === 0);

  return (
    <section className="at-page" aria-label="All tasks">
      <div className="at-tools">
        <SearchBox q={query.q} scope={`${query.group}|${query.sort}`} onCommit={commitSearch} delay={searchDelay} handle={search} />
        <div className="at-scopes" role="radiogroup" aria-label="Task scope">
          {SCOPES.map((value) => (
            <label key={value} className="at-scope">
              <input
                className="sr-only"
                type="radio"
                name={scopeName}
                checked={value === scope}
                onChange={() => pick(SCOPE_GROUP[value])}
              />
              <span className="at-scope-label">
                {SCOPE_LABEL[value]}
                {counts?.[value] !== undefined && <span className="at-n">{formatCount(counts[value])}</span>}
              </span>
            </label>
          ))}
        </div>
      </div>
      {filters.length > 0 && (
        <div className="at-chips" role="group" aria-label="Status">
          {filters.map((group) => {
            const icon = FILTER_ICONS[group];
            const count = counts?.[catalogGroup(group)];
            return (
              <button key={group} type="button" className="at-chip" aria-pressed={group === query.group} onClick={() => pick(group)}>
                {icon !== undefined && <Glyph name={icon} className={group === "stuck" ? "at-filter-icon at-stuck-ico" : "at-filter-icon"} />}
                {LABELS[group]}
                {count !== undefined && <span className="at-n">{formatCount(count)}</span>}
              </button>
            );
          })}
        </div>
      )}

      <div className="at-table">
        <div className="at-row at-head">
          <span aria-hidden="true" />
          <span aria-hidden="true" className="at-head-task">Task</span>
          <span aria-hidden="true">State</span>
          <span aria-hidden="true">Agents</span>
          <span aria-hidden="true">Commit</span>
          <SortControl value={query.sort} onChange={(sort) => onQueryChange({ ...query, sort, q: search.current?.take() ?? query.q }, "push")} />
        </div>
        <ul ref={listRef} className="at-list" aria-label="Tasks" aria-busy={skeleton || refreshing || updating || undefined}>
          {skeleton ? <Skeleton /> : status === "ready" ? <RowList rows={rows} now={now} glyph={glyph} /> : null}
          {updating && status === "ready" && reservedRows > 0 ? <Skeleton count={reservedRows} /> : null}
        </ul>
        {status === "loading" ? <p className="sr-only" role="status">Loading tasks</p> : null}
        {failed ? (
          <p className="at-note" role="alert">
            Tasks did not load. <button type="button" className="at-linkbtn" onClick={onRetry}>Retry</button>
          </p>
        ) : null}
        {settled && !failed && rows.length === 0 ? (
          filtered ? (
            <p className="at-note">
              No tasks match. <button type="button" className="at-linkbtn" onClick={clearFilter}>Clear filter</button>
            </p>
          ) : (
            <p className="at-note">No tasks yet.</p>
          )
        ) : null}
      </div>

      {status === "ready" && (rows.length > 0 || updating) ? (
        <div className="at-foot">
          <span className="at-count" role="status">
            {refreshing ? "Loading…" : footerLabel(rows.length, displayedTotal)}
            {updating ? " · Updating…" : null}
            {!refreshing && more === "error" ? (
              <>
                <span aria-hidden="true" className="at-sep"> · </span>
                <span className="at-more-err">More tasks did not load.</span>
              </>
            ) : null}
            {!refreshing && refreshFailed && !stopped ? (
              <>
                <span aria-hidden="true" className="at-sep"> · </span>
                <span className="at-more-err">Could not refresh.{updatedAt !== undefined && Number.isFinite(updatedAt) ? ` ${lastUpdated(updatedAt)}` : null}</span>{" "}
                <button type="button" className="at-linkbtn" onClick={onRetry}>Retry</button>
              </>
            ) : null}
          </span>
          {!refreshing && (hasMore || more !== "idle") ? (
            // One button through idle, loading and a failed page, so keyboard focus never falls to the page.
            <button ref={moreRef} type="button" className="at-more" aria-disabled={more === "loading" || undefined} onClick={showMore}>
              {more === "loading" ? "Loading…" : more === "error" ? "Retry" : "Show more"}
            </button>
          ) : !refreshing && capped ? (
            <span className="at-cap">Search to narrow the list.</span>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function SortControl({ value, onChange }: { value: TaskSort; onChange: (sort: TaskSort) => void }): ReactElement {
  return (
    <label className="at-sort">
      <select
        aria-label="Sort"
        value={value}
        onChange={(event) => {
          const next = SORTS.find((sort) => sort === event.target.value);
          if (next !== undefined && next !== value) onChange(next);
        }}
      >
        {SORTS.map((sort) => (
          <option key={sort} value={sort}>{SORT_LABELS[sort]}</option>
        ))}
      </select>
      <AtIcon name="down" className="at-ico at-ico-sm" />
    </label>
  );
}

function withNames(names: readonly string[]): string {
  if (names.length === 0) return "";
  if (names.length === 1) return `with ${names[0]}`;
  return `with ${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function fullTime(iso: string): string | undefined {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? undefined : at.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

type RowProps = { task: TaskSummary; now: Date; glyph?: (task: TaskSummary) => ReactNode };

/** The rows, drawn again only when the rows, the clock or the glyph change. */
const RowList = memo(function RowList({ rows, now, glyph }: { rows: readonly TaskSummary[]; now: Date; glyph?: RowProps["glyph"] }): ReactElement {
  return <>{rows.map((task) => <Row key={task.id} task={task} now={now} glyph={glyph} />)}</>;
});

const Row = memo(function Row({ task, now, glyph }: RowProps): ReactElement {
  const { word, tone } = stateWord(task);
  const names = people(task);
  const tip = useTip();
  return (
    <li {...tip} className="at-item">
      <Link to={{ view: "workspace", taskId: task.id }} className="at-row" data-nav-row="" data-kind={rowKind(task)}>
        <span className="at-mark" aria-hidden="true">
          {task.state === "backlog" ? <Glyph name="parked" className="at-filter-icon" />
            : isDiscussion(task) ? <span data-mark="discussion"><AtIcon name="talk" /></span> : glyph?.(task)}
        </span>
        <span className="at-id">{task.id}</span>
        <span className="at-title">{rowTitle(task)}</span>
        <span className="at-state">
          <span className="at-word" data-tone={tone}>
            {tone === "stuck" ? <AtIcon name="stuck" className="at-ico at-ico-sm" /> : null}
            {word}
          </span>
        </span>
        <span className="at-people">
          <span className="at-stack" aria-hidden="true">
            {names.map((name) => <Avatar key={name} name={name} named className="at-av" />)}
          </span>
          {names.length > 0 ? <span className="name-tip" aria-hidden="true">{names.join(", ")}</span> : null}
          {names.length > 0 ? <span className="sr-only">{withNames(names)}</span> : null}
        </span>
        <span className="at-commit" />
        {task.latest_event_at === null ? (
          <span className="at-age" />
        ) : (
          <time className="at-age" dateTime={task.latest_event_at} title={fullTime(task.latest_event_at)}>
            {ageLabel(task.latest_event_at, now)}
          </time>
        )}
      </Link>
      {task.commit ? <span className="at-commit-over"><CommitId {...task.commit} board={task.board} /></span> : null}
    </li>
  );
});

function Skeleton({ count = SKELETON_ROWS }: { count?: number }): ReactElement {
  return (
    <>
      {Array.from({ length: count }, (_, index) => (
        <li key={index} className="at-row at-skel" data-skeleton="" data-w={index % 4} aria-hidden="true">
          <span className="at-bar at-bar-dot" />
          <span className="at-bar at-bar-id" />
          <span className="at-bar at-bar-title" />
          <span className="at-bar at-bar-state" />
          <span className="at-bar at-bar-av" />
          <span />
          <span className="at-bar at-bar-age" />
        </li>
      ))}
    </>
  );
}
