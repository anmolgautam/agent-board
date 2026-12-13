import type { Chapter, Mark } from "./chapters";
import { eventNumber, type Entry, type StoryGroup } from "./story-model";
import type { BoardEvent } from "./types";

/**
 * One rendered row of the thread. Rows are the unit of the newest-three bound, and every row is
 * exactly one of these:
 * - `head`: a post, question, finding or verdict (with its body block);
 * - `follower`: an answer or reply, nested under its parent or on its own;
 * - `status`: a run of status lines, drawn as one line (a single row, or one disclosure).
 * The brief itself (the task's creation) is always shown and is not a row; its replies are.
 */
export type Row =
  | { kind: "head"; number: number; group: number; entry: Holder }
  | { kind: "follower"; number: number; group: number; entry: Holder; event: BoardEvent; answer: boolean }
  | { kind: "status"; number: number; group: number; entry: Chatter };

/**
 * One thing a slice shows: an entry (holding only its rows in that slice), or a reply or answer
 * on its own because its parent is not in the slice. A reply on its own shows its parent's context line.
 */
export type Item =
  | { type: "entry"; key: string; entry: Entry }
  | { type: "reply"; key: string; event: BoardEvent; parent: BoardEvent; answer: boolean };

/** A milestone's slice of items. `mark` says whether this slice carries the milestone's anchor, and how. */
export interface Block {
  /** Names the region, milestone and run, never an item, so a block stays mounted as the window moves. */
  key: string;
  group: StoryGroup;
  mark: "heading" | "wrap" | "none";
  items: Item[];
}

export interface Fold {
  /** Above the fold: the brief with its rows in view, or the first milestone's heading when its start folds. */
  before: Block[];
  hidden: Block[];
  after: Block[];
  /** Events in the fold, status lines included. */
  hiddenCount: number;
  /** Anchors that live inside the fold, so a deep link to one opens it. */
  hiddenAnchors: string[];
  /** Every event in the fold, so a link to one of its files can open it. */
  hiddenEvents: string[];
}

type Holder = Exclude<Entry, { type: "chatter" }>;
type Chatter = Extract<Entry, { type: "chatter" }>;

function headOf(entry: Holder): BoardEvent {
  return entry.type === "question" ? entry.question : entry.event;
}

function followersOf(entry: Holder): { event: BoardEvent; answer: boolean }[] {
  const answer = entry.type === "question" && entry.answer !== undefined ? [{ event: entry.answer, answer: true }] : [];
  return [...answer, ...entry.replies.map((event) => ({ event, answer: false }))];
}

/** The entry holding only the followers in `keep`. */
function withFollowers(entry: Holder, keep: ReadonlySet<string>): Holder {
  const replies = entry.replies.filter((event) => keep.has(event.id));
  if (entry.type !== "question") return { ...entry, replies };
  return { ...entry, replies, answer: entry.answer !== undefined && keep.has(entry.answer.id) ? entry.answer : undefined };
}

function chatterKey(entry: Chatter): string {
  return `s-${entry.events[0]?.id ?? "none"}`;
}

/** The brief itself: the task's creation, first in the brief milestone. Always shown; not a row. */
function pinnedOf(chapter: Chapter): Holder | undefined {
  const first = chapter.groups[0]?.group;
  const entry = first?.stage === "brief" ? first.entries[0] : undefined;
  return entry?.type === "message" && entry.event.type === "created" ? entry : undefined;
}

/** Every row of a chapter, in story order. The single definition the bound is applied to. */
export function rowsOf(chapter: Chapter): Row[] {
  const pinned = pinnedOf(chapter);
  const rows: Row[] = [];
  chapter.groups.forEach(({ group }, index) => {
    for (const entry of group.entries) {
      if (entry.type === "chatter") {
        rows.push({ kind: "status", number: eventNumber(entry.events.at(-1)?.id ?? ""), group: index, entry });
        continue;
      }
      if (entry !== pinned) rows.push({ kind: "head", number: eventNumber(headOf(entry).id), group: index, entry });
      for (const { event, answer } of followersOf(entry)) {
        rows.push({ kind: "follower", number: eventNumber(event.id), group: index, entry, event, answer });
      }
    }
  });
  return rows;
}

/** The rows in view: the newest `keep` by board order. Everything else on the page derives from this. */
export function visibleRows(rows: readonly Row[], keep = 3): Set<Row> {
  return new Set([...rows].sort((a, b) => b.number - a.number).slice(0, keep));
}

interface Placed {
  group: number;
  item: Item;
}

/** Joins placed items into blocks, one per run of a milestone, keyed by region, milestone and run. */
function blocksOf(placed: Placed[], chapter: Chapter, region: string): { group: number; block: Block }[] {
  const out: { group: number; block: Block }[] = [];
  const runs = new Map<number, number>();
  for (const { group, item } of placed) {
    const last = out.at(-1);
    if (last?.group === group) {
      last.block.items.push(item);
      continue;
    }
    const run = (runs.get(group) ?? 0) + 1;
    runs.set(group, run);
    const story = chapter.groups[group].group;
    out.push({ group, block: { key: `${region}:${story.anchor}:${run}`, group: story, mark: "none", items: [item] } });
  }
  return out;
}

const markOfBlock = (mark: Mark): Block["mark"] => (mark === "chapter" ? "none" : mark);

/** The ids of every event a row stands for. */
function eventsOfRow(row: Row): string[] {
  if (row.kind === "status") return row.entry.events.map((event) => event.id);
  return [row.kind === "head" ? headOf(row.entry).id : row.event.id];
}

/**
 * Splits a chapter into the rows in view and the fold, from `visibleRows` alone. In view, rows keep
 * board order; a follower whose parent is in view nests under it, otherwise it stands on its own
 * with its parent's context line. The fold keeps story order. A milestone's anchor goes with its
 * first block on the page, so a milestone that starts inside the fold stays folded and a deep link
 * opens the fold; only the chapter's first sub-heading stays above it.
 */
export function foldChapter(chapter: Chapter, keep = 3): Fold {
  const pinned = pinnedOf(chapter);
  const rows = rowsOf(chapter);
  const shown = visibleRows(rows, keep);
  const shownEvents = new Set([...shown].flatMap(eventsOfRow));
  if (pinned !== undefined) shownEvents.add(headOf(pinned).id);
  const inView = (event: BoardEvent) => shownEvents.has(event.id);

  const hidden: Placed[] = [];
  const hiddenEvents: string[] = [];
  const after: { number: number; placed: Placed }[] = [];
  for (const row of rows) {
    const visible = shown.has(row);
    if (row.kind === "status") {
      if (visible) after.push({ number: row.number, placed: { group: row.group, item: { type: "entry", key: chatterKey(row.entry), entry: row.entry } } });
      else {
        hidden.push({ group: row.group, item: { type: "entry", key: chatterKey(row.entry), entry: row.entry } });
        hiddenEvents.push(...eventsOfRow(row));
      }
      continue;
    }
    const head = headOf(row.entry);
    const keepHere = new Set(followersOf(row.entry).filter(({ event }) => inView(event) === visible).map(({ event }) => event.id));
    if (row.kind === "head") {
      const item: Item = { type: "entry", key: head.id, entry: withFollowers(row.entry, keepHere) };
      if (visible) after.push({ number: row.number, placed: { group: row.group, item } });
      else {
        hidden.push({ group: row.group, item });
        hiddenEvents.push(head.id, ...keepHere);
      }
      continue;
    }
    // A follower nests under its parent when both sit on the same side; otherwise it stands alone.
    if (inView(head) === visible) continue;
    const item: Item = { type: "reply", key: row.event.id, event: row.event, parent: head, answer: row.answer };
    if (visible) after.push({ number: row.number, placed: { group: row.group, item } });
    else {
      hidden.push({ group: row.group, item });
      hiddenEvents.push(row.event.id);
    }
  }
  after.sort((a, b) => a.number - b.number);

  const before: Block[] = [];
  if (pinned !== undefined) {
    const keepHere = new Set(followersOf(pinned).filter(({ event }) => inView(event)).map(({ event }) => event.id));
    const group = chapter.groups[0].group;
    before.push({ key: `b:${group.anchor}:1`, group, mark: "none", items: [{ type: "entry", key: headOf(pinned).id, entry: withFollowers(pinned, keepHere) }] });
  }
  const hiddenBlocks = blocksOf(hidden, chapter, "h");
  const shownBlocks = blocksOf(after.map(({ placed }) => placed), chapter, "a");
  const hiddenSet = new Set(hiddenBlocks.map(({ block }) => block));
  const hiddenAnchors: string[] = [];
  const marked = new Set<number>(pinned === undefined ? [] : [0]);
  for (const { group, block } of [...hiddenBlocks, ...shownBlocks]) {
    if (marked.has(group)) continue;
    marked.add(group);
    const mark = markOfBlock(chapter.groups[group].mark);
    if (mark === "none") continue;
    if (group === 0 && mark === "heading" && hiddenSet.has(block)) {
      before.push({ key: `b:${block.group.anchor}:1`, group: block.group, mark, items: [] });
      continue;
    }
    block.mark = mark;
    if (hiddenSet.has(block)) hiddenAnchors.push(block.group.anchor);
  }
  // A milestone with no rows of its own (its only event replied elsewhere) keeps its anchor in view.
  const empty = chapter.groups.flatMap(({ group, mark }, index) =>
    marked.has(index) || markOfBlock(mark) === "none" ? [] : [{ key: `a:${group.anchor}:0`, group, mark: markOfBlock(mark), items: [] }],
  );
  return {
    before,
    hidden: hiddenBlocks.map(({ block }) => block),
    after: [...empty, ...shownBlocks.map(({ block }) => block)],
    hiddenCount: hiddenEvents.length,
    hiddenAnchors,
    hiddenEvents,
  };
}
