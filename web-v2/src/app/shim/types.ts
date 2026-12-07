// These types describe the board in the shell. The workspace adapter maps server data onto them.
import type { IconName } from "../../components/icon";

export type Person = { name: string; slot: number };

export type Board = { id: string; label: string; lead: string };

export type Tone = "pass" | "owner" | "muted" | "find";

export type TaskItem = {
  id: string;
  title: string;
  space: string;
  builder: Person | null;
  reviewer: Person | null;
  /** What the owner must do, when the task waits for them. */
  owner: string | null;
};

export type TaskGroup = {
  key: string;
  label: string;
  icon: IconName;
  tone: Tone;
  /** Exact count for the board and space. Never `items.length` (D-91). Null when the API cannot give one (per-space terminal states). */
  count: number | null;
  /** True when the server stopped counting at its bound: show `N+`. */
  capped: boolean;
  items: TaskItem[];
  /** More rows can be paged in (the tasks list cursor). */
  hasMore: boolean;
  /** Lower-priority groups start closed. A choice the user made wins. */
  collapsedByDefault: boolean;
};

export type Space = { id: string; name: string; open: number; /** Lower bound: a counted state hit the server cap. */ capped: boolean; unread: boolean };

export type Burst = {
  id: string;
  task: string;
  space: string;
  title: string;
  events: number;
  who: Person[];
  last: string;
  text: string;
  time: string;
  kind: "post" | "owner" | "merge" | "pass";
  milestone: string | null;
  fresh: boolean;
};

export type WhoEntry = {
  name: string;
  slot: number;
  task: string | null;
  status: string;
  live: boolean;
  waiting: boolean;
  lead: boolean;
};

export type QuietEntry = { name: string; slot: number; status: string };

export type NeedsYou = { taskId: string; title: string; detail: string };

/**
 * A read that its data's consumer cannot show as it stands: still loading with nothing to show, or failed.
 * `stale` means earlier data is still shown. Null or absent when the read is usable. Its consumer shows this
 * in place of counts or empty copy, which would otherwise claim an absence the read never established.
 */
export type ReadNote = {
  status: "loading" | "error";
  stale: boolean;
  /** Repeat this read only. */
  retry: () => void;
  /** A retry of this read is in flight. */
  retrying: boolean;
};

export type Workspace = {
  boards: Board[];
  board: Board;
  spaces: Space[];
  groups: TaskGroup[];
  bursts: Burst[];
  who: WhoEntry[];
  quiet: QuietEntry[];
  inactive: number;
  activeCount: number;
  /** A further presence page exists. Counts here cover only the loaded page. */
  presencePartial?: boolean;
  needsYou: NeedsYou | null;
  /** Every task id and title on the board, for Cmd-K and for finding the next row. */
  tasks: { id: string; title: string; space: string }[];
  agents: Person[];
};
