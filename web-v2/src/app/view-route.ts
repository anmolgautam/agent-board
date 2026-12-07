/**
 * The view route contract: how a mounted view (TaskView, DocsTab, Dashboard, Agents) reads and
 * changes the URL. The shell is the only owner of the URL and of `window.history`.
 *
 * - **Views never touch `history` or `location` directly.** Read the URL from `route`, change it
 *   with `route.navigate`. The shell writes the entry and every consumer re-renders from the new
 *   URL, so the shell and the view can never disagree on the current subject.
 * - **Delivery is a `route` prop**, not a context: the dependency is visible in each view's type,
 *   the slot type checks it at the mount site, and a view test passes a plain object.
 * - **Shell-owned:** the path (which view, which task, doc or agent) and the `space`, `board` and
 *   `panel` query params. The shell validates these and keeps them bounded. A view never sees them
 *   in `search`, and any it puts in `navigate` are ignored: board and space are kept, and `panel`
 *   is dropped so the view is the column shown on a phone.
 * - **View-owned and opaque:** every other query param and the hash. The shell never validates,
 *   caps, reorders or re-encodes them. On a same-subject change (space, phone pane, panel) they are
 *   kept verbatim; a different subject (another task, doc, agent, view or board) starts clean.
 */
export type ViewRoute = {
  /** Path ids of the mounted subject: `{ id }` for `/tasks/:id` and `/docs/:id`, `{ name }` for `/agents/:name`, `{}` otherwise. */
  readonly params: Readonly<{ id?: string; name?: string }>;
  /** The view-owned query params, as a copy: changing it never changes the URL. */
  readonly search: ReadonlySearchParams;
  /** The view-owned anchor, verbatim, without `#`; empty when there is none. */
  readonly hash: string;
  /**
   * Go somewhere. Resolves like a relative link: `path` alone drops the query and hash, `search`
   * keeps the path and drops the hash, `hash` alone keeps both. `search` and `hash` are first
   * canonicalised as the browser stores them, so a `#` in `search` stays in the query and tab, LF
   * and CR cannot form a shell key. `path` must be an app route (`/docs/DOC-5`, `/tasks/T5`);
   * anything else is ignored. A URL the browser already shows writes nothing.
   */
  navigate(to: ViewTarget, options?: { replace?: boolean }): void;
};

export type ViewTarget = {
  /** An app path with no query or hash, for example `/docs/DOC-5`. */
  path?: string;
  /** View-owned params, as a string (`?` optional) or a `URLSearchParams`. */
  search?: string | URLSearchParams;
  /** An anchor, `#` optional. */
  hash?: string;
};

/**
 * `URLSearchParams` without its mutators, including in the `forEach` callback. A real
 * `URLSearchParams` satisfies it.
 */
export type ReadonlySearchParams = Omit<URLSearchParams, "append" | "delete" | "set" | "sort" | "forEach"> & {
  forEach(callback: (value: string, key: string, parent: ReadonlySearchParams) => void, thisArg?: unknown): void;
};
