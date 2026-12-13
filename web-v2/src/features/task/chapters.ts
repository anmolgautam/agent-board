import { BEAT_OF_STAGE, type Beat } from "./beats";
import { eventNumber, type Entry, type StoryGroup } from "./story-model";
import type { BoardEvent, Stage } from "./types";

/** Milestones inside a beat that need a name of their own: a fix round, the PR. */
const NAMED: ReadonlySet<Stage> = new Set(["fix", "pr"]);
/** Milestones whose entries already say what they are (a question, findings, a verdict): no sub-heading. */
const SELF_EVIDENT: ReadonlySet<Stage> = new Set(["qa", "findings", "verdict"]);

/**
 * Where a milestone's anchor lives: on the chapter itself, on a sub-heading, or on a quiet wrapper
 * around its entries when a heading would only repeat them.
 */
export type Mark = "chapter" | "heading" | "wrap";

export interface ChapterGroup {
  group: StoryGroup;
  mark: Mark;
}

function markOf(stage: Stage, first: boolean): Mark {
  if (SELF_EVIDENT.has(stage)) return "wrap";
  if (NAMED.has(stage) || !first) return "heading";
  return "chapter";
}

/** A run of consecutive milestones in one beat. Time order is kept, so a beat can appear twice (Build after Review). */
export interface Chapter {
  beat: Beat;
  /** The first milestone's anchor, for the chapter's permalink. */
  anchor: string;
  /** Set when the first milestone has no sub-heading: the chapter itself carries that anchor. */
  id?: string;
  startAt: string;
  endAt: string;
  groups: ChapterGroup[];
}

export function buildChapters(groups: StoryGroup[]): Chapter[] {
  const chapters: Chapter[] = [];
  for (const group of groups) {
    const beat = BEAT_OF_STAGE[group.stage];
    const last = chapters.at(-1);
    if (last !== undefined && last.beat === beat && group.stage !== "brief") {
      last.groups.push({ group, mark: markOf(group.stage, false) });
      if (Date.parse(group.endAt) > Date.parse(last.endAt)) last.endAt = group.endAt;
      continue;
    }
    const mark = markOf(group.stage, true);
    chapters.push({
      beat,
      anchor: group.anchor,
      ...(mark === "chapter" ? { id: group.anchor } : {}),
      startAt: group.startAt,
      endAt: group.endAt,
      groups: [{ group, mark }],
    });
  }
  return chapters;
}

/**
 * One thing a slice shows: an entry (holding only its replies in that slice), or a reply or answer
 * on its own because its parent is folded. A reply on its own shows its parent's context line.
 */
export type Item =
  | { type: "entry"; key: string; entry: Entry }
  | { type: "reply"; key: string; event: BoardEvent; parent: BoardEvent; answer: boolean };

/** A milestone's slice of items. `mark` says whether this slice carries the milestone's anchor, and how. */
export interface Block {
  key: string;
  group: StoryGroup;
  mark: "heading" | "wrap" | "none";
  items: Item[];
}

export interface Fold {
  /** Shown above the fold: the brief itself, or the first milestone's heading when its start is folded. */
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

function headOf(entry: Holder): BoardEvent {
  return entry.type === "question" ? entry.question : entry.event;
}

/** The events that answer or reply to an entry's head, each its own event in the count. */
function followersOf(entry: Holder): { event: BoardEvent; answer: boolean }[] {
  const answer = entry.type === "question" && entry.answer !== undefined ? [{ event: entry.answer, answer: true }] : [];
  return [...answer, ...entry.replies.map((event) => ({ event, answer: false }))];
}

/** The entry with only the followers in `keep`. */
function withFollowers(entry: Holder, keep: ReadonlySet<string>): Holder {
  const replies = entry.replies.filter((event) => keep.has(event.id));
  if (entry.type !== "question") return { ...entry, replies };
  return { ...entry, replies, answer: entry.answer !== undefined && keep.has(entry.answer.id) ? entry.answer : undefined };
}

function entryKey(entry: Entry): string {
  return entry.type === "chatter" ? `s-${entry.events[0]?.id ?? "none"}` : headOf(entry).id;
}

const entryItem = (entry: Entry): Item => ({ type: "entry", key: entryKey(entry), entry });

/** The brief itself: the task's creation, first in the brief milestone. It never folds. */
function pinnedOf(chapter: Chapter): Entry | undefined {
  const first = chapter.groups[0]?.group;
  const entry = first?.stage === "brief" ? first.entries[0] : undefined;
  return entry?.type === "message" && entry.event.type === "created" ? entry : undefined;
}

/** The numbers of the events that count toward the newest few: every post, answer and reply; not status lines or the brief. */
function countedNumbers(chapter: Chapter, pinned: Entry | undefined): number[] {
  const numbers: number[] = [];
  for (const { group } of chapter.groups) {
    for (const entry of group.entries) {
      if (entry === pinned || entry.type === "chatter") continue;
      numbers.push(eventNumber(headOf(entry).id), ...followersOf(entry).map(({ event }) => eventNumber(event.id)));
    }
  }
  return numbers;
}

interface Placed {
  index: number;
  order: number;
  item: Item;
}

/** Splits one chapter's entries at `cutoff`: older events fold, the rest stay in view in time order. */
function split(chapter: Chapter, pinned: Entry | undefined, cutoff: number) {
  const hidden: Placed[] = [];
  const shown: Placed[] = [];
  const hiddenEvents: string[] = [];
  chapter.groups.forEach(({ group }, index) => {
    for (const entry of group.entries) {
      if (entry === pinned) continue;
      if (entry.type === "chatter") {
        const last = eventNumber(entry.events.at(-1)?.id ?? "");
        if (last >= cutoff) shown.push({ index, order: eventNumber(entry.events[0]?.id ?? ""), item: entryItem(entry) });
        else {
          hidden.push({ index, order: 0, item: entryItem(entry) });
          hiddenEvents.push(...entry.events.map((event) => event.id));
        }
        continue;
      }
      const head = headOf(entry);
      if (eventNumber(head.id) >= cutoff) {
        shown.push({ index, order: eventNumber(head.id), item: entryItem(entry) });
        continue;
      }
      const followers = followersOf(entry);
      const folded = followers.filter(({ event }) => eventNumber(event.id) < cutoff).map(({ event }) => event.id);
      hidden.push({ index, order: 0, item: entryItem(withFollowers(entry, new Set(folded))) });
      hiddenEvents.push(head.id, ...folded);
      for (const { event, answer } of followers) {
        if (eventNumber(event.id) >= cutoff) shown.push({ index, order: eventNumber(event.id), item: { type: "reply", key: event.id, event, parent: head, answer } });
      }
    }
  });
  shown.sort((a, b) => a.order - b.order);
  return { hidden, shown, hiddenEvents };
}

/**
 * Joins placed items into blocks, one per run of a milestone. A block's key names its milestone and
 * run, never its first item, so a block stays mounted as live events move the window.
 */
function blocksOf(placed: Placed[], chapter: Chapter, slice: string): { index: number; block: Block }[] {
  const out: { index: number; block: Block }[] = [];
  const runs = new Map<number, number>();
  for (const { index, item } of placed) {
    const last = out.at(-1);
    if (last?.index === index) {
      last.block.items.push(item);
      continue;
    }
    const run = (runs.get(index) ?? 0) + 1;
    runs.set(index, run);
    const group = chapter.groups[index].group;
    out.push({ index, block: { key: `${slice}:${group.anchor}:${run}`, group, mark: "none", items: [item] } });
  }
  return out;
}

const markOfBlock = (mark: Mark): Block["mark"] => (mark === "chapter" ? "none" : mark);

/**
 * Keeps exactly the newest `keep` events in view and folds the rest. A reply or answer is an event
 * of its own: when its parent folds, it stays in view on its own with its parent's context line.
 * Status lines do not count; those older than the events in view fold with them. The brief itself
 * never folds. A milestone's anchor goes with its first slice, so a milestone that starts inside
 * the fold stays folded and a deep link to it opens the fold; only the chapter's first sub-heading
 * stays above it.
 */
export function foldChapter(chapter: Chapter, keep = 3): Fold {
  const pinned = pinnedOf(chapter);
  const numbers = countedNumbers(chapter, pinned).sort((a, b) => b - a);
  if (numbers.length <= keep) {
    const after = chapter.groups.map(({ group, mark }) => ({ key: `a:${group.anchor}`, group, mark: markOfBlock(mark), items: group.entries.map(entryItem) }));
    return { before: [], hidden: [], after, hiddenCount: 0, hiddenAnchors: [], hiddenEvents: [] };
  }
  const { hidden, shown, hiddenEvents } = split(chapter, pinned, numbers[keep - 1]);
  const hiddenBlocks = blocksOf(hidden, chapter, "h");
  const shownBlocks = blocksOf(shown, chapter, "a");
  const before: Block[] = [];
  const hiddenAnchors: string[] = [];
  const marked = new Set<number>();
  if (pinned !== undefined) before.push({ key: `b:${chapter.groups[0].group.anchor}`, group: chapter.groups[0].group, mark: "none", items: [entryItem(pinned)] });
  for (const { index, block } of [...hiddenBlocks, ...shownBlocks]) {
    if (marked.has(index)) continue;
    marked.add(index);
    const mark = markOfBlock(chapter.groups[index].mark);
    if (mark === "none") continue;
    if (index === 0 && mark === "heading" && hiddenBlocks.some((placed) => placed.block === block)) {
      before.push({ key: `b:${block.group.anchor}`, group: block.group, mark, items: [] });
      continue;
    }
    block.mark = mark;
    if (hiddenBlocks.some((placed) => placed.block === block)) hiddenAnchors.push(block.group.anchor);
  }
  // A milestone with nothing of its own to show (its only event replied elsewhere) keeps its anchor in view.
  const empty = chapter.groups.flatMap(({ group, mark }, index) =>
    marked.has(index) || markOfBlock(mark) === "none" ? [] : [{ key: `a:${group.anchor}`, group, mark: markOfBlock(mark), items: [] }],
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

/** A brief folds past this many lines. */
export const FOLD_LINES = 8;
/** A rough wrap width for a source line at the reading measure. */
const WRAP = 80;

/**
 * The brief's length in lines, estimated before it is laid out: each source line counts by how many
 * lines it wraps to at the reading measure. The page measures the real count once rendered.
 */
export function briefLines(text: string): { lines: number; fold: boolean } {
  const lines = text.split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / WRAP)), 0);
  return { lines, fold: lines > FOLD_LINES };
}
