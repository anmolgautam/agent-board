import { BEAT_OF_STAGE, type Beat } from "./beats";
import type { Entry, StoryGroup } from "./story-model";
import type { Stage } from "./types";

/** Milestones inside a beat that name themselves: a question, findings, a fix round, a verdict, the PR. */
const INNER: ReadonlySet<Stage> = new Set(["qa", "findings", "fix", "verdict", "pr"]);

export interface ChapterGroup {
  group: StoryGroup;
  /** The milestone shows its own sub-heading, which carries its anchor. */
  heading: boolean;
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
      last.groups.push({ group, heading: true });
      if (Date.parse(group.endAt) > Date.parse(last.endAt)) last.endAt = group.endAt;
      continue;
    }
    const heading = INNER.has(group.stage);
    chapters.push({
      beat,
      anchor: group.anchor,
      ...(heading ? {} : { id: group.anchor }),
      startAt: group.startAt,
      endAt: group.endAt,
      groups: [{ group, heading }],
    });
  }
  return chapters;
}

/** A milestone's slice of entries, rendered with or without its sub-heading. */
export interface Block {
  group: StoryGroup;
  heading: boolean;
  entries: Entry[];
}

export interface Fold {
  /** Shown above the fold: the first milestone's heading when its older entries are folded. */
  before: Block[];
  hidden: Block[];
  after: Block[];
  /** Entries in the fold, status lines included. */
  hiddenCount: number;
  /** Anchors that live inside the fold, so a deep link to one opens it. */
  hiddenAnchors: string[];
}

/**
 * Keeps the newest `keep` events in view (status chatter does not count toward them) and folds the
 * rest. A later milestone is never split: the fold stops at its start, so its heading and entries
 * stay together. Only the first milestone can split, with its heading kept above the fold.
 */
export function foldChapter(chapter: Chapter, keep = 3): Fold {
  const flat = chapter.groups.flatMap((item, groupIndex) => item.group.entries.map((entry, entryIndex) => ({ entry, groupIndex, entryIndex })));
  let seen = 0;
  let boundary = 0;
  for (let index = flat.length - 1; index >= 0; index--) {
    if (flat[index].entry.type === "chatter") continue;
    seen += 1;
    if (seen === keep) {
      boundary = index;
      break;
    }
  }
  const whole = (item: ChapterGroup): Block => ({ group: item.group, heading: item.heading, entries: item.group.entries });
  if (seen < keep || boundary === 0) return { before: [], hidden: [], after: chapter.groups.map(whole), hiddenCount: 0, hiddenAnchors: [] };

  const { groupIndex, entryIndex } = flat[boundary];
  if (entryIndex > 0 && groupIndex === 0) {
    const first = chapter.groups[0];
    const entries = first.group.entries;
    return {
      before: first.heading ? [{ group: first.group, heading: true, entries: [] }] : [],
      hidden: [{ group: first.group, heading: false, entries: entries.slice(0, entryIndex) }],
      after: [{ group: first.group, heading: false, entries: entries.slice(entryIndex) }, ...chapter.groups.slice(1).map(whole)],
      hiddenCount: entryIndex,
      hiddenAnchors: [],
    };
  }
  const hidden = chapter.groups.slice(0, groupIndex).map(whole);
  return {
    before: [],
    hidden,
    after: chapter.groups.slice(groupIndex).map(whole),
    hiddenCount: hidden.reduce((sum, block) => sum + block.entries.length, 0),
    hiddenAnchors: hidden.filter((block) => block.heading).map((block) => block.group.anchor),
  };
}

const FOLD_LINES = 8;
/** A rough wrap width for a source line at the reading measure. */
const WRAP = 80;

/**
 * The brief's length in source lines, and whether it folds. It folds past eight lines, counting a
 * long paragraph by how many lines it wraps to.
 */
export function briefLines(text: string): { lines: number; fold: boolean } {
  const source = text.split("\n");
  const wrapped = source.reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / WRAP)), 0);
  return { lines: source.length, fold: wrapped > FOLD_LINES };
}
