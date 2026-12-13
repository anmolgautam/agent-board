import { describe, expect, it } from "vitest";
import { buildChapters, briefLines, foldChapter, type Block } from "./chapters";
import fixture from "./fixture/t71.json";
import { buildStory } from "./story-model";
import type { BoardEvent, TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const chapters = buildChapters(buildStory(snapshot.events).groups);
const MARK = { heading: "+h", wrap: "+w", none: "" } as const;
const ids = (blocks: Block[]) => blocks.map((block) => `${block.group.anchor}${MARK[block.mark]}:${block.entries.length}`);

describe("chapters follow the beats", () => {
  it("joins consecutive milestones of one beat and keeps time order", () => {
    expect(chapters.map((chapter) => `${chapter.beat}[${chapter.groups.map((item) => item.group.anchor).join(",")}]`)).toEqual([
      "brief[m-brief]",
      "claim[m-claim]",
      "build[m-qa]",
      "review[m-review]",
      "build[m-findings,m-fix]",
      "review[m-verdict]",
      "merge[m-pr]",
    ]);
  });

  it("gives every milestone exactly one anchor: the chapter, a sub-heading, or a wrapper when a heading would repeat its entries", () => {
    expect(chapters.map((chapter) => chapter.id ?? "-")).toEqual(["m-brief", "m-claim", "-", "m-review", "-", "-", "-"]);
    const marked = (mark: string) => chapters.flatMap((chapter) => chapter.groups.filter((item) => item.mark === mark).map((item) => item.group.anchor));
    expect(marked("heading")).toEqual(["m-fix", "m-pr"]);
    expect(marked("wrap")).toEqual(["m-qa", "m-findings", "m-verdict"]);
    expect(chapters.map((chapter) => chapter.anchor)).toEqual(["m-brief", "m-claim", "m-qa", "m-review", "m-findings", "m-verdict", "m-pr"]);
  });
});

describe("each chapter shows its newest three events", () => {
  const ev = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({
    id: `e-${n}`,
    type: "post",
    at: `2026-12-04T00:${String(n).padStart(2, "0")}:00Z`,
    author: "codex-a",
    text: `Post ${n}`,
    ...extra,
  });

  it("does not fold a chapter of three events or fewer", () => {
    const fold = foldChapter(chapters[3]);
    expect(fold.hiddenCount).toBe(0);
    expect(ids(fold.before)).toEqual([]);
    expect(ids(fold.after)).toEqual(["m-review:3"]);
  });

  it("folds older events of a single milestone under its heading", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ...[3, 4, 5, 6, 7].map((n) => ev(n))];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(fold.hiddenCount).toBe(3);
    expect(ids(fold.hidden)).toEqual(["m-claim:3"]);
    expect(ids(fold.after)).toEqual(["m-claim:3"]);
  });

  it("folds the first milestone's older events, its anchor going with them", () => {
    const fold = foldChapter(chapters[4]);
    expect(fold.hiddenCount).toBe(1);
    expect(ids(fold.before)).toEqual([]);
    expect(ids(fold.hidden)).toEqual(["m-findings+w:1"]);
    expect(ids(fold.after)).toEqual(["m-findings:1", "m-fix+h:3"]);
    expect(fold.hiddenAnchors).toEqual(["m-findings"]);
  });

  it("keeps a first milestone's sub-heading above the fold", () => {
    const events = [
      ev(1, { type: "created", text: "Brief." }),
      ev(2, { type: "claim", text: "Claimed the task." }),
      ev(3, { type: "pr", sha: "aaaaaaa", text: "Lead gate passed." }),
      ...[6, 7, 8].map((n) => ev(n)),
    ];
    const [, , merge] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(merge);
    expect(ids(fold.before)).toEqual(["m-pr+h:0"]);
    expect(ids(fold.hidden)).toEqual(["m-pr:1"]);
    expect(fold.hiddenAnchors).toEqual([]);
  });

  it("folds whole earlier milestones, headings included", () => {
    const events = [
      ev(1, { type: "created", text: "Brief." }),
      ev(2, { type: "claim", text: "Claimed the task." }),
      ev(3, { type: "ask", ref: "Q-1", text: "Which file?" }),
      ev(4, { type: "answer", cause: "e-3", text: "This one." }),
      ev(5, { type: "review_verdict", verdict: "findings", sha: "aaaaaaa", text: "P1." }),
      ev(6),
      ev(7),
      ev(8),
    ];
    const build = buildChapters(buildStory(events).groups)[2];
    const fold = foldChapter(build);
    expect(ids(fold.hidden)).toEqual(["m-qa+w:1"]);
    expect(ids(fold.after)).toEqual(["m-findings+w:4"]);
    expect(fold.hiddenCount).toBe(1);
    expect(fold.hiddenAnchors).toEqual(["m-qa"]);
  });

  it("counts status chatter as an event but keeps three real events in view", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ev(3), ev(4, { type: "status", label: "suite slot", text: "suite slot" }), ev(5), ev(6), ev(7)];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(fold.hiddenCount).toBe(3);
    expect(fold.after[0].entries.map((entry) => entry.type)).toEqual(["message", "message", "message"]);
  });
});

describe("brief length", () => {
  it("counts source lines and folds past eight", () => {
    expect(briefLines("One line.")).toEqual({ lines: 1, fold: false });
    expect(briefLines(Array.from({ length: 14 }, (_, i) => `line ${i}`).join("\n"))).toEqual({ lines: 14, fold: true });
    expect(briefLines("a\n\n\nb")).toEqual({ lines: 4, fold: false });
  });

  it("folds one very long paragraph that would wrap past eight lines", () => {
    expect(briefLines("word ".repeat(200)).fold).toBe(true);
  });
});
