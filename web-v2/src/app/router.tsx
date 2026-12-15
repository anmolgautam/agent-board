import { useMemo, useSyncExternalStore, type AnchorHTMLAttributes, type ReactElement, type ReactNode, type Ref } from "react";
import type { ViewRoute, ViewTarget } from "./view-route";

export type View = "workspace" | "activity" | "all" | "dashboard" | "agents" | "docs";
export type Panel = "tasks" | "board";

export type Route = {
  view: View;
  taskId: string | null;
  agent: string | null;
  docId: string | null;
  space: string;
  board: string | null;
  /** Phone only: show the task list or the rail instead of what the URL's view implies. */
  panel: Panel | null;
  /** The view-owned query, verbatim and without `?`. `null` when the URL has no view-owned part; `""` is one empty segment, which is kept. Opaque: never validated, capped or reordered here. */
  viewQuery: string | null;
  /** The view-owned anchor, verbatim and without `#`. Opaque, like `viewQuery`. */
  hash: string;
};

type Subject = Pick<Route, "view" | "taskId" | "agent" | "docId">;

/** Canonical single path segment: what task ids, agent names and doc ids are made of. */
const ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/;
/** Space names also allow dots (`0.9`). Separate from the path grammar above. */
const SPACE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$/;
/** The only query params the shell owns. Every other param belongs to the mounted view. */
const SHELL_PARAMS: ReadonlySet<string> = new Set(["space", "board", "panel"]);
const EVENT = "ab-navigate";

/** The server's text limit, which bounds a board id. */
const BOARD_BYTES = 16 * 1024;
const encoder = new TextEncoder();

function boardParam(value: string | null): string | null {
  return value !== null && value.length > 0 && encoder.encode(value).length <= BOARD_BYTES ? value : null;
}

/** The subject a path names, or null when it is not an app route. */
export function matchPath(pathname: string): Subject | null {
  const none = { taskId: null, agent: null, docId: null };
  const parts = pathname.split("/").filter((part) => part.length > 0);
  const [head, id] = parts;
  const one = id !== undefined && parts.length === 2 && ID.test(id);
  if (parts.length === 0) return { ...none, view: "workspace" };
  if (head === "tasks" && one) return { ...none, view: "workspace", taskId: id };
  if (head === "activity" && parts.length === 1) return { ...none, view: "activity" };
  if (head === "all" && parts.length === 1) return { ...none, view: "all" };
  if (head === "dashboard" && parts.length === 1) return { ...none, view: "dashboard" };
  if (head === "agents" && parts.length === 1) return { ...none, view: "agents" };
  if (head === "agents" && one) return { ...none, view: "agents", agent: id };
  if (head === "docs" && parts.length === 1) return { ...none, view: "docs" };
  if (head === "docs" && one) return { ...none, view: "docs", docId: id };
  return null;
}

function paramName(piece: string): string {
  const raw = piece.split("=", 1)[0] ?? "";
  try {
    return decodeURIComponent(raw.replace(/\+/g, " "));
  } catch {
    return raw; // A malformed escape cannot name a shell param; the view gets the piece as it is.
  }
}

/**
 * Splits a raw query (no leading `?`) into the shell's params and the view's pieces. The view's
 * pieces stay verbatim and in order, empty segments included. `null` means the query has no
 * view-owned piece at all, so a single empty segment is not mistaken for "no view query".
 */
function splitQuery(query: string): { shell: URLSearchParams; view: string | null } {
  if (query.length === 0) return { shell: new URLSearchParams(), view: null };
  const pieces = query.split("&");
  const shell = pieces.filter((piece) => SHELL_PARAMS.has(paramName(piece)));
  const view = pieces.filter((piece) => !SHELL_PARAMS.has(paramName(piece)));
  return { shell: new URLSearchParams(shell.join("&")), view: view.length === 0 ? null : view.join("&") };
}

/** A throwaway base: the URL setters below apply the browser's own query and fragment rules. */
const BASE = "http://shell.invalid/";

/** `text` as the browser would store it as a query: tab, LF and CR removed, `#` and the rest escaped. */
function canonicalQuery(text: string): string {
  const url = new URL(BASE);
  url.search = text;
  return url.search.slice(1);
}

/** `text` as the browser would store it as a fragment. */
function canonicalHash(text: string): string {
  const url = new URL(BASE);
  url.hash = text;
  return url.hash.slice(1);
}

export function parseRoute(pathname: string, search: string, hash = ""): Route {
  const { shell, view } = splitQuery(search.startsWith("?") ? search.slice(1) : search);
  const space = shell.get("space");
  const panel = shell.get("panel");
  return {
    ...(matchPath(pathname) ?? { view: "workspace", taskId: null, agent: null, docId: null }),
    space: space !== null && SPACE.test(space) ? space : "all",
    board: boardParam(shell.get("board")),
    panel: panel === "tasks" || panel === "board" ? panel : null,
    viewQuery: view,
    hash: hash.replace(/^#/, ""),
  };
}

export function routeUrl(route: Partial<Route> & { view: View }): string {
  let path = "/";
  if (route.view === "activity") path = "/activity";
  else if (route.view === "all") path = "/all";
  else if (route.view === "dashboard") path = "/dashboard";
  else if (route.view === "agents") path = route.agent ? `/agents/${route.agent}` : "/agents";
  else if (route.view === "docs") path = route.docId ? `/docs/${route.docId}` : "/docs";
  else if (route.taskId) path = `/tasks/${route.taskId}`;
  const shell = new URLSearchParams();
  if (route.space && route.space !== "all") shell.set("space", route.space);
  if (route.board) shell.set("board", route.board);
  if (route.panel) shell.set("panel", route.panel);
  const shellText = shell.toString();
  const view = route.viewQuery ?? null;
  // `null` drops the view part; `""` is one empty segment and ships as a trailing or leading `&`.
  const query = view === null ? shellText : shellText.length > 0 ? `${shellText}&${view}` : view;
  return `${path}${query.length > 0 ? `?${query}` : ""}${route.hash ? `#${route.hash}` : ""}`;
}

function current(): string {
  return `${window.location.pathname}${window.location.search}${window.location.hash}`;
}

function here(): Route {
  return parseRoute(window.location.pathname, window.location.search, window.location.hash);
}

function subscribe(listener: () => void): () => void {
  window.addEventListener("popstate", listener);
  window.addEventListener("hashchange", listener);
  window.addEventListener(EVENT, listener);
  return () => {
    window.removeEventListener("popstate", listener);
    window.removeEventListener("hashchange", listener);
    window.removeEventListener(EVENT, listener);
  };
}

/** The current route, from the URL alone. Re-renders on back and forward, hash changes and every write. */
export function useRoute(): Route {
  const url = useSyncExternalStore(subscribe, current, () => "/");
  return useMemo(() => {
    const at = url.indexOf("#");
    const rest = at === -1 ? url : url.slice(0, at);
    const mark = rest.indexOf("?");
    return parseRoute(mark === -1 ? rest : rest.slice(0, mark), mark === -1 ? "" : rest.slice(mark), at === -1 ? "" : url.slice(at));
  }, [url]);
}

/**
 * The only history writer in the app. Compares the browser-normalised target with the current
 * URL and skips an unchanged one, then tells every route consumer.
 */
function write(next: string, replace: boolean | undefined): void {
  const url = new URL(next, window.location.href);
  const target = `${url.pathname}${url.search}${url.hash}`;
  if (target === current()) return;
  if (replace) window.history.replaceState(null, "", target);
  else window.history.pushState(null, "", target);
  window.dispatchEvent(new Event(EVENT));
}

/**
 * Shell navigation. Keeps what a target leaves out: the board and space, and, while the subject
 * (view, task, doc, agent and board) stays the same, the view's own query and anchor, verbatim.
 * Another subject starts clean.
 */
export function navigate(target: Partial<Route> & { view: View }, options: { replace?: boolean } = {}): void {
  const route = here();
  const same =
    target.view === route.view &&
    (target.taskId ?? null) === route.taskId &&
    (target.docId ?? null) === route.docId &&
    (target.agent ?? null) === route.agent &&
    (target.board === undefined || target.board === route.board);
  const own = same ? { viewQuery: route.viewQuery, hash: route.hash } : {};
  write(routeUrl({ space: route.space, board: route.board, ...own, ...target }), options.replace);
}

/** A view's navigation (see `ViewRoute.navigate`): resolves like a relative link inside the app. */
export function navigateView(to: ViewTarget, options: { replace?: boolean } = {}): void {
  const route = here();
  let subject: Subject = route;
  let viewQuery = route.viewQuery;
  let hash = route.hash;
  if (to.path !== undefined) {
    const match = /^\/(?!\/)[^?#]*$/.test(to.path) ? matchPath(to.path) : null;
    if (match === null) return;
    subject = match;
    viewQuery = null;
    hash = "";
  }
  if (to.search !== undefined) {
    // Canonicalise first, so the shell keys are judged on what the browser will store.
    viewQuery = splitQuery(canonicalQuery(to.search.toString())).view;
    hash = "";
  }
  if (to.hash !== undefined) hash = canonicalHash(to.hash);
  write(routeUrl({ ...subject, space: route.space, board: route.board, panel: null, viewQuery, hash }), options.replace);
}

function subjectParams(route: Route): ViewRoute["params"] {
  if (route.taskId !== null) return Object.freeze({ id: route.taskId });
  if (route.docId !== null) return Object.freeze({ id: route.docId });
  if (route.agent !== null) return Object.freeze({ name: route.agent });
  return Object.freeze({});
}

/** What a mounted view receives: its path params, a copy of its own query, its anchor, and `navigateView`. */
export function viewRouteOf(route: Route): ViewRoute {
  return Object.freeze({
    params: subjectParams(route),
    // The explicit `?` keeps a literal leading `?` in the first view key (`?view`) part of the key.
    search: new URLSearchParams(route.viewQuery === null ? "" : `?${route.viewQuery}`),
    hash: route.hash,
    navigate: navigateView,
  });
}

type LinkProps = Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href"> & {
  to: Partial<Route> & { view: View };
  children?: ReactNode;
  ref?: Ref<HTMLAnchorElement>;
};

/** A real anchor. A plain left click navigates in the page; any modified click is the browser's. */
export function Link({ to, onClick, children, ...rest }: LinkProps): ReactElement {
  const route = useRoute();
  const href = routeUrl({ space: route.space, board: route.board, ...to });
  return (
    <a
      href={href}
      {...rest}
      onClick={(event) => {
        onClick?.(event);
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}
