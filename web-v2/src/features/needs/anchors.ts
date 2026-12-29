// The addresses of "Needs you" on the Dashboard: the list, the list marked, and one item marked.

/** The list, as the phone's tab opens it: nothing marked. */
export const NEEDS = "needs-you";
/** The list with its frame marked. */
export const NEEDS_ALL = "needs-all";

/** What an item is about. One agent can have one item of each. */
export type NeedsKind = "reach" | "request" | "wake";

/** One item's address. The name is escaped as the browser stores it, so an address and an `id` compare as they are. */
export const needsAnchor = (kind: NeedsKind, agent: string): string => `needs-${kind}-${encodeURIComponent(agent)}`;

/** True when an address opens "Needs you", rather than the whole Dashboard. */
export const isNeeds = (hash: string): boolean => hash.startsWith("needs-");

/** A link target for one of these addresses. */
export const needsLink = (hash: string) => ({ view: "dashboard" as const, viewQuery: null, hash });
