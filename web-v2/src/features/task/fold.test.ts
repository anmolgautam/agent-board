import { describe, expect, it } from "vitest";
import { buildChapters } from "./chapters";
import { foldChapter, type Block } from "./fold";
import { randomEvents, seeded } from "./random-events";
import { buildStory } from "./story-model";
import type { BoardEvent } from "./types";

/** Row identities in the order the block views render them, including disclosure membership. */
function renderedRows(blocks: Block[]): string[][] {
  return blocks.flatMap((block) => block.items.flatMap((item) => {
    if (item.type === "reply") return [[item.event.id]];
    const entry = item.entry;
    if (entry.type === "chatter") return [entry.events.map((event) => event.id)];
    const head = entry.type === "question" ? entry.question : entry.event;
    const answer = entry.type === "question" && entry.answer ? [[entry.answer.id]] : [];
    return [[head.id], ...answer, ...entry.replies.map((event) => [event.id])];
  }));
}

const eventIds = (blocks: Block[]) => renderedRows(blocks).flat();

/** The chapter supplies membership only. Order and status adjacency come from the input stream. */
function referenceRows(events: BoardEvent[], members: Set<string>): string[][] {
  const rows: string[][] = [];
  let previousWasStatus = false;
  for (const event of events) {
    const included = members.has(event.id) && event.type !== "created";
    if (included) {
      if (previousWasStatus && event.type === "status") rows[rows.length - 1].push(event.id);
      else rows.push([event.id]);
    }
    previousWasStatus = included && event.type === "status";
  }
  return rows;
}

describe("the newest-three bound holds for any chapter", () => {
  it("renders the last three board-ordered rows before and after live replies to earlier parents", () => {
    const sizes = seeded(7);
    for (let seed = 1; seed <= 300; seed++) {
      const events = randomEvents(seed, Math.floor(sizes() * 201));
      const posts = events.filter((event) => event.type === "post" && event.cause === undefined);
      const parent = posts[0] ?? events[0];
      const append = { ...parent, id: `e-${events.length + 1}`, type: "post" as const, cause: parent.id };
      for (const history of [events, [...events, append]]) {
        const seen: string[] = [];
        for (const chapter of buildChapters(buildStory(history).groups)) {
          const members = new Set(chapter.groups.flatMap(({group}) => eventIds([{
            key: "", group, mark: "none", items: group.entries.map((entry) => ({type: "entry", key: "", entry})),
          }])));
          const expected = referenceRows(history, members);
          const fold = foldChapter(chapter);
          const before = renderedRows(fold.before).filter(([id]) => id !== "e-1");
          const after = renderedRows(fold.after);
          const context = `seed ${seed}, chapter ${chapter.anchor}, length ${history.length}`;
          expect([...before, ...after], context).toEqual(expected.slice(-3));
          expect([...before, ...renderedRows(fold.hidden), ...after], context).toEqual(expected);
          expect(fold.hiddenEvents).toEqual(expected.slice(0, -3).flat());
          expect(fold.hiddenCount).toBe(fold.hiddenEvents.length);
          seen.push(...eventIds([...fold.before, ...fold.hidden, ...fold.after]));
        }
        expect(seen.sort()).toEqual(history.map((event) => event.id).sort());
      }
    }
  });
});

describe("the reported cases", () => {
  const ev = (n: number, extra: Partial<BoardEvent> = {}): BoardEvent => ({
    id: `e-${n}`,
    type: "post",
    at: `2026-12-04T00:${String(n % 60).padStart(2, "0")}:00Z`,
    author: "codex-a",
    text: `Post ${n}`,
    ...extra,
  });

  it("shows the brief and only its three newest replies", () => {
    const events = [ev(1, { type: "created", text: "Brief." }), ...Array.from({ length: 100 }, (_, i) => ev(2 + i, { cause: "e-1" }))];
    const [brief] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(brief);
    expect(eventIds(fold.before)).toEqual(["e-1"]);
    expect(eventIds(fold.after)).toEqual(["e-99", "e-100", "e-101"]);
    expect(fold.hiddenCount).toBe(97);
  });

  it("ends a status run when a reply attaches to an earlier post", () => {
    const events = [
      ev(1, { type: "created", text: "Brief." }),
      ev(2, { type: "claim", text: "Claimed the task." }),
      ev(3),
      ev(4, { type: "status", label: "pickup", text: "pickup" }),
      ev(5, { cause: "e-3" }),
      ev(6, { type: "status", label: "went stale", text: "went stale" }),
    ];
    const [, claim] = buildChapters(buildStory(events).groups);
    const fold = foldChapter(claim);
    expect(eventIds(fold.after)).toEqual(["e-4", "e-5", "e-6"]);
    expect(eventIds(fold.hidden)).toEqual(["e-2", "e-3"]);
  });

  it("visits reply IDs a bounded number of times when folding a long chain", () => {
    const size = 200;
    let reads = 0;
    const replies = Array.from({ length: size }, (_, i) => ({
      ...ev(i + 3, { cause: "e-2" }),
      get id() { reads++; return `e-${i + 3}`; },
    }));
    const [chapter] = buildChapters(buildStory([ev(1, { type: "created" }), ev(2), ...replies]).groups);
    reads = 0;
    foldChapter(chapter);
    expect(reads).toBeLessThan(size * 16);
  });

  it("keeps one block identity for a milestone's rows on both sides of the first fold", () => {
    const three = [ev(1, { type: "created", text: "Brief." }), ev(2, { type: "claim", text: "Claimed the task." }), ev(3), ev(4)];
    const before = foldChapter(buildChapters(buildStory(three).groups)[1]);
    const after = foldChapter(buildChapters(buildStory([...three, ev(5)]).groups)[1]);
    expect(before.after.map((block) => block.key)).toEqual(after.after.map((block) => block.key));
  });
});
