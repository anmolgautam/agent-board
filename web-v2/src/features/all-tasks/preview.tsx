// Preview only (never imported by the app): All tasks driven by the mock's fixtures, for screenshots.
// URL options: theme=light|dark, state=tasks|busy|live|loading|error|empty|nomatch|more-error, plus the view's own
// group, q and sort. `live` runs a stand-in server over a 167-task board, so search, chips, sort and Show more work.
import { StrictMode, useCallback, useEffect, useMemo, useState, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import "./preview-tokens.css";
import "./preview.css";
import { AllTasks, type AllTasksProps, type QueryChange } from "./all-tasks";
import { BUSY_COUNTS, FIXTURE_NOW, MOCK_COUNTS, MOCK_ROWS, busyBoard } from "./fixtures";
import { chainState, followChain, mergeRows, pagingFor, requestMore, settle, type Paging } from "./paging";
import { GROUPS, PAGE_SIZE, allTasksSearch, cleanQ, parseAllTasksSearch, type AllTasksQuery } from "./query";
import type { TaskGroup, TaskSummary } from "../../data";

const params = new URLSearchParams(location.search);
const theme = params.get("theme") ?? "dark";
document.documentElement.classList.toggle("dark", theme === "dark");
const state = params.get("state") ?? "tasks";

/** The stand-in five-dot glyph (U4's StoryGlyph replaces it in Phase B). */
function Glyph({ task }: { task: TaskSummary }): ReactElement {
  if (task.state === "done") return <span className="pv-mini full"><i /><i /><i /><i /><i /></span>;
  if (task.state === "cancelled") return <span className="pv-mini muted"><i /><i /><i /><i /><i /></span>;
  const at = { ready: 0, building: 2, fixing: 2, stale: 2, blocked_owner: 1, in_review: 3, passed_review: 3 }[task.state];
  const owner = task.owner_next === true;
  return (
    <span className="pv-mini">
      {[0, 1, 2, 3, 4].map((i) => (
        <i key={i} className={i < at ? "d" : i === at ? (owner ? "o" : "c") : undefined} />
      ))}
    </span>
  );
}
const glyph = (task: TaskSummary) => <Glyph task={task} />;

function groupOf(task: TaskSummary): TaskGroup {
  if (task.owner_next === true) return "needs_you";
  if (task.state === "stale") return "stuck";
  if (task.state === "done" || task.state === "cancelled" || task.state === "ready") return task.state;
  return task.task_group === "discussion" ? "discussions" : "in_motion";
}

function matches(task: TaskSummary, q: string): boolean {
  const needle = q.toLowerCase();
  return [task.id, task.title, task.builder ?? "", task.reviewer ?? "", task.merged_commit ?? ""].some((field) => field.toLowerCase().includes(needle));
}

/** A stand-in for the task-list read: filter before limit, group counts scoped to the search, 50-row pages. */
function serve(board: readonly TaskSummary[], query: AllTasksQuery, before: string | undefined) {
  const searched = board.filter((task) => matches(task, cleanQ(query.q)));
  const counts: Record<string, number> = { all: searched.length };
  for (const group of GROUPS) counts[group] = searched.filter((task) => groupOf(task) === group).length;
  const order = [...searched].filter((task) => query.group === "all" || groupOf(task) === query.group);
  if (query.sort !== "updated") order.sort((a, b) => Number(b.id.slice(1)) - Number(a.id.slice(1)));
  const start = before === undefined ? 0 : Number(before);
  const items = order.slice(start, start + PAGE_SIZE);
  const next = start + PAGE_SIZE < order.length ? String(start + PAGE_SIZE) : null;
  return { items, next_cursor: next, group_counts: counts };
}

type Page = ReturnType<typeof serve>;

function useUrlQuery(): [AllTasksQuery, (next: AllTasksQuery, how: QueryChange) => void] {
  const [query, setQuery] = useState(() => parseAllTasksSearch(location.search));
  useEffect(() => {
    const back = () => setQuery(parseAllTasksSearch(location.search));
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);
  const change = useCallback((next: AllTasksQuery, how: QueryChange) => {
    const own = new URLSearchParams(allTasksSearch(next));
    for (const key of ["theme", "state"]) if (params.has(key)) own.set(key, params.get(key) ?? "");
    const url = `${location.pathname}?${own.toString()}`;
    if (how === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
    setQuery(next);
  }, []);
  return [query, change];
}

function Live({ query, onQueryChange }: { query: AllTasksQuery; onQueryChange: AllTasksProps["onQueryChange"] }): ReactElement {
  const board = useMemo(() => busyBoard(167), []);
  const key = JSON.stringify(["preview", query]);
  const [paging, setPaging] = useState<Paging>(() => pagingFor(key));
  const current = pagingFor(key, paging);
  // The read cache, by query and cursor ("" is the head page).
  const [pages, setPages] = useState<Record<string, Page>>({});
  const head = pages[`${key}|`];
  const chain = useMemo(() => followChain(head, current, (cursor) => pages[`${key}|${cursor}`]), [head, current, pages, key]);
  const missing = head === undefined ? "" : chain.need;
  useEffect(() => {
    if (missing === null) return undefined;
    const timer = setTimeout(() => setPages((had) => ({ ...had, [`${key}|${missing}`]: serve(board, query, missing === "" ? undefined : missing) })), 450);
    return () => clearTimeout(timer);
  }, [missing, key, board, query]);

  const rows = useMemo(() => mergeRows(chain.pages), [chain]);
  // While a new search or filter loads, the last list stays on screen; while a page loads, the list grows after it.
  const [shown, setShown] = useState<{ key: string; rows: TaskSummary[]; counts: Record<string, number> } | null>(null);
  useEffect(() => {
    if (!chain.complete || head === undefined) return;
    setPaging(settle(current, chain));
    setShown({ key, rows, counts: head.group_counts });
  }, [chain, current, head, key, rows]);
  const view = chain.complete && head !== undefined ? { rows, counts: head.group_counts } : shown;
  const { hasMore, capped, loadingMore } = chainState(chain);
  return (
    <AllTasks
      query={query}
      onQueryChange={onQueryChange}
      rows={view?.rows ?? []}
      counts={view?.counts ?? null}
      refreshing={head === undefined && shown !== null}
      status={view === null ? "loading" : "ready"}
      now={FIXTURE_NOW}
      hasMore={hasMore}
      more={loadingMore ? "loading" : "idle"}
      capped={capped}
      onShowMore={() => setPaging(requestMore(current))}
      glyph={glyph}
    />
  );
}

function Preview(): ReactElement {
  const [query, onQueryChange] = useUrlQuery();
  const fixed: Omit<AllTasksProps, "query" | "onQueryChange"> = {
    rows: MOCK_ROWS,
    counts: state === "busy" ? BUSY_COUNTS : MOCK_COUNTS,
    status: "ready",
    now: FIXTURE_NOW,
    hasMore: true,
    glyph,
    onShowMore: () => undefined,
    onRetry: () => undefined,
  };
  const variants: Record<string, Partial<AllTasksProps>> = {
    loading: { status: "loading", rows: [], counts: null },
    error: { status: "error", rows: [] },
    empty: { rows: [], counts: { all: 0 }, hasMore: false },
    nomatch: { rows: [], hasMore: false, counts: { all: 1, needs_you: 0, in_motion: 0, stuck: 0, discussions: 0, ready: 0, done: 0, cancelled: 1 } },
    "more-error": { more: "error" },
  };
  const count = state === "busy" ? BUSY_COUNTS.all : MOCK_COUNTS.all;
  return (
    <div className="pv-app">
      <aside className="pv-lane" aria-label="Lane stand-in"><div className="pv-lane-head">Lane (U3)</div></aside>
      <main className="pv-main">
        <header className="pv-head"><b>All tasks</b><span>{state === "live" ? 167 : count}</span></header>
        {state === "live" ? (
          <Live query={query} onQueryChange={onQueryChange} />
        ) : (
          <AllTasks query={state === "nomatch" && query.q === "" ? { ...query, group: "stuck", q: "webhook" } : query} onQueryChange={onQueryChange} {...fixed} {...variants[state]} />
        )}
      </main>
    </div>
  );
}

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <Preview />
  </StrictMode>,
);
