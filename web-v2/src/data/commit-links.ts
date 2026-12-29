import { ApiError } from "./adapters";
import type { CommitLinkList } from "./types";

export type { CommitLinkList };

/** The commit is in the project's repository, but this computer has not seen it on GitHub. */
export const NOT_SEEN = Symbol("not seen on GitHub");
/** An address, or why there is none: not seen on GitHub, or null for everything else. */
export type CommitAnswer = string | typeof NOT_SEEN | null;

const FULL = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const ADDRESS = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9_-]{0,38}\/([A-Za-z0-9._-]{1,100})\/commit\/([0-9a-f]+)$/;
/** The server takes this many ids in one question, and this many signs in the whole query. */
const MAX_IDS = 40;
const MAX_QUERY = 2000;
/** The ids of one page arrive together: wait this long, then ask for all of them. */
const COLLECT_MS = 50;
/** A commit without a link can get one after a push: ask again while it is on the page. */
const AGAIN_MS = 60_000;
/** A link can go wrong when the repository's address or its remote branches change: check it too, but less often. */
const CHECK_MS = 300_000;
/** Once an id is due, take along those that are due this soon, so that ids from different moments share a question. */
const TOGETHER_MS = 5_000;
const KEPT = 2000;

/** The address when it has the finished shape for exactly this commit. Anything else is no link. */
export function githubCommit(value: unknown, sha: string): string | null {
  const match = typeof value === "string" ? ADDRESS.exec(value) : null;
  return match !== null && value === match[0] && match[2] === sha && !/^\.{1,2}$/.test(match[1]) ? match[0] : null;
}

interface Entry {
  board: string;
  sha: string;
  /** Undefined until the first answer. */
  answer?: CommitAnswer;
  /** When to ask again, on this tab's clock. */
  next: number;
  asking: boolean;
  listeners: Set<() => void>;
}

export type CommitLinks = ReturnType<typeof createCommitLinks>;

/** Collect the commit ids that the page shows, ask for many at once, and keep a limited number of answers. */
export function createCommitLinks(
  load: (board: string, commits: readonly string[]) => Promise<CommitLinkList>, signOut: () => void = () => {},
) {
  const entries = new Map<string, Entry>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let due = Infinity;

  const waiting = (entry: Entry): boolean => entry.listeners.size > 0 && !entry.asking;
  /** In the background only an id that has no answer at all is asked. */
  const allowed = (entry: Entry): boolean => waiting(entry) && (entry.answer === undefined || document.visibilityState !== "hidden");

  function wake(delay: number): void {
    const at = Date.now() + delay;
    if (at >= due) return;
    clearTimeout(timer);
    due = at;
    timer = setTimeout(() => {
      due = Infinity;
      if ([...entries.values()].some(allowed)) void ask();
      else wake(AGAIN_MS);
    }, delay);
  }

  /** Set the clock for the earliest id that waits, if any does. */
  function plan(): void {
    let next = Infinity;
    for (const entry of entries.values()) if (waiting(entry)) next = Math.min(next, entry.next);
    if (next < Infinity) return wake(Math.max(COLLECT_MS, next - Date.now()));
    clearTimeout(timer);
    due = Infinity;
  }

  function questions(): Entry[][] {
    const boards = new Map<string, Entry[][]>();
    for (const entry of entries.values()) {
      if (!allowed(entry) || entry.next > Date.now() + TOGETHER_MS) continue;
      const parts = boards.get(entry.board) ?? [[]];
      boards.set(entry.board, parts);
      const room = MAX_QUERY - encodeURIComponent(entry.board).length;
      let part = parts[parts.length - 1];
      if (part.length >= MAX_IDS || (part.length + 1) * (entry.sha.length + 3) > room) parts.push(part = []);
      part.push(entry);
    }
    return [...boards.values()].flat();
  }

  async function ask(): Promise<void> {
    const parts = questions();
    for (const entry of parts.flat()) entry.asking = true;
    for (const part of parts) {
      let items: CommitLinkList["items"] = [];
      try {
        items = (await load(part[0].board, part.map((entry) => entry.sha))).items;
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          signOut();
          return;
        }
      }
      const found = new Map<string, CommitAnswer>(items.map((item) => [item.commit, item.url === null && item.state === "not_seen" ? NOT_SEEN : githubCommit(item.url, item.commit)]));
      for (const entry of part) {
        // A failed read and an id that the server left out are no answer: what was known stays.
        const now = found.get(entry.sha);
        const answer = now === undefined ? entry.answer ?? null : now;
        const changed = entry.answer !== answer;
        entry.asking = false;
        entry.next = Date.now() + (typeof now === "string" ? CHECK_MS : AGAIN_MS);
        entry.answer = answer;
        if (changed) for (const listener of entry.listeners) listener();
      }
    }
    plan();
  }

  function trim(): void {
    for (const [key, entry] of entries) {
      if (entries.size <= KEPT) return;
      if (entry.listeners.size === 0 && !entry.asking) entries.delete(key);
    }
  }

  return {
    /** Show interest in a commit until the returned function is called. */
    subscribe(board: string | undefined, sha: string, listener: () => void): () => void {
      if (board === undefined || !FULL.test(sha)) return () => {};
      const key = `${sha} ${board}`;
      const entry = entries.get(key) ?? { board, sha, next: 0, asking: false, listeners: new Set() };
      entries.delete(key);
      entries.set(key, entry);
      entry.listeners.add(listener);
      if (waiting(entry)) wake(Math.max(COLLECT_MS, entry.next - Date.now()));
      trim();
      return () => {
        entry.listeners.delete(listener);
        if (entry.listeners.size === 0) plan();
      };
    },
    /** The address or why there is none, or undefined while the first answer is on its way. */
    read(board: string | undefined, sha: string): CommitAnswer | undefined {
      if (board === undefined || !FULL.test(sha)) return null;
      return entries.get(`${sha} ${board}`)?.answer;
    },
    size: () => entries.size,
  };
}
