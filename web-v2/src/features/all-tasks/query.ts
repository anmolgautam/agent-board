// The All tasks view's URL state (`/all?group=&q=&sort=`) and the task-list read it asks for.
// Pure functions: the view and the router share them, and they never throw on a hand-edited URL.

/** The group chips, in the order the page shows them. Keys match the task-list read's `group`. */
export const GROUPS = ["needs_you", "in_motion", "stuck", "discussions", "ready", "done", "cancelled"] as const;
export type TaskGroupKey = (typeof GROUPS)[number];
export type GroupFilter = "all" | TaskGroupKey;

export const SORTS = ["updated", "created", "id"] as const;
export type SortKey = (typeof SORTS)[number];

export type AllTasksQuery = { group: GroupFilter; q: string; sort: SortKey };

export const DEFAULT_QUERY: AllTasksQuery = { group: "all", q: "", sort: "updated" };

/** The task-list read refuses a longer search, so the page never sends one. */
export const MAX_QUERY_LENGTH = 256;
/** Rows per page: the read's cap. */
export const PAGE_SIZE = 50;

const isGroup = (value: string | null): value is TaskGroupKey => value !== null && (GROUPS as readonly string[]).includes(value);
const isSort = (value: string | null): value is SortKey => value !== null && (SORTS as readonly string[]).includes(value);

/** Trim a search and cut it to the read's bound. */
export function cleanQ(raw: string): string {
  return raw.trim().slice(0, MAX_QUERY_LENGTH).trim();
}

/** Read the view's state from a location search string (with or without `?`). Unknown values fall back. */
export function parseAllTasksSearch(search: string): AllTasksQuery {
  const params = new URLSearchParams(search);
  const group = params.get("group");
  const sort = params.get("sort");
  return {
    group: isGroup(group) ? group : DEFAULT_QUERY.group,
    q: cleanQ(params.get("q") ?? ""),
    sort: isSort(sort) ? sort : DEFAULT_QUERY.sort,
  };
}

/** The view-owned query, without `?`, for `route.navigate({ search })`. Defaults are left out. */
export function allTasksSearch(query: AllTasksQuery): string {
  const params = new URLSearchParams();
  if (query.group !== DEFAULT_QUERY.group) params.set("group", query.group);
  const q = cleanQ(query.q);
  if (q !== "") params.set("q", q);
  if (query.sort !== DEFAULT_QUERY.sort) params.set("sort", query.sort);
  return params.toString();
}

/** The view's URL, so the plain view is bare `/all`. */
export function allTasksHref(query: AllTasksQuery): string {
  const search = allTasksSearch(query);
  return search === "" ? "/all" : `/all?${search}`;
}

export type TasksRead = {
  board: string;
  group?: TaskGroupKey;
  q?: string;
  sort: SortKey;
  before?: string;
  limit: number;
};

/** The task-list read for one page. The sort is always explicit, so the read never falls back to legacy ID order. */
export function tasksRead(board: string, query: AllTasksQuery, before?: string): TasksRead {
  const q = cleanQ(query.q);
  return {
    board,
    ...(query.group === "all" ? {} : { group: query.group }),
    ...(q === "" ? {} : { q }),
    sort: query.sort,
    ...(before === undefined ? {} : { before }),
    limit: PAGE_SIZE,
  };
}
