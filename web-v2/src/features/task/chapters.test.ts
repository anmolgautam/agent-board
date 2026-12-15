import { describe, expect, it } from "vitest";
import { briefLines } from "./brief";
import { buildChapters } from "./chapters";
import { foldChapter, type Block } from "./fold";
import fixture from "./fixture/t71.json";
import { buildStory } from "./story-model";
import type { BoardEvent, TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const chapters = buildChapters(buildStory(snapshot.events).groups);
const MARK = { heading: "+h", wrap: "+w", none: "" } as const;
const ids = (blocks: Block[]) => blocks.map((block) => `${block.group.anchor}${MARK[block.mark]}:${block.items.length}`);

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
    at: `2026-12-04T00:${String(n % 60).padStart(2, "0")}:00Z`,
    author: "codex-a",
    text: `Post ${n}`,
    ...extra,
  });
  /** What a slice shows: an entry by its head event, a reply on its own as r:<id>, status lines as s:<ids>. */
  const shown = (blocks: Block[]) =>
    blocks.flatMap((block) =>
      block.items.map((item) => {
        if (item.type === "reply") return `r:${item.event.id}<${item.parent.id}`;
        const entry = item.entry;
        if (entry.type === "chatter") return `s:${entry.events.map((event) => event.id).join(",")}`;
        return entry.type === "question" ? entry.question.id : entry.event.id;
      }),
    );

  it("does not fold a chapter of three events or fewer", () => {
    const fold = foldChapter(chapters[3]);
    expect(fold.hiddenCount).toBe(0);
    expect(ids(fold.before)).toEqual([]);
    expect(ids(fold.after)).toEqual(["m-review:3"]);
  });

  it("folds older events of a single milestone", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ...[3, 4, 5, 6, 7].map((n) => ev(n))];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(fold.hiddenCount).toBe(3);
    expect(shown(fold.hidden)).toEqual(["e-2", "e-3", "e-4"]);
    expect(shown(fold.after)).toEqual(["e-5", "e-6", "e-7"]);
    expect(fold.hiddenEvents).toEqual(["e-2", "e-3", "e-4"]);
  });

  it("splits at the row boundary: a reply and a run of status lines are rows of their own", () => {
    const fold = foldChapter(chapters[4]);
    expect(fold.hiddenCount).toBe(3);
    expect(shown(fold.hidden)).toEqual(["e-2120", "e-2121"]);
    expect(ids(fold.hidden)).toEqual(["m-findings+w:2"]);
    expect(shown(fold.after)).toEqual(["e-2123", "e-2124", "s:e-2125,e-2126,e-2127"]);
    expect(ids(fold.after)).toEqual(["m-fix+h:3"]);
    expect(fold.hiddenAnchors).toEqual(["m-findings"]);
    expect(fold.hiddenEvents).toEqual(["e-2120", "e-2121", "e-2122"]);
  });

  it("shows a late reply to a folded parent in time order, not its parent's place", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ev(3), ev(4), ev(5), ev(6), ev(7, { cause: "e-3" })];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(shown(fold.hidden)).toEqual(["e-2", "e-3", "e-4"]);
    expect(shown(fold.after)).toEqual(["e-5", "e-6", "r:e-7<e-3"]);
    expect(fold.hiddenCount).toBe(3);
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

  it("is a hard bound: a later milestone inside the fold stays folded", () => {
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
    expect(ids(fold.hidden)).toEqual(["m-qa+w:1", "m-findings+w:1"]);
    expect(shown(fold.after)).toEqual(["e-6", "e-7", "e-8"]);
    expect(ids(fold.after)).toEqual(["m-findings:3"]);
    expect(fold.hiddenCount).toBe(3);
    expect(fold.hiddenAnchors).toEqual(["m-qa", "m-findings"]);
  });

  it("keeps three events in view however large the milestone", () => {
    const posts = Array.from({ length: 100 }, (_, i) => ev(10 + i));
    const events = [
      ev(1, { type: "created", text: "Brief." }),
      ev(2, { type: "claim", text: "Claimed the task." }),
      ev(3, { type: "ask", ref: "Q-1", text: "Which file?" }),
      ev(5, { type: "review_verdict", verdict: "findings", sha: "aaaaaaa", text: "P1." }),
      ...posts,
    ];
    const build = buildChapters(buildStory(events).groups)[2];
    const fold = foldChapter(build);
    expect(shown(fold.after)).toEqual(["e-107", "e-108", "e-109"]);
    expect(fold.hiddenCount).toBe(99);
    expect(fold.hiddenAnchors).toEqual(["m-qa", "m-findings"]);
  });

  it("keeps the brief itself above the fold", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2), ev(3), ev(4), ev(5)];
    const [brief] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(brief);
    expect(shown(fold.before)).toEqual(["e-1"]);
    expect(shown(fold.hidden)).toEqual(["e-2"]);
    expect(shown(fold.after)).toEqual(["e-3", "e-4", "e-5"]);
  });

  it("does not count status lines, and folds the ones older than the events in view", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ev(3), ev(4, { type: "status", label: "suite slot", text: "suite slot" }), ev(5), ev(6), ev(7)];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(fold.hiddenCount).toBe(3);
    expect(shown(fold.hidden)).toEqual(["e-2", "e-3", "s:e-4"]);
    expect(shown(fold.after)).toEqual(["e-5", "e-6", "e-7"]);
  });
});

describe("brief length", () => {
  it("counts source lines and folds past eight", () => {
    expect(briefLines("One line.")).toEqual({ lines: 1, fold: false });
    expect(briefLines(Array.from({ length: 14 }, (_, i) => `line ${i}`).join("\n"))).toEqual({ lines: 14, fold: true });
    expect(briefLines("a\n\n\nb")).toEqual({ lines: 4, fold: false });
  });

  it("folds one very long paragraph that would wrap past eight lines", () => {
    expect(briefLines("word ".repeat(200))).toEqual({ lines: 13, fold: true });
  });
});
