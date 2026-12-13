import { BEAT_OF_STAGE, type Beat } from "./beats";
import type { StoryGroup } from "./story-model";
import type { Stage } from "./types";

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
