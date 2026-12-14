// The All tasks view's URL state (`/all?group=&q=&sort=`) and the task-list read it asks for.
// Pure functions: the view and the router share them, and they never throw on a hand-edited URL.
import type { TaskCatalogGroup, TaskGroup, TaskSort, TasksQuery } from "../../data";

/** Status keys kept in existing All tasks links. */
export const GROUPS = ["needs_you", "in_motion", "stuck", "discussions", "ready", "backlog", "done", "cancelled"] as const satisfies readonly TaskGroup[];
export const CATALOG_GROUPS = [...GROUPS, "open", "closed", "open_discussions"] as const satisfies readonly TaskCatalogGroup[];
export type GroupFilter = "all" | "closed" | (typeof GROUPS)[number];
export const SCOPES = ["open", "backlog", "closed"] as const;
export type TaskScope = (typeof SCOPES)[number];
export const SCOPE_GROUP: Record<TaskScope, GroupFilter> = { open: "all", backlog: "backlog", closed: "closed" };
export const STATUS_GROUPS = {
  open: ["all", "needs_you", "in_motion", "stuck", "discussions", "ready"],
  backlog: [],
  closed: ["done", "cancelled"],
} as const satisfies Record<TaskScope, readonly GroupFilter[]>;

export function scopeForGroup(group: GroupFilter): TaskScope {
  if (group === "backlog") return "backlog";
  return group === "closed" || group === "done" || group === "cancelled" ? "closed" : "open";
}

export function catalogGroup(group: GroupFilter): TaskCatalogGroup {
  if (group === "all") return "open";
  return group === "discussions" ? "open_discussions" : group;
}

export const SORTS = ["updated", "created", "id"] as const satisfies readonly TaskSort[];

export type AllTasksQuery = { group: GroupFilter; q: string; sort: TaskSort };

export const DEFAULT_QUERY: AllTasksQuery = { group: "all", q: "", sort: "updated" };

/** The task-list read refuses a longer search, so the page never sends one. */
export const MAX_QUERY_LENGTH = 256;
/** Rows per page: the read's cap. */
export const PAGE_SIZE = 50;

const isGroup = (value: string | null): value is GroupFilter => value === "closed" || (value !== null && (GROUPS as readonly string[]).includes(value));
const isScope = (value: string | null): value is TaskScope => value !== null && (SCOPES as readonly string[]).includes(value);
const LEGACY_STATE_GROUP = new Map<string, GroupFilter>([
  ["building", "in_motion"], ["fixing", "in_motion"], ["in_review", "in_motion"],
  ["passed_review", "in_motion"], ["stale", "stuck"], ["blocked_owner", "needs_you"],
]);
const isSort = (value: string | null): value is TaskSort => value !== null && (SORTS as readonly string[]).includes(value);

/** Trim a search and cut it to the read's bound. */
export function cleanQ(raw: string): string {
  return raw.trim().slice(0, MAX_QUERY_LENGTH).trim();
}

/** Read the view's state from a location search string (with or without `?`). Unknown values fall back. */
export function parseAllTasksSearch(search: string): AllTasksQuery {
  const params = new URLSearchParams(search);
  const scope = params.get("scope");
  const state = params.get("state");
  const requested = params.get("group") ?? params.get("filter") ?? LEGACY_STATE_GROUP.get(state ?? "") ?? state;
  const group = isGroup(requested) ? requested : DEFAULT_QUERY.group;
  const sort = params.get("sort");
  return {
    group: isScope(scope) && scope !== scopeForGroup(group) ? SCOPE_GROUP[scope] : group,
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

/** The task-list read for one page. The sort is always explicit, so the read never falls back to legacy ID order. */
export function tasksRead(board: string, query: AllTasksQuery, before?: string): TasksQuery & { board: string; sort: TaskSort; limit: number } {
  const q = cleanQ(query.q);
  return {
    board,
    group: catalogGroup(query.group),
    ...(q === "" ? {} : { q }),
    sort: query.sort,
    ...(before === undefined ? {} : { before }),
    limit: PAGE_SIZE,
  };
}
